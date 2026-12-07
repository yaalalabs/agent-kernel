import asyncio
import json
import os
import shutil
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mocks.fetchers import MockCostFetcher, MockResourceFetcher, MockTraceFetcher
from mocks.ws_server import MockWsServer

from ak_bench.config import FetchersConfig, HostSettings, MockAgentConfig
from ak_bench.errors import BenchConfigError, DeploymentLocked, StepRefused
from ak_bench.fetchers.core.cost import CostInfo, CostItem
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.hosts.host import Host
from ak_bench.hosts.registry import HostRegistry
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.csv.per_request import ClientRequests
from ak_bench.results.csv.per_window import PerWindowWriter
from ak_bench.results.graphs.step_graphs import StepPlots
from ak_bench.run.commands import AfterAllSteps, Command, Deploy, Finish, Plot, PostRun, Run, Step
from ak_bench.run.state import DeploymentState

RUN_ID = "20261124T100000Z"
DEPLOYMENT_ID = f"{RUN_ID}-mock-async-complete"
SECRET = "ab" * 32
FIXTURES = Path(__file__).parent.parent / "fixtures"
STEP_FILES = ["client-requests.csv", "step-metadata.json"]  # written by `step`
PLOT_FILES = ["per-request.csv", "per-time-window.csv"]  # built by `plot`
T0 = datetime(2026, 11, 24, 10, tzinfo=UTC)
STEADY_GRAPHS = ["01-stage-times.png", "02-stage-breakdown.png", "03-timeline.png", "04-every-request.png", "05-resource-usage.png"]


def env_of(deployment_dir) -> dict[str, str]:
    return dict(line.split("=", 1) for line in (deployment_dir / "deploy-env.txt").read_text().splitlines())


def deploy(bench) -> str:
    return bench(Deploy).execute("mock", "async", "complete", RUN_ID)


@pytest.mark.asyncio
async def test_deploy_step_after_all_steps_plot_finish_post_run(bench, monkeypatch, capsys):
    async with MockWsServer(SECRET, delay_s=0.02) as server:
        monkeypatch.setenv("MOCK_WS_URL", server.url)
        assert deploy(bench) == DEPLOYMENT_ID
        await asyncio.to_thread(bench(Step).execute, DEPLOYMENT_ID, "steady", 1, False)
        await asyncio.to_thread(bench(Step).execute, DEPLOYMENT_ID, "burst", 2, False)
    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    bench(Plot).execute(DEPLOYMENT_ID, None)
    assert bench(Finish).execute(DEPLOYMENT_ID) is True
    bench(PostRun).execute(None, RUN_ID)

    out, printed = bench.deployment_dir(), capsys.readouterr().out
    assert DEPLOYMENT_ID in printed and "post-run needed: cost" in printed
    for test_type, step, graphs in (
        ("steady", "step-1", STEADY_GRAPHS),
        ("burst", "step-2", [g for g in STEADY_GRAPHS if g != "04-every-request.png"]),
    ):
        step_dir = out / test_type / step
        assert all((step_dir / f).exists() for f in STEP_FILES + PLOT_FILES)
        assert sorted(p.name for p in (step_dir / "graphs").iterdir()) == graphs
    assert (out / "run-metadata.json").exists() and (out / "cost.cost.csv").exists()
    assert (out / "graphs" / "cost-by-service.png").exists()
    assert " ERROR " not in bench.run_log()

    # Script env: the contract variables, no mock delays without mock_agent
    env = env_of(out)
    assert env["AK_BENCH_DEPLOYMENT_ID"] == DEPLOYMENT_ID and env["AK_BENCH_AUTH_SECRET"] == SECRET
    assert env["AK_BENCH_OUTPUT"] == str(out.resolve()) and json.loads(env["AK_BENCH_HOST_SETTINGS"]) == {}
    assert not any(k.startswith("AK_BENCH_MOCK_AGENT") for k in env)
    assert env["AK_BENCH_BUILD_AK_LOCAL"] == "false"
    metadata = json.loads((out / "run-metadata.json").read_text())
    assert metadata["ak_source"] == "pypi" and isinstance(metadata["git_dirty"], bool)

    # state.json: the deployment round-trips unchanged, the steps are recorded, the secret is gone after finish
    state = bench.state()
    assert state["deployment"] == json.loads((out / "deployment.json").read_text())
    assert set(state["steps"]) == {"steady/1", "burst/2"} and state["lock"] is None
    assert state["teardown_at"] and "auth_secret" not in state
    assert (out / "destroy-ran.txt").read_text() == f"destroyed secret={SECRET}\n"


