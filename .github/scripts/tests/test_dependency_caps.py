"""dependency_caps.py `bounds`: every lock keeps a repo package's direct dependencies inside that package's bounds."""

import http.client
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dependency_caps
from dependency_caps import (
    Bounds,
    Checker,
    Holds,
    LockDiff,
    LockGuard,
    Manifest,
    Repo,
    Reporter,
    Snapshotter,
    State,
    read_toml,
)

LOCK_HEAD = 'version = 1\nrevision = 3\nrequires-python = ">=3.12"\n'
BAD = "examples/bad/pyproject.toml"


def _package(name: str, version: str) -> str:
    return (
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ registry = "https://pypi.org/simple" }}\n'
    )


def _lock(*packages: tuple[str, str], root: str | None = None, extras: list[str] = ()) -> str:
    """A lock with the given packages; `root` adds the project's own entry, which asks agentkernel for `extras`."""
    text = LOCK_HEAD
    if root:
        reference = (
            f'{{ name = "agentkernel", extra = {json.dumps(list(extras))} }}' if extras else '{ name = "agentkernel" }'
        )
        text += f'\n[[package]]\nname = "{root}"\nversion = "0.1.0"\nsource = {{ virtual = "." }}\ndependencies = [\n    {reference},\n]\n'
    return text + "".join(_package(name, version) for name, version in packages)


def _pyproject(
    name: str, dependencies: list[str] = (), extras: dict[str, list[str]] | None = None, groups: dict | None = None
) -> str:
    text = f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = {json.dumps(list(dependencies))}\n'
    if extras:
        text += "\n[project.optional-dependencies]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in extras.items())
    if groups:
        text += "\n[dependency-groups]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in groups.items())
    return text


def _release_error(clause: str, requirement: str) -> str:
    """uv's error when the release the lock resolves requires `requirement` (uv 0.13 says `>=`, older `==`)."""
    return (
        "error: No solution found when resolving dependencies:\n"
        f"  cause: Because agentkernel[auth]{clause} depends on {requirement} and foo>=1.2,<2.0.0, we can\n"
        f"         conclude that agentkernel[auth]{clause} cannot be used.\n"
    )


class FakeUv:
    """`CommandRunner.run` for the tests: each `uv lock` rewrites the lock the way uv would.

    `uv lock --upgrade` and a bare `--upgrade-package <name>` take the newest version the release on PyPI allows
    (LATEST); `--upgrade-package "<name><bound>"` takes the newest inside the bound (INSIDE), and uv moves the
    packages in `also[name]` with it. A package not named keeps its locked version. `fail[name]` is the error a
    pull-back of that package prints before failing; `sync` is the install check's exit code.
    """

    LATEST: ClassVar[dict[str, str]] = {
        "agentkernel": "0.9.5",
        "foo": "3.0.1",
        "bar": "3.2",
        "baz": "1.5",
        "qux": "0.17.7",
    }
    INSIDE: ClassVar[dict[str, str]] = {"foo": "1.3.1", "bar": "2.5", "qux": "0.20.1"}

    def __init__(self, also: dict | None = None, fail: dict | None = None, sync: int = 0):
        self.also = also or {}
        self.fail = fail or {}
        self.sync = sync
        self.commands: list[tuple[str, list[str]]] = []

    def __call__(self, command: list[str], cwd: Path, log: Path) -> int:
        self.commands.append((cwd.name, command))
        if command[:2] == ["uv", "sync"]:
            return self.sync
        lock = cwd / "uv.lock"
        packages = read_toml(lock)["package"]
        root = next(p for p in packages if p.get("source") == {"virtual": "."})
        extras = next(d.get("extra", []) for d in root["dependencies"] if d["name"] == "agentkernel")
        versions = {p["name"]: p["version"] for p in packages if p is not root}
        if command[2:3] == ["--upgrade"]:
            versions = {name: self.LATEST.get(name, version) for name, version in versions.items()}
        for arg in (a for i, a in enumerate(command) if command[i - 1] == "--upgrade-package"):
            name = re.match(r"[\w.-]+", arg)[0]
            if name == arg:
                versions[name] = self.LATEST.get(name, versions.get(name))
                continue
            if name in self.fail:
                with log.open("a") as handle:
                    handle.write(self.fail[name])
                return 1
            versions[name] = self.INSIDE[name]
            versions.update(self.also.get(name, {}))
        lock.write_text(_lock(*sorted(versions.items()), root=root["name"], extras=extras))
        return 0


