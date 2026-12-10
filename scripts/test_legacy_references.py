#!/usr/bin/env python3
"""Tests for legacy_references.py, on files in a temporary directory."""

import contextlib
import io
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from legacy_references import LegacyReferenceCheck, main

# One sample line per pattern, in the order of LegacyReferenceCheck.PATTERNS.
OLD_LINES = [
    "See https://kernel.yaala.ai/docs/quick-start for details.",
    "git clone git@github.com:yaalalabs/agent-kernel.git",
    "Read more at https://yaalalabs.github.io/agent-kernel/docs",
    "helm install oak oci://ghcr.io/yaalalabs/charts/agent-kernel --version 0.10.2",
    "Module page: https://registry.terraform.io/modules/yaalalabs/ak-common/aws/latest",
    "Enable queue mode in the `yaalalabs/ak-containerized/aws` module:",
    "Email agentkernel@yaalalabs.com to report it.",
    "![CI](https://img.shields.io/github/actions/workflow/status/yaalalabs/agent-kernel/test.yaml)",
    "The board: https://github.com/orgs/yaalalabs/projects/3",
]

NEW_LINES = [
    "See https://openagentkernel.ai/docs/quick-start for details.",
    "git clone git@github.com:open-agent-kernel/agent-kernel.git",
    "helm install oak oci://ghcr.io/open-agent-kernel/charts/agent-kernel --version 0.10.2",
    'source  = "open-agent-kernel/ak-serverless/aws"',
    "Email security@openagentkernel.ai to report it.",
]

COMPANY_LINES = [
    "**Built with ❤️ by [Yaala Labs](https://www.yaalalabs.com/)**",
    "Copyright Yaala Labs (https://yaalalabs.com/).",
    "author: yaalalabs",
    "docker run -p 8000:8000 yaalalabs/ak-openai-demo:latest",
]


def _write(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return Path(rel)


def test_each_pattern_is_found():
    """Every pattern reports its sample line, with the file and line number."""
    assert len(OLD_LINES) == len(LegacyReferenceCheck.PATTERNS)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        rel = _write(root, "docs/page.md", "intro\n" + "\n".join(OLD_LINES) + "\n")
        found = LegacyReferenceCheck(root).find([rel])
        assert [r.line for r in found] == list(range(2, 2 + len(OLD_LINES))), found
        assert all(r.path == rel for r in found)
        for i, (pattern, line) in enumerate(zip(LegacyReferenceCheck.PATTERNS, OLD_LINES)):
            assert pattern.search(line), f"pattern {i} misses its sample: {line}"
        print("✅ test_each_pattern_is_found passed")


def test_new_locations_and_company_links_are_not_reported():
    """The new locations, company links, NOTICE text, skill authors and the Docker Hub image pass."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        rel = _write(root, "README.md", "\n".join(NEW_LINES + COMPANY_LINES) + "\n")
        assert LegacyReferenceCheck(root).find([rel]) == []
        print("✅ test_new_locations_and_company_links_are_not_reported passed")


def test_excluded_paths_are_skipped():
    """The spec set, the released changelog and the files that must name the old host are skipped."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        line = OLD_LINES[0] + "\n"
        excluded = [
            _write(root, "docs/specs/1031-oak-domain-migration/spec.md", line),
            _write(root, "CHANGELOG.md", line),
            _write(root, "docs/blog/.devto-sync-state.json", line),
            _write(root, "scripts/redirect_site.py", line),
        ]
        kept = _write(root, "docs/specs.md", line)
        found = LegacyReferenceCheck(root).find(excluded + [kept])
        assert [r.path for r in found] == [kept], found
        print("✅ test_excluded_paths_are_skipped passed")


def test_binary_and_missing_files_are_skipped():
    """A file that is not UTF-8, or that no longer exists, is skipped without an error."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        binary = _write(root, "img/logo.png", b"\x89PNG\xff\xfe kernel.yaala.ai")
        assert LegacyReferenceCheck(root).find([binary, Path("gone.md")]) == []
        print("✅ test_binary_and_missing_files_are_skipped passed")


def test_exit_code_and_output():
    """The CLI prints path:line: text for each hit and exits 1; without hits it prints nothing and exits 0."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old = _write(root, "a.md", "x\n" + OLD_LINES[1] + "\n")
        new = _write(root, "b.md", NEW_LINES[1] + "\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            assert main(["--root", str(root), str(old), str(new)]) == 1
        assert out.getvalue() == f"a.md:2: {OLD_LINES[1]}\n", out.getvalue()
        assert "1 reference(s)" in err.getvalue()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["--root", str(root), str(new)]) == 0
        assert out.getvalue() == ""
        print("✅ test_exit_code_and_output passed")


def test_tracked_files_come_from_git():
    """Without paths, the check reads the files git tracks."""
    check = LegacyReferenceCheck()
    files = check.tracked_files()
    assert Path("scripts/legacy_references.py") in files or Path("README.md") in files
    assert all(not p.is_absolute() for p in files)
    print("✅ test_tracked_files_come_from_git passed")


if __name__ == "__main__":
    print("Running legacy_references tests...\n")
    test_each_pattern_is_found()
    test_new_locations_and_company_links_are_not_reported()
    test_excluded_paths_are_skipped()
    test_binary_and_missing_files_are_skipped()
    test_exit_code_and_output()
    test_tracked_files_come_from_git()
    print("\n✅ All tests passed!")