def test_mock_delays_and_host_settings_go_to_the_scripts(bench):
    bench.config.mock_agent = MockAgentConfig(min_delay=0.1, max_delay=0.2)
    bench.config.host_settings["mock"] = HostSettings(max_cooldown_s=60, lambda_insights=True)
    deploy(bench)
    env = env_of(bench.deployment_dir())
    assert env["AK_BENCH_MOCK_AGENT_MIN_DELAY_S"] == "0.1" and env["AK_BENCH_MOCK_AGENT_MAX_DELAY_S"] == "0.2"
    assert json.loads(env["AK_BENCH_HOST_SETTINGS"]) == {"lambda_insights": True}  # max_cooldown_s stays with the harness
    assert json.loads((bench.deployment_dir() / "run-metadata.json").read_text())["agent"] == "mock"


def test_build_ak_local_goes_to_the_scripts_and_metadata(bench, monkeypatch):
    monkeypatch.setattr(Step, "execute", lambda *args: None)
    bench(Run).execute(None, None, None, None, build_ak_local=True)
    (out,) = bench.deployment_dirs()
    assert env_of(out)["AK_BENCH_BUILD_AK_LOCAL"] == "true"
    assert json.loads((out / "state.json").read_text())["build_ak_local"] is True
    assert json.loads((out / "run-metadata.json").read_text())["ak_source"] == "local"


def test_finish_says_when_post_run_is_not_needed(bench, capsys):
    bench.host.fetchers.after_teardown.clear()
    deploy(bench)
    assert bench(Finish).execute(DEPLOYMENT_ID) is False
    assert "post-run not needed" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_existing_step_folder_needs_replace(bench, monkeypatch):
    async with MockWsServer(SECRET) as server:
        monkeypatch.setenv("MOCK_WS_URL", server.url)
        deploy(bench)
        await asyncio.to_thread(bench(Step).execute, DEPLOYMENT_ID, "burst", 1, False)
        first = bench.state()["steps"]["burst/1"]
        marker = bench.deployment_dir() / "burst" / "step-1" / "marker"
        marker.touch()

        with pytest.raises(StepRefused, match="--replace"):
            bench(Step).execute(DEPLOYMENT_ID, "burst", 1, False)
        assert marker.exists()

        await asyncio.to_thread(bench(Step).execute, DEPLOYMENT_ID, "burst", 1, True)
    assert not marker.exists() and (marker.parent / ClientRequests.FILE).exists()
    assert bench.state()["steps"]["burst/1"]["started"] > first["started"]
    assert bench.state()["lock"] is None


@pytest.mark.asyncio
async def test_step_writes_client_requests_and_metadata_but_not_the_step_csvs(bench, monkeypatch):
    async with MockWsServer(SECRET, delay_s=0.02) as server:
        monkeypatch.setenv("MOCK_WS_URL", server.url)
        deploy(bench)
        await asyncio.to_thread(bench(Step).execute, DEPLOYMENT_ID, "burst", 2, False)

    step_dir = bench.deployment_dir() / "burst" / "step-2"
    rows = KeyedCsv(step_dir / ClientRequests.FILE, []).read()
    assert list(rows[0]) == ClientRequests.COLUMNS
    assert len(rows) == len(server.received) == len({r["request_id"] for r in rows}) > 0
    assert all(r["status"] == "ok" and r["latency_s"] and r["sent"] and r["complete"] and r["settled"] and not r["error"] for r in rows)
    assert (step_dir / "step-metadata.json").exists()
    assert not any((step_dir / f).exists() for f in PLOT_FILES)