class BoundsTest(unittest.TestCase):
    """A fake repo: `ak-py` declares foo>=1.2,<2.0.0 and qux>=0.20,<0.21 and, in an extra, bar>=2,<3; examples lock
    agentkernel from PyPI."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.write(
            "ak-py/pyproject.toml",
            _pyproject(
                "agentkernel", ["foo>=1.2,<2.0.0", "qux>=0.20,<0.21"], {"auth": ["bar>=2,<3"]}, {"dev": ["foo>=3"]}
            ),
        )
        self.write("ak-py/uv.lock", _lock(("agentkernel", "0.9.5"), ("foo", "1.3.1"), ("bar", "2.1")))
        self.write("examples/good/pyproject.toml", _pyproject("good", ["agentkernel[auth]>=0.9.5"]))
        self.write(
            "examples/good/uv.lock",
            _lock(("agentkernel", "0.9.5"), ("foo", "1.3.1"), ("bar", "2.5"), root="good", extras=["auth"]),
        )
        self.write(BAD, _pyproject("bad", ["agentkernel[auth]>=0.9.5", "baz"]))
        self.write(
            "examples/bad/uv.lock",
            _lock(
                ("agentkernel", "0.9.5"), ("foo", "3.0.1"), ("bar", "3.2"), ("baz", "1.4"), root="bad", extras=["auth"]
            ),
        )
        # Locks bar 3.2 too, but never installs the `auth` extra that bounds it.
        self.write("examples/noextra/pyproject.toml", _pyproject("noextra", ["agentkernel>=0.9.5", "bar"]))
        self.write(
            "examples/noextra/uv.lock",
            _lock(("agentkernel", "0.9.5"), ("foo", "1.3.1"), ("bar", "3.2"), root="noextra"),
        )
        # Carries foo 3.0.1 but not agentkernel: nothing of this repo's bounds applies to it.
        self.write("examples/other/pyproject.toml", _pyproject("other", ["foo"]))
        self.write("examples/other/uv.lock", _lock(("foo", "3.0.1")))
        # One package locked at two versions (a marker split): the version outside the bound is the drift.
        self.write("examples/multi/pyproject.toml", _pyproject("multi", ["agentkernel>=0.9.5"]))
        self.write(
            "examples/multi/uv.lock", _lock(("agentkernel", "0.9.5"), ("foo", "1.3.1"), ("foo", "3.0.1"), root="multi")
        )
        # Below a floor the branch raised: the pull-back moves qux up, from 0.17 to 0.20.
        self.write("examples/low/pyproject.toml", _pyproject("low", ["agentkernel>=0.9.5"]))
        self.write(
            "examples/low/uv.lock", _lock(("agentkernel", "0.9.5"), ("foo", "1.3.1"), ("qux", "0.17.7"), root="low")
        )
        # Two examples share a project name; one declares baz>=5, which must not bound the other's lock.
        self.write("examples/twin-a/pyproject.toml", _pyproject("twin", ["agentkernel>=0.9.5", "baz>=5"]))
        self.write("examples/twin-a/uv.lock", _lock(("agentkernel", "0.9.5"), ("baz", "5.1"), root="twin"))
        self.write("examples/twin-b/pyproject.toml", _pyproject("twin", ["agentkernel>=0.9.5"]))
        self.write("examples/twin-b/uv.lock", _lock(("agentkernel", "0.9.5"), ("baz", "1.4"), root="twin"))
        git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run([*git, "init", "-q"], cwd=self.root, check=True)
        subprocess.run([*git, "add", "."], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "base"], cwd=self.root, check=True)
        self.state = State(self.root / "state")
        self.repo = Repo(self.root)
        self.log = self.state.path("logs/test.log")
        self.log.write_text("")
        # No test asks OSV: a version has no known vulnerability unless a test says otherwise.
        advisories = mock.patch.object(dependency_caps.Advisories, "known", return_value=[])
        self.advisories = advisories.start()
        self.addCleanup(advisories.stop)
        # No test asks PyPI: every package has had a final release unless a test says otherwise.
        releases = mock.patch.object(dependency_caps.Releases, "has_final", return_value=True)
        self.releases = releases.start()
        self.addCleanup(releases.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def manifest(self, relative: str = BAD) -> Manifest:
        return Manifest(self.root, relative)

    def violations(self) -> list[dict]:
        bounds = Bounds(self.repo)
        return [v for m in self.repo.manifests() for v in bounds.violations(m)]

    def found(self) -> set[tuple[str, str, str, str]]:
        return {(v["manifest"], v["package"], v["version"], v["requirement"]) for v in self.violations()}

    def pull_back(self, uv: FakeUv, relative: str = BAD, minimums: dict | None = None) -> tuple[int, list[dict]]:
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            return Bounds(self.repo).pull_back(self.manifest(relative), self.log, minimums or {})

    @staticmethod
    def outcomes(entries: list[dict]) -> dict[str, str]:
        return {e["package"]: e["outcome"] for e in entries}

    # ---- what counts as a drift ----

    def test_a_lock_outside_the_declared_bounds_is_a_violation(self):
        self.assertIn((BAD, "foo", "3.0.1", ">=1.2,<2.0.0"), self.found())
        self.assertIn((BAD, "bar", "3.2", ">=2,<3"), self.found())
        self.assertIn(("examples/low/pyproject.toml", "qux", "0.17.7", ">=0.20,<0.21"), self.found())

    def test_a_lock_inside_the_bounds_and_the_source_itself_are_not(self):
        manifests = {v["manifest"] for v in self.violations()}
        self.assertNotIn("examples/good/pyproject.toml", manifests)
        self.assertNotIn("ak-py/pyproject.toml", manifests)

    def test_a_lock_without_the_repo_package_is_not_checked(self):
        self.assertNotIn("examples/other/pyproject.toml", {v["manifest"] for v in self.violations()})

    def test_every_locked_version_is_checked(self):
        self.assertIn(("examples/multi/pyproject.toml", "foo", "3.0.1", ">=1.2,<2.0.0"), self.found())
        self.assertNotIn(("examples/multi/pyproject.toml", "foo", "1.3.1", ">=1.2,<2.0.0"), self.found())

    def test_an_extra_the_lock_does_not_install_bounds_nothing(self):
        self.assertNotIn("examples/noextra/pyproject.toml", {v["manifest"] for v in self.violations()})

    def test_dependency_groups_do_not_bound_anyone(self):
        """A dev group is not in the wheel's metadata: foo>=3 in ak-py's dev group must not flag foo 1.3.1."""
        self.assertNotIn(("examples/good/pyproject.toml", "foo", "1.3.1", ">=3"), self.found())

    def test_each_violation_names_the_source_package(self):
        [bad] = [v for v in self.violations() if v["manifest"] == BAD and v["package"] == "foo"]
        self.assertEqual(bad["source"], "agentkernel")

    def test_a_lock_s_own_project_is_not_a_source(self):
        """Examples share project names, and a lock lists its own project: twin-b's lock is not bound by twin-a."""
        self.assertEqual([v for v in self.violations() if v["source"] == "twin"], [])

    # ---- command `bounds` ----

    def test_the_command_fails_and_lists_each_drift(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = Bounds(self.repo).run()
        self.assertEqual(code, 1)
        self.assertIn(f"{BAD}: foo 3.0.1 is outside agentkernel's >=1.2,<2.0.0", out.getvalue())
        self.assertIn('uv lock --upgrade-package "<package><requirement>"', out.getvalue())
        self.assertIn("only a new release fixes", out.getvalue())

    def test_the_command_passes_quietly_when_nothing_drifted(self):
        for relative, packages, root, extras in [
            ("examples/bad/uv.lock", [("foo", "1.3.1"), ("bar", "2.5")], "bad", ["auth"]),
            ("examples/multi/uv.lock", [("foo", "1.3.1")], "multi", []),
            ("examples/low/uv.lock", [("qux", "0.20.1")], "low", []),
        ]:
            self.write(relative, _lock(("agentkernel", "0.9.5"), *packages, root=root, extras=extras))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(Bounds(self.repo).run(), 0)

    # ---- the pull-back ----

    def test_each_drifted_package_is_pulled_back_inside_its_bound(self):
        uv = FakeUv()
        code, entries = self.pull_back(uv)

        self.assertEqual(code, 0)
        self.assertEqual(
            [command for _, command in uv.commands],
            [
                ["uv", "lock", "--upgrade-package", "bar>=2,<3"],
                ["uv", "lock", "--upgrade-package", "foo>=1.2,<2.0.0"],
            ],
        )
        self.assertIn(
            {
                "package": "foo",
                "old": ["3.0.1"],
                "requirement": ">=1.2,<2.0.0",
                "source": "agentkernel",
                "outcome": "pulled",
                "new": "1.3.1",
            },
            entries,
        )
        self.assertEqual(self.outcomes(entries), {"foo": "pulled", "bar": "pulled"})
        self.assertEqual(Bounds(self.repo).violations(self.manifest()), [])

    def test_the_drifted_package_itself_may_leave_its_line_to_reach_the_bound(self):
        """qux 0.17.7 -> 0.20.1 crosses minor lines, but the branch wheel requires it."""
        code, entries = self.pull_back(FakeUv(), "examples/low/pyproject.toml")
        self.assertEqual((code, self.outcomes(entries)), (0, {"qux": "pulled"}))

    def test_a_pull_back_that_takes_another_package_onto_a_new_line_is_put_back(self):
        lock = self.manifest().lock.read_text()
        code, entries = self.pull_back(FakeUv(also={"foo": {"baz": "2.0"}}))

        self.assertEqual(code, 0)
        self.assertEqual(self.outcomes(entries), {"bar": "pulled", "foo": "kept"})
        [kept] = [e for e in entries if e["outcome"] == "kept"]
        self.assertIn("baz 1.4 -> 2.0", kept["note"])
        self.assertEqual(self.manifest().locked()["foo"], "3.0.1")
        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertNotEqual(self.manifest().lock.read_text(), lock)  # bar's pull-back stays

    def test_a_pull_back_below_a_security_minimum_is_put_back(self):
        code, entries = self.pull_back(FakeUv(also={"foo": {"baz": "1.2"}}), minimums={"baz": "1.4"})

        self.assertEqual((code, self.outcomes(entries)), (0, {"bar": "pulled", "foo": "kept"}))
        [kept] = [e for e in entries if e["outcome"] == "kept"]
        self.assertIn("baz 1.2", kept["note"])
        self.assertIn("security", kept["note"])
        self.assertEqual(self.manifest().locked()["baz"], "1.4")

    def test_a_bound_the_release_rules_out_waits_for_the_next_release(self):
        """uv names the release `agentkernel[auth]>=0.9.5` (0.13), `==0.9.5` (older), or groups every version of
        it: each is recognised."""
        lock = self.manifest().lock.read_text()
        grouped = (
            "error: No solution found when resolving dependencies:\n"
            "  cause: Because all versions of agentkernel[auth] depend on foo>=3,<4 and you require foo>=1.2,<2.0.0,\n"
            "         we can conclude that your requirements are unsatisfiable.\n"
        )
        for error in (_release_error(">=0.9.5", "foo>=3,<4"), _release_error("==0.9.5", "foo>=3,<4"), grouped):
            with self.subTest(error=error.splitlines()[1]):
                self.manifest().lock.write_text(lock)
                self.log.write_text("")
                uv = FakeUv(fail={"foo": error})
                code, entries = self.pull_back(uv)

                self.assertEqual(code, 0)
                self.assertEqual(self.outcomes(entries), {"bar": "pulled", "foo": "release"})
                self.assertEqual(self.manifest().locked()["bar"], "2.5")

    def test_a_release_that_allows_the_bound_does_not_excuse_the_drift(self):
        """The release depends on foo, but foo>=1,<3 admits the bound: something else blocks it, so it fails."""
        code, _ = self.pull_back(FakeUv(fail={"foo": _release_error("==0.9.5", "foo>=1,<3")}))
        self.assertNotEqual(code, 0)

    def test_only_the_failed_attempt_s_output_is_read(self):
        """An earlier attempt's release error in the same log does not excuse a later, unrelated failure."""
        self.log.write_text(_release_error(">=0.9.5", "foo>=3,<4"))
        code, _ = self.pull_back(FakeUv(fail={"foo": "error: Failed to fetch: network unreachable\n"}))
        self.assertNotEqual(code, 0)

    def test_a_pull_back_that_fails_otherwise_fails_the_check(self):
        code, entries = self.pull_back(FakeUv(fail={"bar": "error: Failed to fetch: network unreachable\n"}))
        self.assertNotEqual(code, 0)
        self.assertEqual(entries, [])

    def test_a_pull_back_that_leaves_the_package_outside_fails_the_check(self):
        with mock.patch.object(dependency_caps.CommandRunner, "run", return_value=0):
            code, _ = Bounds(self.repo).pull_back(self.manifest(), self.log, {})
        self.assertNotEqual(code, 0)

    def test_disjoint_reads_each_kind_of_clause(self):
        cases = [
            ("==2.0", "<2.0", True),
            (">=1.89.2,<1.90.dev0", ">=1.95.0,<1.96", True),
            ("~=1.89.2", ">=1.95.0", True),
            ("==1.2.*", ">=1.3", True),
            (">=1,<3", "<2", False),
            (">=1", "!=1.5", False),
            ("<=2.0", ">=2.0", False),
        ]
        for first, second, expected in cases:
            with self.subTest(first=first, second=second):
                self.assertEqual(Bounds.disjoint(first, second), expected)

    # ---- inside the update's checks ----

    def check(self, uv: FakeUv, manifests: list[str] = (BAD,)) -> dict:
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv), redirect_stdout(io.StringIO()):
            Checker(self.repo, self.state, 1).run([self.manifest(m) for m in manifests], upgrade=True, holds={})
        return self.state.load("results.json", {})[manifests[0]]

    def test_update_pulls_back_after_the_lock_and_before_the_install_check(self):
        uv = FakeUv()
        result = self.check(uv)

        commands = [command[:3] for _, command in uv.commands]
        self.assertEqual(
            commands,
            [
                ["uv", "lock", "--upgrade"],
                ["uv", "lock", "--upgrade-package"],
                ["uv", "lock", "--upgrade-package"],
                ["uv", "sync", "--frozen"],
            ],
        )
        self.assertEqual((result["status"], result["step"]), ("pass", "uv sync"))
        self.assertEqual(self.outcomes(self.state.load("bounds.json", {})[BAD]), {"foo": "pulled", "bar": "pulled"})
        self.assertEqual(Bounds(self.repo).violations(self.manifest()), [])

    def test_the_install_check_covers_the_pulled_back_lock(self):
        result = self.check(FakeUv(sync=1))
        self.assertEqual((result["status"], result["step"]), ("fail", "uv sync"))

    def test_a_failed_pull_back_fails_the_check_at_its_own_step(self):
        result = self.check(FakeUv(fail={"bar": "error: Failed to fetch: network unreachable\n"}))
        self.assertEqual((result["status"], result["step"]), ("fail", "uv lock (bounds)"))
        self.assertIn("network unreachable", Path(result["log"]).read_text())

    def test_a_failed_lock_is_not_pulled_back_and_keeps_its_log(self):
        uv = FakeUv()

        def failing_lock(command, cwd, log):
            if command[:3] == ["uv", "lock", "--upgrade"]:
                with log.open("a") as handle:
                    handle.write("error: resolver says no\n")
                return 1
            return uv(command, cwd, log)

        result = self.check(failing_lock)
        self.assertEqual((result["status"], result["step"]), ("fail", "uv lock"))
        self.assertIn("resolver says no", Path(result["log"]).read_text())
        self.assertEqual(uv.commands, [])
        self.assertEqual(self.state.load("bounds.json", {})[BAD], [])

    def test_a_hold_re_check_ends_inside_the_bounds_and_the_report_agrees(self):
        """`hold` re-locks from the base lock, which resolves agentkernel's release again and brings the drift
        back; the pull-back runs in that re-check too, so the lock that ships and the report agree."""
        uv = FakeUv()
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv), redirect_stdout(io.StringIO()):
            Snapshotter(self.repo, self.state).run()
            Checker(self.repo, self.state, 1).run([self.manifest()], upgrade=True, holds={})
            self.state.path("holds.jsonl").write_text(
                json.dumps({"manifest": BAD, "package": "baz", "reason": "1.5 breaks the example"}) + "\n"
            )
            uv.commands.clear()
            Holds(self.repo, self.state, 1).run()
            Reporter(self.repo, self.state, "1").run()

        relocked = [c for _, c in uv.commands if "foo" in c]  # the hold's re-lock frees foo again (no bound)
        self.assertTrue(relocked, uv.commands)
        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertEqual(Bounds(self.repo).violations(self.manifest()), [])
        body = self.state.path("pr-body.md").read_text()
        self.assertIn("- `foo` pulled back inside `agentkernel`'s `>=1.2,<2.0.0` (1 manifest(s))", body)

    def test_the_report_lists_each_outcome_and_skips_put_back_manifests(self):
        entry = {"old": ["3.0.1"], "requirement": ">=1.2,<2.0.0", "source": "agentkernel"}
        self.state.save(
            "bounds.json",
            {
                BAD: [
                    {"package": "foo", **entry, "outcome": "release"},
                    {
                        "package": "bar",
                        **entry,
                        "outcome": "kept",
                        "note": "it takes baz 1.4 -> 2.0 onto a new version line",
                    },
                ],
                "examples/multi/pyproject.toml": [{"package": "qux", **entry, "outcome": "pulled", "new": "1.3.1"}],
            },
        )
        self.state.save("reverted.json", ["examples/multi/pyproject.toml"])
        with redirect_stdout(io.StringIO()):
            Reporter(self.repo, self.state, "1").run()

        body = self.state.path("pr-body.md").read_text()
        self.assertIn("- `foo`: the published `agentkernel` requires a version outside its branch bound", body)
        self.assertIn(
            "- `bar` outside `agentkernel`'s `>=1.2,<2.0.0`: it takes baz 1.4 -> 2.0 onto a new version line", body
        )
        self.assertNotIn("`qux` pulled back", body)

    def open_reason(self, package: str, path: str, patched: str | None) -> str:
        alert = {"package": package, "ecosystem": "pip", "manifest_path": path, "severity": "high", "patched": patched}
        self.state.save("alerts.json", [alert])
        _, _, still = Reporter(self.repo, self.state, "1").alert_status()
        self.assertEqual(len(still), 1)
        return still[0]

    def test_an_alert_on_a_manifest_that_is_gone_says_so_even_without_a_patch(self):
        self.assertIn("no longer in the repo", self.open_reason("pillow", "examples/gone/uv.lock", "12.0.0"))
        self.assertIn("no longer in the repo", self.open_reason("pyjwt", "examples/gone/uv.lock", None))

    def test_a_fix_the_published_release_blocks_waits_for_the_next_release(self):
        self.state.save(
            "changes.json",
            [{"kind": "blocked", "manifest": BAD, "package": "baz", "note": "no version", "release": "agentkernel"}],
        )
        reason = self.open_reason("baz", "examples/bad/uv.lock", "2.0")
        self.assertIn("waits for the next `agentkernel` release", reason)
        self.assertNotIn("code change", reason)

    def test_a_drift_the_release_keeps_waits_for_the_next_release(self):
        entry = {"package": "foo", "old": ["3.0.1"], "requirement": ">=1.2,<2.0.0", "source": "agentkernel"}
        self.state.save("bounds.json", {BAD: [{**entry, "outcome": "release"}]})
        reason = self.open_reason("foo", "examples/bad/uv.lock", "3.1")
        self.assertIn("waits for the next `agentkernel` release", reason)

    def test_an_unsatisfiable_fix_names_the_release_that_blocks_it(self):
        log = self.state.path("logs/bad.log")
        log.write_text(
            "error: No solution found when resolving dependencies:\n"
            "  cause: Because agentkernel[auth]>=0.9.5 depends on baz>=1.0,<1.5 and your project depends on baz>=2.0\n"
        )
        self.assertEqual(self.blocked_by(), [("baz", "agentkernel")])

    def test_a_release_that_allows_the_fix_is_not_blamed(self):
        """uv names agentkernel, but its baz>=1.0,<3 allows the fix (2.0); another package's baz<2 blocks it."""
        log = self.state.path("logs/bad.log")
        log.write_text(
            "error: No solution found when resolving dependencies:\n"
            "  cause: Because agentkernel[auth]>=0.9.5 depends on baz>=1.0,<3 and foo>=1 depends on baz<2,\n"
            "  and your project depends on baz>=2.0, we can conclude that your project's requirements are\n"
            "  unsatisfiable\n"
        )
        self.assertEqual(self.blocked_by(log), [("baz", None)])

    def blocked_by(self, log: Path | None = None) -> list[tuple[str, str | None]]:
        """Block baz (fix 2.0) after the failed lock in `log`: [(package, the release blamed)]."""
        log = log or self.state.path("logs/bad.log")
        alert = {"package": "baz", "ecosystem": "pip", "manifest_path": "examples/bad/uv.lock", "patched": "2.0"}
        self.state.save("alerts.json", [{**alert, "severity": "high"}])
        self.state.save(
            "changes.json", [{"kind": "security", "manifest": BAD, "package": "baz", "old": "baz", "new": "baz>=2.0"}]
        )
        results = {BAD: {"status": "fail", "step": "uv lock", "log": str(log)}}
        with redirect_stdout(io.StringIO()):
            Checker(self.repo, self.state, 1).block_unsatisfiable([self.manifest()], results)
        blocked = [c for c in self.state.load("changes.json", []) if c["kind"] == "blocked"]
        return [(c["package"], c.get("release")) for c in blocked]

    def test_an_alert_the_lift_could_not_reach_names_why(self):
        outcome = {"package": "baz", "minimum": "2.0", "outcome": "blocked", "reason": "Because logfire<5 caps baz"}
        self.state.save("lifted.json", {BAD: [outcome]})
        self.assertIn("Because logfire<5 caps baz", self.open_reason("baz", "examples/bad/uv.lock", "2.0"))

    def test_the_report_lists_each_package_moved_for_a_security_fix(self):
        lifted = {"package": "foo", "minimum": "1.3", "outcome": "lifted", "new": "1.3.1", "moves": ["bar 2.1 -> 3.2"]}
        self.state.save("lifted.json", {BAD: [lifted], "examples/good/pyproject.toml": [lifted]})
        self.assertEqual(
            Reporter(self.repo, self.state, "1").lift_lines(),
            ["- bar 2.1 -> 3.2: needed for the `foo` 1.3 security fix (2 manifest(s))"],
        )

    def lift(self, uv: FakeUv, minimum: str = "2.0", hold: set | None = None) -> LockGuard:
        uv.INSIDE = {**FakeUv.INSIDE, "baz": "2.1"}
        guard = LockGuard(self.manifest(), self.manifest().locked(), None, {"baz"}, None, {"baz": minimum})
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            guard.lift(self.log, hold or set())
        return guard

    def test_a_lift_reaches_the_patched_version_and_names_what_moved_to_a_new_line(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "4.0"}}))

        self.assertEqual(self.manifest().locked()["baz"], "2.1")
        [outcome] = guard.lifts
        self.assertEqual((outcome["outcome"], outcome["new"]), ("lifted", "2.1"))
        self.assertEqual(outcome["moves"], ["bar 3.2 -> 4.0"])

    def test_a_lift_reports_a_clean_downgrade_it_needs(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "3.0"}}))  # bar 3.0 has no known vulnerability

        self.assertEqual(guard.lifts[0]["outcome"], "lifted")
        self.assertEqual(guard.lifts[0]["moves"], ["bar 3.2 -> 3.0 (down)"])
        guard.reconcile({"baz": "2.1", "bar": "3.0"})
        self.assertEqual(guard.lifts[0]["moves"], ["bar 3.2 -> 3.0 (down)"])
        guard.reconcile({"baz": "2.1", "bar": "3.2"})  # a later step took bar back up
        self.assertEqual(guard.lifts[0]["moves"], [])

    def test_a_package_that_is_already_patched_is_left_alone(self):
        uv = FakeUv()
        guard = self.lift(uv, minimum="1.4")
        self.assertEqual((guard.lifts, uv.commands), ([], []))

    def test_a_lift_uv_cannot_solve_is_put_back_with_uv_s_reason(self):
        error = "Because x depends on baz<2 and y, we can conclude that logfire>=4,<5 cannot be used.\n"
        guard = self.lift(FakeUv(fail={"baz": error}))

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        [outcome] = guard.lifts
        self.assertEqual(outcome["outcome"], "blocked")
        self.assertIn("logfire>=4,<5 cannot be used", outcome["reason"])

    def test_a_lift_that_moves_a_held_package_is_put_back(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "4.0"}}), hold={"bar"})

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertIn("bar", guard.lifts[0]["reason"])
        self.assertIn("held back", guard.lifts[0]["reason"])

    def test_a_lift_that_needs_a_pre_release_is_put_back(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "4.0.dev1"}}))

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertIn("pre-release of bar", guard.lifts[0]["reason"])

    def test_a_lift_that_takes_another_patched_package_below_its_fix_is_put_back(self):
        uv = FakeUv(also={"baz": {"bar": "2.0"}})
        uv.INSIDE = {**FakeUv.INSIDE, "baz": "2.1"}
        guard = LockGuard(
            self.manifest(), self.manifest().locked(), None, {"baz", "bar"}, None, {"baz": "2.0", "bar": "3.0"}
        )
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            guard.lift(self.log, set())

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertIn("below a security fix", next(o for o in guard.lifts if o["package"] == "baz")["reason"])

    def test_a_lift_may_bring_in_a_new_package_that_only_ever_ships_pre_releases(self):
        self.releases.side_effect = lambda package: package != "otel-contrib"
        guard = self.lift(FakeUv(also={"baz": {"otel-contrib": "0.67b1"}}))

        self.assertEqual(guard.lifts[0]["outcome"], "lifted")
        self.releases.assert_called_with("otel-contrib")

    def test_a_lift_that_brings_in_a_pre_release_of_a_new_package_with_final_releases_is_put_back(self):
        guard = self.lift(FakeUv(also={"baz": {"crewai": "1.16.0a1"}}))  # has_final: True
        self.assertIn("pre-release of crewai", guard.lifts[0]["reason"])

    def test_a_new_pre_release_pypi_cannot_be_asked_about_is_put_back(self):
        self.releases.return_value = None
        guard = self.lift(FakeUv(also={"baz": {"otel-contrib": "0.67b1"}}))
        self.assertIn("pre-release of otel-contrib", guard.lifts[0]["reason"])

    def test_a_lift_may_move_a_package_that_was_on_a_pre_release_already(self):
        self.write(
            "examples/bad/uv.lock",
            _lock(("agentkernel", "0.9.5"), ("bar", "0.63b1"), ("baz", "1.4"), root="bad", extras=["auth"]),
        )
        guard = self.lift(FakeUv(also={"baz": {"bar": "0.66b2"}}))

        self.assertEqual(guard.lifts[0]["outcome"], "lifted")
        self.assertEqual(self.manifest().locked()["baz"], "2.1")

    def test_a_lift_is_not_blamed_for_a_fix_that_was_blocked_before_it(self):
        uv = FakeUv()
        uv.INSIDE = {**FakeUv.INSIDE, "baz": "2.1"}
        minimums = {"baz": "2.0", "bar": "9.0"}  # bar 3.2 is below its fix already, and the lift leaves it there
        guard = LockGuard(self.manifest(), self.manifest().locked(), None, set(minimums), None, minimums)
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            guard.lift(self.log, set())

        self.assertEqual(next(o for o in guard.lifts if o["package"] == "baz")["outcome"], "lifted")

    # ---- marker splits: a package locked at two versions is patched only when both are ----

    def split(self) -> None:
        """baz 1.4 for one platform or extra, 2.1 for another."""
        self.write(
            "examples/bad/uv.lock",
            _lock(
                ("agentkernel", "0.9.5"), ("bar", "3.2"), ("baz", "1.4"), ("baz", "2.1"), root="bad", extras=["auth"]
            ),
        )

    def test_a_lift_reaches_the_old_version_of_a_marker_split(self):
        self.split()
        guard = self.lift(FakeUv())  # FakeUv relocks baz once, at 2.1

        self.assertEqual(guard.lifts[0]["outcome"], "lifted")
        self.assertEqual(self.manifest().locked(lowest=True)["baz"], "2.1")

    def test_a_lift_that_keeps_the_old_version_of_a_marker_split_is_put_back(self):
        self.split()
        text = (self.root / "examples/bad/uv.lock").read_text()
        guard = LockGuard(self.manifest(), self.manifest().locked(), None, {"baz"}, None, {"baz": "2.0"})
        with mock.patch.object(dependency_caps.CommandRunner, "run", return_value=0):  # uv changes nothing
            guard.lift(self.log, set())

        self.assertEqual(guard.lifts[0]["outcome"], "blocked")
        self.assertIn("below 2.0", guard.lifts[0]["reason"])
        self.assertEqual((self.root / "examples/bad/uv.lock").read_text(), text)

    def lift_to(self, bar: tuple[str, ...], after: tuple[str, ...], hold: set | None = None) -> LockGuard:
        """bar locked at several versions; the baz lift turns them into `after` while the highest stays the same."""

        def packages(*versions: str, baz: str) -> str:
            return _lock(("agentkernel", "0.9.5"), *(("bar", v) for v in versions), ("baz", baz), root="bad")

        self.write("examples/bad/uv.lock", packages(*bar, baz="1.4"))

        def uv(command: list[str], cwd: Path, log: Path) -> int:
            (cwd / "uv.lock").write_text(packages(*after, baz="2.1"))
            return 0

        guard = LockGuard(self.manifest(), self.manifest().locked(), None, {"baz"}, None, {"baz": "2.0"})
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            guard.lift(self.log, hold or set())
        return guard

    def test_a_lift_that_moves_a_held_package_s_other_version_is_put_back(self):
        guard = self.lift_to(("2.5", "3.2"), ("3.0", "3.2"), hold={"bar"})
        self.assertIn("would move bar", guard.lifts[0]["reason"])

    def test_a_lift_that_brings_a_pre_release_under_the_highest_version_is_put_back(self):
        guard = self.lift_to(("2.5", "4.0"), ("3.0b1", "4.0"))
        self.assertIn("pre-release of bar", guard.lifts[0]["reason"])

    def test_a_downgrade_inside_a_marker_split_is_checked(self):
        self.advisories.side_effect = lambda package, version: (
            ["GHSA-xxxx"] if (package, version) == ("bar", "2.0") else []
        )
        guard = self.lift_to(("1.0", "3.0", "5.0"), ("1.0", "2.0", "5.0"))  # lowest and highest stay the same
        self.assertIn("bar 2.0 (GHSA-xxxx)", guard.lifts[0]["reason"])

    def test_a_downgrade_of_the_lift_target_itself_is_checked(self):
        """baz 1.4 and 4.0 resolve to 3.0: patched (>= 2.0), but 4.0 -> 3.0 is a downgrade."""
        self.write("examples/bad/uv.lock", _lock(("agentkernel", "0.9.5"), ("baz", "1.4"), ("baz", "4.0"), root="bad"))
        self.advisories.side_effect = lambda package, version: (
            ["GHSA-yyyy"] if (package, version) == ("baz", "3.0") else []
        )

        def uv(command: list[str], cwd: Path, log: Path) -> int:
            (cwd / "uv.lock").write_text(_lock(("agentkernel", "0.9.5"), ("baz", "3.0"), root="bad"))
            return 0

        guard = LockGuard(self.manifest(), self.manifest().locked(), None, {"baz"}, None, {"baz": "2.0"})
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            guard.lift(self.log, set())
        self.assertIn("baz 3.0 (GHSA-yyyy)", guard.lifts[0]["reason"])

    def test_the_report_counts_the_old_version_of_a_marker_split_as_open(self):
        self.split()
        self.assertNotIn("no longer in the repo", self.open_reason("baz", "examples/bad/uv.lock", "2.0"))

    def test_a_pull_back_that_takes_the_old_version_of_a_marker_split_below_its_fix_is_put_back(self):
        same = {"baz": "2.1"}
        reason = Bounds.conflict("foo", same, same, {"baz": "2.0"}, ({"baz": "2.1"}, {"baz": "1.4"}))
        self.assertIn("below a security fix", reason)

    # ---- a downgrade a lift brings along ----

    def test_a_lift_that_takes_a_package_down_onto_a_known_vulnerability_is_put_back(self):
        self.advisories.side_effect = lambda package, version: ["GHSA-xxxx"] if package == "bar" else []
        guard = self.lift(FakeUv(also={"baz": {"bar": "3.0"}}))

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertIn("bar 3.0 (GHSA-xxxx)", guard.lifts[0]["reason"])
        self.advisories.assert_called_with("bar", "3.0")

    def test_a_lift_whose_downgrade_cannot_be_checked_is_put_back(self):
        self.advisories.return_value = None
        guard = self.lift(FakeUv(also={"baz": {"bar": "3.0"}}))

        self.assertEqual(self.manifest().locked()["baz"], "1.4")
        self.assertIn("could not be checked", guard.lifts[0]["reason"])

    def test_a_lift_with_a_clean_downgrade_stands_and_upgrades_are_not_looked_up(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "3.0", "foo": "3.5"}}))

        self.assertEqual(guard.lifts[0]["outcome"], "lifted")
        self.assertEqual([c.args for c in self.advisories.call_args_list], [("bar", "3.0")])

    def test_a_re_check_keeps_a_lift_that_moves_a_package_held_only_for_its_version_line(self):
        """bar is held for crossing its line on `--upgrade`, then the baz lift moves it anyway. A second check of the
        manifest (a hold, or a blocked fix) must not treat bar as held by a failed check and undo the lift."""
        relative = "examples/lift/pyproject.toml"
        self.write(relative, _pyproject("lift", ["agentkernel>=0.9.5", "bar", "baz"]))
        self.write(
            "examples/lift/uv.lock", _lock(("agentkernel", "0.9.5"), ("bar", "2.1"), ("baz", "1.4"), root="lift")
        )
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "lift"], cwd=self.root)
        alert = {"package": "baz", "ecosystem": "pip", "manifest_path": "examples/lift/uv.lock", "patched": "2.0"}
        uv = FakeUv(also={"baz": {"bar": "3.2"}})
        uv.INSIDE = {**FakeUv.INSIDE, "baz": "2.1"}
        manifest = self.manifest(relative)
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv), redirect_stdout(io.StringIO()):
            Snapshotter(self.repo, self.state).run()
            self.state.save("alerts.json", [{**alert, "severity": "high"}])
            Checker(self.repo, self.state, 1).run([manifest], upgrade=True, holds={})
            self.assertEqual(manifest.locked()["baz"], "2.1")
            Checker(self.repo, self.state, 1).run([manifest], upgrade=False, holds={})

        self.assertEqual(manifest.locked()["baz"], "2.1")
        [outcome] = self.state.load("lifted.json", {})[relative]
        self.assertEqual(outcome["outcome"], "lifted", outcome)

        # A failed check that names bar still blocks the lift.
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv), redirect_stdout(io.StringIO()):
            Checker(self.repo, self.state, 1).run([manifest], upgrade=False, holds={relative: {"bar"}})
        [outcome] = self.state.load("lifted.json", {})[relative]
        self.assertEqual(outcome["outcome"], "blocked", outcome)

    # ---- a lift's moves are reported only when they ship ----

    def test_a_move_a_later_step_undid_is_not_reported(self):
        guard = self.lift(FakeUv(also={"baz": {"bar": "4.0"}}))
        guard.reconcile({"baz": "2.1", "bar": "2.5"})  # the pull-back took bar back inside its bound

        self.assertEqual(guard.lifts[0]["moves"], [])
        guard.lifts[0]["moves"] = ["bar 3.2 -> 4.0"]
        guard.reconcile({"baz": "2.1", "bar": "4.1"})  # a later lift moved bar on, inside its new line
        self.assertEqual(guard.lifts[0]["moves"], ["bar 3.2 -> 4.1"])

    def test_the_report_keeps_fixes_waiting_for_a_release_apart_from_code_changes(self):
        self.state.save(
            "changes.json",
            [
                {"kind": "blocked", "manifest": BAD, "package": "baz", "note": "x", "release": "agentkernel"},
                {"kind": "blocked", "manifest": BAD, "package": "foo", "note": "the code breaks"},
            ],
        )
        with redirect_stdout(io.StringIO()):
            Reporter(self.repo, self.state, "1").run()
        body = self.state.path("pr-body.md").read_text()
        code_change = body.split("Security fixes blocked (need a code change):")[1].split("\n\n")[0]
        self.assertIn("`foo`", code_change)
        self.assertNotIn("`baz`", code_change)
        self.assertIn("- `baz`: the published `agentkernel` caps it below the fix", body)

    def commit_lock(self, *packages: tuple[str, str]) -> None:
        """Make `packages` the base lock of examples/bad (the commit the update starts from)."""
        self.write("examples/bad/uv.lock", _lock(*packages, root="bad", extras=["auth"]))
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "base"], cwd=self.root)

    def test_a_downgrade_says_so(self):
        self.commit_lock(("agentkernel", "0.9.5"), ("foo", "3.0.1"), ("bar", "3.2"), ("baz", "2.0"))
        self.write(
            "examples/bad/uv.lock",
            _lock(
                ("agentkernel", "0.9.5"), ("foo", "3.0.1"), ("bar", "3.2"), ("baz", "1.4"), root="bad", extras=["auth"]
            ),
        )
        rows, _ = Reporter(self.repo, self.state, "1").version_rows({"examples/bad"})
        self.assertIn("| baz | examples/bad/pyproject.toml | 2.0 -> 1.4 (downgrade) |", rows)