def step_folder(bench, step: int, *files: str) -> Path:
    """A steady step folder holding the recorded fixtures: its raw files, plus the named files of tests/fixtures/step-csvs."""
    step_dir = bench.deployment_dir() / "steady" / f"step-{step}"
    shutil.copytree(FIXTURES / "step", step_dir)
    for name in files:
        shutil.copy(FIXTURES / "step-csvs" / name, step_dir)
    return step_dir


def test_plot_builds_the_step_csvs_then_draws(bench):
    deploy(bench)
    step_dir = step_folder(bench, 1)
    bench.config.step_run.throughput_latency_window_s = 1  # the step's own time window (10 s) is used

    bench(Plot).execute(DEPLOYMENT_ID, None)

    assert len([r for r in KeyedCsv(step_dir / "per-time-window.csv", []).read() if r["window_start"]]) == 6
    assert len(KeyedCsv(step_dir / "per-request.csv", []).read()) == 4
    assert sorted(p.name for p in (step_dir / "graphs").iterdir()) == STEADY_GRAPHS
    assert " ERROR " not in bench.run_log()


def test_plot_draws_an_old_folder_and_skips_one_without_files(bench):
    deploy(bench)
    old = step_folder(bench, 1, *PLOT_FILES)
    (old / ClientRequests.FILE).unlink()  # made before `plot` built the step CSVs
    before = (old / "per-time-window.csv").read_text()
    stopped = bench.deployment_dir() / "steady" / "step-2"
    stopped.mkdir()

    bench(Plot).execute(DEPLOYMENT_ID, None)

    assert (old / "per-time-window.csv").read_text() == before and (old / "graphs").exists()
    assert not (stopped / "graphs").exists()
    assert f"skipped {stopped}: the step stopped before writing its files" in bench.run_log()


def test_plot_logs_a_step_whose_csvs_fail_and_builds_the_others(bench, monkeypatch):
    deploy(bench)
    broken, good = step_folder(bench, 1), step_folder(bench, 2)
    original = PerWindowWriter.write

    def write(self, step_dir):
        """Fails on the broken step only."""
        if step_dir == broken:
            raise ValueError("bad data")
        return original(self, step_dir)

    monkeypatch.setattr(PerWindowWriter, "write", write)

    bench(Plot).execute(DEPLOYMENT_ID, None)

    assert f"ERROR plot building the CSVs of {broken} failed: ValueError: bad data" in bench.run_log()
    assert not (broken / "graphs").exists()
    assert (good / "per-time-window.csv").exists() and (good / "graphs").exists()


def test_step_refusals(bench):
    deploy(bench)
    with pytest.raises(StepRefused, match=r"step 7 is not a load step .* \[1, 2\]"):
        bench(Step).execute(DEPLOYMENT_ID, "steady", 7, False)

    state = bench.deployment_dir() / "state.json"
    data = json.loads(state.read_text())
    data["lock"] = {"pid": os.getppid(), "host": socket.gethostname(), "command": "step steady 1", "since": "2026-11-24T10:00:00.000Z"}
    state.write_text(json.dumps(data))
    with pytest.raises(DeploymentLocked, match=f"deployment lock held by pid {os.getppid()}"):
        bench(Step).execute(DEPLOYMENT_ID, "steady", 1, False)
    assert not (bench.deployment_dir() / "steady").exists()

    data["lock"] = None
    state.write_text(json.dumps(data))
    bench(Finish).execute(DEPLOYMENT_ID)
    with pytest.raises(StepRefused, match="was torn down"):
        bench(Step).execute(DEPLOYMENT_ID, "steady", 1, False)