def _graph_lock(packages: dict[str, tuple[str, list[str]]]) -> str:
    """A lock of the project `app` with dependency edges: name -> (version, the names it depends on). A version may be
    "a|b" for a marker split (one package locked twice)."""
    text = LOCK_HEAD + '\n[[package]]\nname = "app"\nversion = "0.1.0"\nsource = { virtual = "." }\ndependencies = [\n'
    text += "".join(f'    {{ name = "{name}" }},\n' for name in sorted(packages)) + "]\n"
    for name, (versions, deps) in sorted(packages.items()):
        for version in versions.split("|"):
            text += _package(name, version)
            if deps:
                text += "dependencies = [\n" + "".join(f'    {{ name = "{d}" }},\n' for d in deps) + "]\n"
    return text


class Resolver:
    """`CommandRunner.run` that locks what `solve(held)` returns: `held` is every package the command does not
    let move (all of them may move on `uv lock --upgrade`; a re-lock lets move each `--upgrade-package`)."""

    def __init__(self, names: set[str], solve):
        self.names = names
        self.solve = solve
        self.locks: list[set[str]] = []

    def __call__(self, command: list[str], cwd: Path, log: Path) -> int:
        if command[:2] == ["uv", "sync"]:
            return 0
        if command[2:3] == ["--upgrade"]:
            held = set()
        else:
            upgraded = {
                re.match(r"[\w.-]+", a)[0] for i, a in enumerate(command) if command[i - 1] == "--upgrade-package"
            }
            held = self.names - upgraded
        self.locks.append(held)
        (cwd / "uv.lock").write_text(_graph_lock(self.solve(held)))
        return 0


class LockRulesTest(unittest.TestCase):
    """`LockGuard` keeps the update rules for every package that is not a security fix: no downgrade, no new version
    line, no new known vulnerability; and a lock that cannot keep them is put back as it was."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "app").mkdir()
        (self.root / "app/pyproject.toml").write_text(_pyproject("app"))
        self.log = self.root / "log.txt"
        self.log.write_text("")
        advisories = mock.patch.object(dependency_caps.Advisories, "known", return_value=[])
        self.advisories = advisories.start()
        self.addCleanup(advisories.stop)

    def guard(self, base: dict, solve, security: set | None = None) -> tuple[LockGuard, list[dict], Resolver]:
        text = _graph_lock(base)
        manifest = Manifest(self.root, "app/pyproject.toml")
        manifest.lock.write_text(text)
        guard = LockGuard(manifest, manifest.locked(), text, security or set())
        uv = Resolver(set(base), solve)
        with mock.patch.object(dependency_caps.CommandRunner, "run", side_effect=uv):
            code, entries = guard.run(self.log, upgrade=True, hold=set())
        self.assertEqual(code, 0)
        return guard, entries, uv

    def versions(self) -> dict[str, list[str]]:
        text = (self.root / "app/uv.lock").read_text()
        return {n: [str(v) for v in vs] for n, vs in LockDiff.versions(text).items()}

    def test_a_package_pulled_down_holds_what_pulled_it(self):
        """A new opik caps litellm, and that litellm caps filelock below the version locked: filelock must not go down,
        so litellm stays where it was, and opik still updates."""
        base = {"opik": ("2.2", ["litellm"]), "litellm": ("1.103", ["filelock"]), "filelock": ("4.3", [])}

        def solve(held):
            litellm = "1.103" if "litellm" in held else "1.105"
            filelock = "3.32" if litellm == "1.105" else ("4.3" if "filelock" in held else "4.4")
            return {
                "opik": ("2.2" if "opik" in held else "2.4", ["litellm"]),
                "litellm": (litellm, ["filelock"]),
                "filelock": (filelock, []),
            }

        guard, entries, _ = self.guard(base, solve)
        self.assertEqual(self.versions(), {"filelock": ["4.3"], "litellm": ["1.103"], "opik": ["2.4"]})
        self.assertEqual(guard.skipped, [])
        self.assertIn("filelock", {e["package"] for e in entries})

    def test_a_package_that_goes_down_holds_the_one_that_caps_it(self):
        """The opik lock: the new opik caps litellm below the version locked."""
        base = {"opik": ("2.2", ["litellm"]), "litellm": ("1.111", [])}

        def solve(held):
            opik = "2.2" if "opik" in held else "2.4"
            litellm = "1.105" if opik == "2.4" else ("1.111" if "litellm" in held else "1.112")
            return {"opik": (opik, ["litellm"]), "litellm": (litellm, [])}

        guard, _, _ = self.guard(base, solve)
        self.assertEqual(self.versions(), {"litellm": ["1.111"], "opik": ["2.2"]})

    def test_a_held_package_dragged_by_a_shared_pin_holds_the_one_that_moved_the_pin(self):
        """The opentelemetry lock: sdk 1.46 pins semantic-conventions 0.67, and each instrumentation pins it too, so
        holding the instrumentation alone cannot keep it on its line."""
        base = {"sdk": ("1.45", ["semconv"]), "semconv": ("0.66", []), "instr": ("0.66", ["semconv"])}

        def solve(held):
            sdk = "1.45" if "sdk" in held else "1.46"
            pinned = "0.67" if sdk == "1.46" else "0.66"
            return {"sdk": (sdk, ["semconv"]), "semconv": (pinned, []), "instr": (pinned, ["semconv"])}

        guard, _, _ = self.guard(base, solve)
        self.assertEqual(self.versions(), {"instr": ["0.66"], "sdk": ["1.45"], "semconv": ["0.66"]})
        self.assertEqual(guard.skipped, [])

    def test_a_moved_dependency_of_a_held_package_is_held_too(self):
        """b stays on its line (1.x), but a held package needs its old b, and c's update moves b."""
        base = {"a": ("0.5", ["b"]), "b": ("1.2", []), "c": ("1.0", ["b"])}

        def solve(held):
            c = "1.0" if "c" in held else "1.1"
            b = "1.3" if c == "1.1" or "b" not in held else "1.2"
            return {"a": ("0.5" if b == "1.2" else "0.6", ["b"]), "b": (b, []), "c": (c, ["b"])}

        guard, _, _ = self.guard(base, solve)
        self.assertEqual(self.versions(), {"a": ["0.5"], "b": ["1.2"], "c": ["1.0"]})

    def test_a_new_known_vulnerability_is_held_back(self):
        self.advisories.side_effect = lambda package, version: ["GHSA-1"] if (package, version) == ("x", "2.1") else []
        base = {"x": ("2.0", [])}
        guard, _, _ = self.guard(base, lambda held: {"x": ("2.0" if "x" in held else "2.1", [])})
        self.assertEqual(self.versions(), {"x": ["2.0"]})

    def test_a_version_osv_cannot_be_asked_about_is_held_back(self):
        self.advisories.return_value = None
        guard, _, _ = self.guard({"x": ("2.0", [])}, lambda held: {"x": ("2.0" if "x" in held else "2.1", [])})
        self.assertEqual(self.versions(), {"x": ["2.0"]})

    def test_a_marker_split_counts_every_version(self):
        """tiktoken 0.12 for old Pythons, 0.14 for new ones: collapsing to 0.14 moves the old copy to a new line."""
        base = {"tiktoken": ("0.12|0.14", [])}
        guard, _, _ = self.guard(base, lambda held: {"tiktoken": ("0.12|0.14" if "tiktoken" in held else "0.14", [])})
        self.assertEqual(self.versions(), {"tiktoken": ["0.12", "0.14"]})

    def test_a_security_fix_may_move_its_package(self):
        guard, _, _ = self.guard({"x": ("1.2", [])}, lambda held: {"x": ("1.2" if "x" in held else "2.0", [])}, {"x"})
        self.assertEqual(self.versions(), {"x": ["2.0"]})

    def test_a_security_fix_may_drag_a_package_onto_a_new_line_and_the_rest_still_updates(self):
        """s must reach its fix, which needs g on a new line (pydantic-ai-slim 2.53 needs genai-prices 0.3): s is
        never held as g's puller, g moves for it and is reported with the fix, and o still updates."""
        base = {"s": ("2.13", ["g"]), "g": ("0.1", []), "o": ("1.0", [])}

        def solve(held):
            s = "2.13" if "s" in held else "2.53"
            return {"s": (s, ["g"]), "g": ("0.3" if s == "2.53" else "0.1", []),
                    "o": ("1.0" if "o" in held else "1.1", [])}  # fmt: skip

        guard, _, uv = self.guard(base, solve, security={"s"})
        guard.minimums = {"s": "2.53"}
        guard.record_drags()

        self.assertTrue(all("s" not in held for held in uv.locks), uv.locks)
        self.assertEqual(guard.skipped, [])
        self.assertEqual(self.versions(), {"g": ["0.3"], "o": ["1.1"], "s": ["2.53"]})
        self.assertIn("g 0.1 -> 0.3", next(o for o in guard.lifts if o["package"] == "s")["moves"])

    def test_a_package_another_update_also_pulls_is_not_excused_by_a_security_fix(self):
        """g is pulled by the security fix s and by u, a normal update: u is held, so g keeps its line."""
        base = {"s": ("2.13", ["g"]), "u": ("1.0", ["g"]), "g": ("0.1", [])}

        def solve(held):
            s = "2.13" if "s" in held else "2.14"  # the fix allows the old g
            u = "1.0" if "u" in held else "1.1"
            return {"s": (s, ["g"]), "u": (u, ["g"]), "g": ("0.3" if u == "1.1" else "0.1", [])}

        guard, _, _ = self.guard(base, solve, security={"s"})
        self.assertEqual(self.versions(), {"g": ["0.1"], "s": ["2.14"], "u": ["1.0"]})
        self.assertEqual(guard.dragged, {})

    def test_a_lock_that_cannot_keep_the_rules_is_put_back_as_it_was(self):
        base = {"y": ("1.0", ["z"]), "z": ("4.3", [])}
        text = _graph_lock(base)
        guard, entries, uv = self.guard(base, lambda held: {"y": ("1.0", ["z"]), "z": ("3.0", [])})  # z always drops

        self.assertEqual((self.root / "app/uv.lock").read_text(), text)
        self.assertEqual(entries, [])
        self.assertTrue(any("z 4.3 -> 3.0 (down)" in line for line in guard.skipped), guard.skipped)
        self.assertLessEqual(len(uv.locks), LockGuard.MAX_ROUNDS + 1)
        self.assertIn("lock rules", self.log.read_text())

    def test_the_audit_names_a_new_vulnerability_or_one_that_cannot_be_checked(self):
        base = {"x": ("2.0", [])}
        text = _graph_lock(base)
        manifest = Manifest(self.root, "app/pyproject.toml")
        manifest.lock.write_text(_graph_lock({"x": ("2.1", [])}))
        guard = LockGuard(manifest, {"x": "2.0"}, text, set())

        self.assertEqual(guard.audit(), [])
        self.advisories.side_effect = lambda package, version: ["GHSA-1"] if version == "2.1" else []
        self.assertEqual(guard.audit(), ["x 2.1 (GHSA-1): a new known vulnerability"])
        self.advisories.side_effect = lambda package, version: ["GHSA-1"]  # 2.0 had it already
        self.assertEqual(guard.audit(), [])
        self.advisories.side_effect = None
        self.advisories.return_value = None
        self.assertEqual(guard.audit(), ["x 2.1: its vulnerabilities could not be checked"])