@pytest.mark.parametrize(
    "command",
    [
        lambda bench: bench(Step).execute(DEPLOYMENT_ID, "steady", 1, False),
        lambda bench: bench(AfterAllSteps).execute(DEPLOYMENT_ID),
        lambda bench: bench(Plot).execute(DEPLOYMENT_ID, None),
        lambda bench: bench(Plot).execute(None, RUN_ID),
        lambda bench: bench(Finish).execute(DEPLOYMENT_ID),
        lambda bench: bench(PostRun).execute(DEPLOYMENT_ID, None),
    ],
    ids=["step", "after-all-steps", "plot", "plot-run", "finish", "post-run"],
)
def test_every_command_is_refused_while_another_holds_the_deployment(bench, command):
    deploy(bench)
    state = bench.deployment_dir() / "state.json"
    data = json.loads(state.read_text())
    data["teardown_at"] = "2026-11-24T11:00:00.000Z"  # so post-run gets as far as the lock
    data["lock"] = {"pid": os.getppid(), "host": socket.gethostname(), "command": "step steady 1", "since": "2026-11-24T10:00:00.000Z"}
    state.write_text(json.dumps(data))
    with pytest.raises(DeploymentLocked, match=r"deployment lock held by .* \(step steady 1\)"):
        command(bench)
    assert not (bench.deployment_dir() / "destroy-ran.txt").exists() and json.loads(state.read_text())["lock"] == data["lock"]


def test_lock_is_held_while_a_command_runs_and_released_after(bench, monkeypatch):
    seen = []
    monkeypatch.setattr(Finish, "_finish", lambda self, state, run_log: seen.append(state.read()["lock"]["command"]))
    deploy(bench)
    assert bench.state()["lock"] is None  # deploy released it
    bench(Finish).execute(DEPLOYMENT_ID)
    assert seen == ["finish"] and bench.state()["lock"] is None


def test_post_run_before_finish_is_refused(bench):
    deploy(bench)
    with pytest.raises(StepRefused, match="run finish first"):
        bench(PostRun).execute(DEPLOYMENT_ID, None)


def test_run_with_nothing_selected_is_refused(bench, monkeypatch):
    monkeypatch.setattr(bench.config, "hosts", None)
    monkeypatch.setattr("ak_bench.hosts.registry.HostRegistry._BUILTINS", {})
    with pytest.raises(BenchConfigError, match="nothing to run"):
        bench(Run).execute(None, None, None, None)


def test_run_refuses_unknown_steps_before_any_deploy(bench):
    with pytest.raises(BenchConfigError, match=r"--steps 7 not in load_steps \[1, 2\]"):
        bench(Run).execute(None, None, None, [7])
    assert not bench.results.exists()


def test_unknown_fetcher_name_and_missing_folder_refused_before_any_script(bench, tmp_path):
    bench.config.fetchers = FetchersConfig.model_validate({"default": {"poll_interval_s": 1}, "aws-ecs": {"poll_interval_s": 1}})
    with pytest.raises(BenchConfigError, match="fetchers.aws-ecs"):
        deploy(bench)
    with pytest.raises(BenchConfigError, match="fetchers.aws-ecs"):
        bench(Run).execute(None, None, None, None)

    bench.config.fetchers = FetchersConfig.model_validate({"default": {"poll_interval_s": 1}})
    with pytest.raises(BenchConfigError, match="mock/mock/async-complete"):
        bench(Deploy, deploy_root=tmp_path / "empty").execute("mock", "async", "complete", None)
    assert not bench.results.exists()


def test_fetcher_names_of_other_hosts_are_accepted(bench, monkeypatch):
    # one ak-bench.yaml holds the keys of every host
    monkeypatch.setitem(HostRegistry._BUILTINS, "other", Host("mock", FetcherSchedule(during_step=[MockResourceFetcher("other-only")])))
    bench.config.fetchers = FetchersConfig.model_validate({"default": {"poll_interval_s": 1}, "other-only": {"poll_interval_s": 1}})
    assert deploy(bench) == DEPLOYMENT_ID


def test_same_combination_twice_in_a_run_is_refused(bench):
    deploy(bench)
    with pytest.raises(BenchConfigError, match="already exists"):
        deploy(bench)
    with pytest.raises(BenchConfigError, match="must match"):
        bench(Deploy).execute("mock", "async", "complete", "2026-11-24")


def test_run_order_and_teardown(bench, monkeypatch):
    calls = []
    monkeypatch.setattr(Step, "execute", lambda self, deployment_id, test_type, n, replace: calls.append((test_type, n)))
    for command in (AfterAllSteps, Plot, Finish):
        original = command.execute
        monkeypatch.setattr(command, "execute", lambda self, *args, c=command, f=original: (calls.append(c.__name__), f(self, *args))[1])
    bench(Run).execute(None, None, None, None)
    assert calls == [("steady", 1), ("burst", 1), ("steady", 2), ("burst", 2), "AfterAllSteps", "Plot", "Finish"]
    (out,) = bench.deployment_dirs()
    assert json.loads((out / "state.json").read_text())["teardown_at"]


def usage(value: float) -> ResourceUsage:
    return ResourceUsage([ResourceSample(datetime(2026, 11, 24, 10, tzinfo=UTC), "agent", None, "cpu_pct", "max", value)])


def add_step(bench, key: str, ended: datetime, files: bool = True) -> Path:
    """Records a finished step in state.json; with files, its folder holds client-requests.csv."""
    test_type, step = key.split("/")
    step_dir = bench.deployment_dir() / test_type / f"step-{step}"
    step_dir.mkdir(parents=True)
    if files:
        (step_dir / ClientRequests.FILE).write_text(",".join(ClientRequests.COLUMNS) + "\n")
    times = {"started": KeyedCsv.cell(ended - timedelta(minutes=5)), "ended": KeyedCsv.cell(ended)}
    data = json.loads((bench.deployment_dir() / "state.json").read_text())
    data["steps"][key] = times
    (bench.deployment_dir() / "state.json").write_text(json.dumps(data))
    return step_dir


def test_after_all_steps_reads_each_step_over_its_range_and_whole_run_fetchers_once(bench):
    whole_run = MockCostFetcher("run-cost", [CostInfo([CostItem(T0, T0, "ecs", 1.0, "unblended")])])
    bench.host.fetchers.after_teardown[:] = []  # one cost fetcher per host
    bench.host.fetchers.after_all_steps.append(whole_run)
    resource = bench.host.fetchers.after_all_steps[1]
    resource.script.append(usage(10))
    deploy(bench)
    steady = add_step(bench, "steady/1", T0)
    burst = add_step(bench, "burst/1", T0 + timedelta(minutes=10))
    stopped = add_step(bench, "steady/2", T0 + timedelta(minutes=20), files=False)

    bench(AfterAllSteps).execute(DEPLOYMENT_ID)

    state = bench.state()
    assert resource.calls == [
        (Command._time(state["steps"][k]["started"]), Command._time(state["steps"][k]["ended"])) for k in ("steady/1", "burst/1")
    ]
    assert (steady / "resource-usage.resource.csv").exists() and not (burst / "resource-usage.resource.csv").exists()  # empty results store no rows
    assert not any(stopped.iterdir()) and "skipped step steady/2: the step stopped before writing its files" in bench.run_log()
    assert [start for start, _ in whole_run.calls] == [Command._time(state["deploy_started"])]
    assert (bench.deployment_dir() / "cost.run-cost.csv").exists() and not (bench.deployment_dir() / "resource-usage.resource.csv").exists()
    assert state["after_all_steps_at"] == KeyedCsv.cell(whole_run.calls[0][1])


def test_after_all_steps_rerun_replaces(bench):
    bench.host.fetchers.after_all_steps[1].script.extend([usage(10), usage(20)])
    deploy(bench)
    step_dir = add_step(bench, "steady/1", T0)
    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    rows = (step_dir / "resource-usage.resource.csv").read_text().splitlines()
    assert len(rows) == 2 and rows[1].split(",")[5] == "20"  # header and the re-read row