class NpmReportTest(unittest.TestCase):
    """Each npm alert is judged on its own, from the versions package-lock.json installs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lock = self.root / "docs/package-lock.json"
        self.lock.parent.mkdir()
        (self.root / "docs/package.json").write_text('{"name": "docs"}')
        self.write({"ws": "8.21.0", "websocket-driver": "0.7.5", "a/node_modules/ws": "8.21.0"})
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@e"]
        subprocess.run([*git, "init", "-q"], cwd=self.root, check=True)
        subprocess.run([*git, "add", "."], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "base"], cwd=self.root, check=True)
        self.state = State(self.root / "state")
        self.state.save("snapshot-meta.json", {"commit": "HEAD"})
        alerts = [
            {"package": "ws", "ecosystem": "npm", "manifest_path": "docs/package-lock.json", "patched": "8.22.0",
             "severity": "high"},
            {"package": "websocket-driver", "ecosystem": "npm", "manifest_path": "docs/package-lock.json",
             "patched": "0.8.0", "severity": "critical"},
        ]  # fmt: skip
        self.state.save("alerts.json", alerts)
        self.state.save("npm.json", [{"dir": "docs", "status": "fixed", "remaining": 8}])

    def write(self, versions: dict[str, str]) -> None:
        packages = {"": {"name": "docs"}}
        packages |= {f"node_modules/{name}": {"version": version} for name, version in versions.items()}
        self.lock.write_text(json.dumps({"lockfileVersion": 3, "packages": packages}))

    def test_a_fixed_alert_counts_while_another_in_the_folder_stays_open(self):
        self.write({"ws": "8.23.1", "websocket-driver": "0.7.5", "a/node_modules/ws": "8.23.1"})
        fixed, fixed_lines, still = Reporter(Repo(self.root), self.state, "1").alert_status()

        self.assertEqual(fixed, 1)
        self.assertIn("`ws` (high)", fixed_lines[0])
        self.assertEqual(len(still), 1)
        self.assertIn("`websocket-driver` (critical): npm: needs a breaking upgrade", still[0])

    def test_a_nested_copy_below_the_fix_keeps_the_alert_open(self):
        self.write({"ws": "8.23.1", "websocket-driver": "0.7.5", "a/node_modules/ws": "8.21.0"})
        fixed, _, _ = Reporter(Repo(self.root), self.state, "1").alert_status()
        self.assertEqual(fixed, 0)

    def test_the_table_lists_each_npm_change(self):
        self.write({"ws": "8.23.1", "websocket-driver": "0.7.5", "a/node_modules/ws": "8.23.1"})
        rows, _ = Reporter(Repo(self.root), self.state, "1").version_rows({"docs"})
        self.assertEqual(rows, ["| ws (npm) | docs/package-lock.json | 8.21.0 -> 8.23.1 |"])


class AdvisoriesTest(unittest.TestCase):
    def test_a_cut_off_reply_counts_as_not_checked(self):
        cut_off = mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"{"))
        with cut_off as urlopen, mock.patch("time.sleep"):
            self.assertIsNone(dependency_caps.Advisories.ask("litellm", "1.0.0"))
        self.assertEqual(urlopen.call_count, dependency_caps.Advisories.ATTEMPTS)


if __name__ == "__main__":
    unittest.main()