def test_plot_after_after_all_steps_has_the_per_step_fetchers_data(bench, monkeypatch):
    deploy(bench)
    step_dir = step_folder(bench, 1)
    raw = {name: (step_dir / name).read_text() for name in ("resource-usage.csv", "stage-timestamps.csv")}  # the fixtures' shared files
    for name in raw:
        (step_dir / name).unlink()
    metadata = json.loads((step_dir / "step-metadata.json").read_text())
    with DeploymentState(bench.deployment_dir() / "state.json").update() as d:
        d["steps"]["steady/1"] = {k: metadata[k] for k in ("started", "ended")}
    # The mock fetchers store the recorded files, as a real fetcher reading the step's range would
    monkeypatch.setattr(
        MockResourceFetcher, "store", lambda self, result, results: (results / "resource-usage.resource.csv").write_text(raw["resource-usage.csv"])
    )
    monkeypatch.setattr(
        MockTraceFetcher, "store", lambda self, result, results: (results / "stage-timestamps.trace.csv").write_text(raw["stage-timestamps.csv"])
    )

    bench(Plot).execute(DEPLOYMENT_ID, None)
    assert not any(r.get("runner.mem_pct.max.resource") for r in KeyedCsv(step_dir / "per-time-window.csv", []).read())
    assert not any(r.get("AGENT_START_ts") for r in KeyedCsv(step_dir / "per-request.csv", []).read())

    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    bench(Plot).execute(DEPLOYMENT_ID, None)
    assert any(r.get("runner.mem_pct.max.resource") for r in KeyedCsv(step_dir / "per-time-window.csv", []).read())
    assert any(r.get("AGENT_START_ts") for r in KeyedCsv(step_dir / "per-request.csv", []).read())


def test_plot_and_finish_warn_about_steps_after_all_steps_has_not_read(bench):
    deploy(bench)
    add_step(bench, "steady/1", T0)
    bench(Plot).execute(DEPLOYMENT_ID, None)
    assert "WARNING plot steps steady/1 have no after-all-steps data yet" in bench.run_log()
    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    add_step(bench, "burst/1", datetime.now(UTC) + timedelta(minutes=1))  # ended after after-all-steps read
    bench(Finish).execute(DEPLOYMENT_ID)
    assert "WARNING finish steps burst/1 have no after-all-steps data yet: teardown can delete" in bench.run_log()
    assert bench.state()["teardown_at"]


def test_plot_does_not_warn_without_per_step_after_all_steps_fetchers(bench):
    bench.host.fetchers.after_all_steps.clear()
    deploy(bench)
    add_step(bench, "steady/1", T0)
    bench(Plot).execute(DEPLOYMENT_ID, None)
    assert "no after-all-steps data yet" not in bench.run_log()


def test_after_all_steps_is_refused_after_teardown(bench):
    deploy(bench)
    bench(Finish).execute(DEPLOYMENT_ID)
    with pytest.raises(StepRefused, match=f"{DEPLOYMENT_ID} was torn down at"):
        bench(AfterAllSteps).execute(DEPLOYMENT_ID)


def test_finish_only_tears_down(bench, monkeypatch):
    fetcher = bench.host.fetchers.after_all_steps[1]
    monkeypatch.setattr(Plot, "draw", lambda *args: pytest.fail("finish must not plot"))
    deploy(bench)
    bench(Finish).execute(DEPLOYMENT_ID)
    assert fetcher.calls == [] and bench.state()["teardown_at"]


def test_post_run_draws_only_its_fetchers_graphs(bench, monkeypatch):
    bench.host.fetchers.after_teardown.append(bench.host.fetchers.after_all_steps.pop(1))  # moved: one resource fetcher per host
    monkeypatch.setattr(StepPlots, "draw", lambda *args: pytest.fail("post-run must not draw the step graphs"))
    deploy(bench)
    bench(Finish).execute(DEPLOYMENT_ID)
    bench(PostRun).execute(DEPLOYMENT_ID, None)
    assert [p.name for p in (bench.deployment_dir() / "graphs").iterdir()] == ["cost-by-service.png"]
    assert "fetcher resource has no graph; nothing drawn for it" in bench.run_log()


@pytest.mark.parametrize("after_all_steps, slept", [(True, True), (False, False)])
def test_run_waits_before_after_all_steps_only_when_the_host_has_its_fetchers(bench, monkeypatch, after_all_steps, slept):
    sleeps = []
    monkeypatch.setattr("ak_bench.run.commands.time.sleep", sleeps.append)
    monkeypatch.setattr(Step, "execute", lambda *args: None)
    if not after_all_steps:
        bench.host.fetchers.after_all_steps.clear()
    bench.config.step_run.after_all_steps_wait_s = 5
    bench(Run).execute(None, None, None, None)
    assert bool(sleeps) == slept and all(0 < s < 5 for s in sleeps)  # no step ran: counted from the deploy start, so less than 5
    assert ("(after_all_steps_wait_s 5 s since the last step ended)" in bench.run_log(bench.deployment_dirs()[0].parents[3].name)) == slept


@pytest.mark.parametrize("ended_s_ago, slept", [(2, [3.0]), (10, [])])
def test_after_all_steps_by_hand_waits_what_is_left_since_the_last_step_ended(bench, monkeypatch, ended_s_ago, slept):
    bench.config.step_run.after_all_steps_wait_s = 5
    deploy(bench)
    sleeps = []
    monkeypatch.setattr("ak_bench.run.commands.time.sleep", sleeps.append)  # after the deploy, whose script wait sleeps too
    now = datetime.now(UTC)
    add_step(bench, "steady/1", now - timedelta(seconds=60))
    add_step(bench, "burst/1", now - timedelta(seconds=ended_s_ago))
    monkeypatch.setattr(Command, "_now", staticmethod(lambda: now))
    bench(AfterAllSteps).execute(DEPLOYMENT_ID)
    assert sleeps == pytest.approx(slept, abs=0.01)  # step times are stored to the millisecond


def test_repeated_run_flags_deploy_once(bench, monkeypatch):
    monkeypatch.setattr(Step, "execute", lambda *args: None)
    bench(Run).execute(["mock", "mock"], None, None, None)
    assert len(bench.deployment_dirs()) == 1


def test_force_unlock_prompt_closed_keeps_the_lock(bench, monkeypatch):
    deploy(bench)
    state = bench.deployment_dir() / "state.json"
    data = json.loads(state.read_text())
    data["lock"] = {"pid": 1, "host": "other-machine", "command": "step steady 1", "since": "2026-11-24T10:00:00.000Z"}
    state.write_text(json.dumps(data))

    def closed(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", closed)
    bench(Step).force_unlock(DEPLOYMENT_ID, yes=False)
    assert bench.state()["lock"]["host"] == "other-machine"


def test_run_steps_subset(bench, monkeypatch):
    calls = []
    monkeypatch.setattr(Step, "execute", lambda self, deployment_id, test_type, n, replace: calls.append((test_type, n)))
    bench.config.test_types = ["burst"]
    bench(Run).execute(["mock"], ["async"], ["complete"], [2])
    assert calls == [("burst", 2)]


def test_failed_step_is_written_to_the_run_log(bench, monkeypatch):
    deploy(bench)

    async def broken(*args):
        raise RuntimeError("socket gone")

    monkeypatch.setattr("ak_bench.run.commands.StepRunner.run", broken)
    with pytest.raises(RuntimeError):
        bench(Step).execute(DEPLOYMENT_ID, "burst", 1, False)
    assert f"ERROR step step burst 1 of {DEPLOYMENT_ID} failed: RuntimeError: socket gone" in bench.run_log()
