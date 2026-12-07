import json
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy
import pytest
from mocks.fetchers import MockQueueDepthFetcher, MockResourceFetcher, MockScalingFetcher, MockTraceFetcher, RaisingFetcher

from ak_bench.config import BenchConfig
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.hosts.host import Deployment, Host
from ak_bench.load.driver.ws_complete import WebSocketCompleteDriver
from ak_bench.load.generator import LoadResult
from ak_bench.load.records import RequestRecord, RequestStatus
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.layout import ResultsLayout
from ak_bench.results.common.percentiles import PERCENTILES, percentiles
from ak_bench.results.csv.per_request import ClientRequests, PerRequestWriter
from ak_bench.results.csv.per_window import PerWindowWriter, WindowGrid
from ak_bench.results.metadata import APP_PYPROJECT, RunMetadataWriter, StepMetadataWriter
from ak_bench.run.step_runner import StepRecord

FIXTURES = Path(__file__).parent.parent / "fixtures" / "step"
STEP_CSVS = Path(__file__).parent.parent / "fixtures" / "step-csvs"  # what `step` built from FIXTURES before `plot` built the CSVs
T = datetime(2026, 11, 24, 10, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T + timedelta(seconds=seconds)


@pytest.fixture
def step_dir(tmp_path) -> Path:
    shutil.copytree(FIXTURES, tmp_path / "step-1")
    return tmp_path / "step-1"


@pytest.fixture
def config() -> BenchConfig:
    return BenchConfig.model_validate(
        {
            "step_run": {"throughput_latency_window_s": 10},
            "fetchers": {"default": {"poll_interval_s": 5}},
            "host_settings": {"mock": {"max_cooldown_s": 600}},
        }
    )


@pytest.fixture
def host() -> Host:
    scaling, transport = MockScalingFetcher("scaling"), MockQueueDepthFetcher("transport")
    resource, broken = MockResourceFetcher("resource"), RaisingFetcher("resource2")
    resource.metrics = frozenset({("cpu_pct", "value"), ("mem_pct", "max")})
    broken.metrics = frozenset({("cpu_pct", "max")})
    return Host(
        "mock",
        FetcherSchedule(
            during_step=[scaling, transport], cooldown_checks=[transport, scaling], after_step=[MockTraceFetcher("trace"), resource, broken]
        ),
    )


@pytest.fixture
def deployment() -> Deployment:
    return Deployment("ws://127.0.0.1:1", {"runner": {}, "api": {}}, {"input": {}, "output": {}}, {}, {"region": "eu-west-1", "memory_mb": 512})


def request(request_id: str, status: RequestStatus, sent: float, done: float) -> RequestRecord:
    """A request sent at `sent` seconds that ended (complete, error or timeout) at `done`."""
    record = RequestRecord(
        request_id, "s-1", "bench-1", at(sent - 0.5), sent=at(sent), status=status, sent_mono=sent, settled_mono=done, settled=at(done)
    )
    if status == RequestStatus.OK:
        record.complete, record.complete_mono = at(done), done
    return record


@pytest.fixture
def record() -> StepRecord:
    records = [
        request("r1", RequestStatus.OK, 12, 15),
        request("r2", RequestStatus.OK, 13, 25),
        request("r3", RequestStatus.ERROR, 14, 14),
        request("r4", RequestStatus.TIMEOUT, 20, 50),
    ]
    load = LoadResult(records, at(10), at(40))
    return StepRecord("steady", 1, at(0), at(10), at(10), at(40), at(60), False, load, 1, 42)


def test_percentiles_match_numpy_linear_and_are_empty_for_no_data():
    values = [0.3, 1.0, 2.5, 7.0, 7.1, 40.0, 3.3]
    expected = numpy.percentile(values, PERCENTILES, method="linear")
    assert list(percentiles(values).values()) == pytest.approx(list(expected))
    assert percentiles([]) == {"p0": None, "p25": None, "p50": None, "p75": None, "p99": None, "p100": None}


def test_per_request_durations(step_dir):
    rows = {r["request_id"]: r for r in PerRequestWriter(WebSocketCompleteDriver).write(step_dir)}

    r1 = rows["r1"]
    assert r1["latency_s"] == 3
    assert r1["REQUEST_HANDLER_START_s"] == pytest.approx(0.5)  # client sent -> REQUEST_HANDLER_START
    assert r1["AGENT_DONE_s"] == pytest.approx(1.0)  # AGENT_START -> AGENT_DONE in complete
    assert r1["CLIENT_RECEIVED_s"] == pytest.approx(0.2)  # RESPONSE_DELIVERED -> complete
    assert r1["AGENT_FIRST_CHUNK_s"] is None  # not in the complete chain
    assert rows["r2"]["REQUEST_HANDLER_START_s"] is None and rows["r2"]["CLIENT_RECEIVED_s"] is None  # no trace points
    assert rows["r3"]["latency_s"] is None

    written = KeyedCsv(step_dir / "per-request.csv", []).read()
    assert written[0]["REQUEST_HANDLER_START_ts"] == "2026-11-24T10:00:12.500Z"
    assert written[0]["status"] == "ok" and written[0]["AGENT_FIRST_CHUNK_s"] == ""
    assert "RESPONSE_FOUND_ts" not in written[0] and "RESPONSE_POLL_START_s" not in written[0]


def window_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows that start a throughput-and-latency window."""
    return [r for r in rows if r["window_start"]]


def test_per_window_client_columns(step_dir, host, deployment):
    rows = window_rows(PerWindowWriter(host, deployment).write(step_dir))

    assert [r["step_part"] for r in rows] == ["before", "load", "load", "load", "cooldown", "cooldown"]
    assert [r["tx_per_s"] for r in rows] == pytest.approx([0, 0.3, 0.1, 0, 0, 0])
    assert [r["rx_per_s"] for r in rows] == pytest.approx([0, 0.1, 0.1, 0, 0, 0])
    assert [r["errors"] for r in rows] == [0, 1, 0, 0, 0, 0]
    assert [r["timeouts"] for r in rows] == [0, 0, 0, 0, 0, 1]
    assert [r["latency_p50"] for r in rows] == [None, 3, 12, None, None, None]
    assert (step_dir / "per-time-window.csv").exists()


@pytest.mark.parametrize(
    "before_end, t_load_down, ended, parts",
    [
        # steady: each boundary a few ms after the grid line (the real runner's timing)
        (2.001, 12.006, 13.009, ["before", "before", *["load"] * 10, "cooldown", "cooldown"]),
        # burst: the whole load is 0.45 s inside one window, the step ends with the last response
        (2.001, 2.455, 2.455, ["before", "before", "load"]),
        # burst starting late in its window: the window the load starts in is load, though `before` covers most of it
        (2.6, 2.7, 3.2, ["before", "before", "load", "cooldown"]),
        # load starting late in a window, then ending late in another: the load-end window keeps the majority rule
        (2.6, 5.3, 6.5, ["before", "before", "load", "load", "load", "cooldown", "cooldown"]),
    ],
)
def test_per_window_step_part(before_end, t_load_down, ended, parts):
    grid = WindowGrid(at(0), at(ended), 1)

    assert PerWindowWriter._parts(grid, at(0), at(before_end), at(t_load_down), at(ended)) == parts


def test_per_window_keeps_each_reading_at_its_own_time(step_dir, host, deployment):
    rows = PerWindowWriter(host, deployment).write(step_dir)

    # window rows every 10 s, reading rows at the 5 s polls between them; a reading on a window edge shares its row
    assert [r["ts"] for r in rows] == [at(5 * k) for k in range(12)]
    assert [r["window_start"] for r in rows] == [at(5 * k) if k % 2 == 0 else None for k in range(12)]
    assert [r["step_part"] for r in rows] == [*["before"] * 2, *["load"] * 6, *["cooldown"] * 4]
    assert all(r["tx_per_s"] is None and r["latency_p50"] is None for r in rows if r["window_start"] is None)
    # nothing carried: a column is filled only on the rows of its readings
    assert [r["input.waiting.transport"] for r in rows] == [0, None, 0, 5, 8, None, 4, 0, None, 0, None, 0]
    assert [r["api.running.scaling"] for r in rows] == [1, *[None] * 5, 1, *[None] * 4, 1]
    # workers combined per row: at 20 s w1 = 30 and w2 = 50, at 10 s only w1
    assert [r["runner.cpu_pct.p0.resource"] for r in window_rows(rows)] == [10, 20, 30, 60, 70, 80]
    assert [r["runner.cpu_pct.p100.resource"] for r in window_rows(rows)] == [10, 20, 50, 60, 70, 80]
    assert [r["runner.mem_pct.max.resource"] for r in window_rows(rows)] == [None, None, None, 40, None, None]


def write_queue(step_dir: Path, readings: list[tuple[float, int]]) -> None:
    """queue-depth.csv with only these (seconds, waiting) readings of the input queue."""
    KeyedCsv(step_dir / "queue-depth.csv", ["ts", "queue", "waiting", "in_flight", "fetcher"]).replace(
        [{"ts": at(t), "queue": "input", "waiting": w, "in_flight": 0, "fetcher": "transport"} for t, w in readings]
    )


def test_per_window_keeps_sub_second_readings_apart_at_poll_interval_0(step_dir, host, deployment):
    metadata = json.loads((step_dir / "step-metadata.json").read_text())
    metadata["poll_intervals_s"]["transport"] = 0
    (step_dir / "step-metadata.json").write_text(json.dumps(metadata))
    write_queue(step_dir, [(12.1, 1), (12.4, 2), (12.9, 3)])  # three readings inside the 10-20 s window

    rows = PerWindowWriter(host, deployment).write(step_dir)

    queue = {r["ts"]: r["input.waiting.transport"] for r in rows if r["input.waiting.transport"] is not None}
    assert queue == {at(12.1): 1, at(12.4): 2, at(12.9): 3}
    assert all(r["window_start"] is None and r["step_part"] == "load" for r in rows if r["ts"] in queue)


def test_window_grid_places_a_span_value_at_its_period_start_clipped_to_the_step():
    grid = WindowGrid(at(30), at(150), 10)
    # a 60 s value stamped at its period's end goes on its period start; the period the step starts in, on the step start
    assert grid.place([(at(60), 1), (at(120), 5), (at(180), 7)], 60) == {at(30): 1, at(60): 5, at(120): 7}
    # a period ending at the step start, or starting at its end, is outside the step
    assert grid.place([(at(30), 1), (at(210), 2)], 60) == {}
    # a point reading stays at its ts, inside [started, ended] only
    assert grid.place([(at(29.9), 1), (at(30), 2), (at(30.25), 3), (at(150), 4), (at(150.1), 5)], None) == {at(30): 2, at(30.25): 3, at(150): 4}


def test_per_window_declares_empty_columns_for_a_fetcher_that_stored_nothing(step_dir, host, deployment):
    rows = PerWindowWriter(host, deployment).write(step_dir)

    for column in ("runner.cpu_pct.max.resource2", "api.cpu_pct.max.resource2", "api.cpu_pct.p50.resource", "api.desired.scaling"):
        assert [r[column] for r in rows] == [None] * len(rows)
    header = KeyedCsv(step_dir / "per-time-window.csv", []).read()[0]
    assert {"runner.cpu_pct.max.resource2", "output.in_flight.transport"} <= set(header)


def numbers(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """CSV rows with number cells as floats, so 3 and 3.0 compare equal."""

    def value(cell: str) -> Any:
        try:
            return float(cell)
        except ValueError:
            return cell

    return [{c: value(v) for c, v in row.items()} for row in rows]


def build(step_dir: Path, host: Host, deployment: Deployment) -> None:
    """What `plot` builds before it draws: the step CSVs, from the files `step` and the fetchers wrote."""
    PerRequestWriter(WebSocketCompleteDriver).write(step_dir)
    PerWindowWriter(host, deployment).write(step_dir)


def test_client_requests_keep_the_step_clock_to_the_microsecond(tmp_path):
    # sent 0.2 ms before the window edge at 1.0005 s: read back to the millisecond, it would fall in the next window
    record = request("r1", RequestStatus.OK, 1.0003, 1.5)
    record.sent, record.complete = at(1.0003), at(1.0007)
    ClientRequests.write(tmp_path, [record])

    [row] = ClientRequests.read(tmp_path)

    assert (row["sent"], row["complete"], row["settled"]) == (at(1.0003), at(1.0007), at(1.5))
    assert row["latency_s"] == record.latency_s and row["status"] == "ok"
    grid = WindowGrid(at(0.0005), at(3), 1)
    assert grid.index(row["sent"]) == 0 and grid.index(row["complete"]) == 1


def test_built_per_request_csv_holds_what_the_step_built_before(step_dir, host, deployment):
    build(step_dir, host, deployment)

    for name in ("per-request.csv",):  # per-time-window.csv changed layout since (readings at their own time)
        built, before = (KeyedCsv(d / name, []).read() for d in (step_dir, STEP_CSVS))
        assert list(built[0]) == list(before[0]) and numbers(built) == numbers(before), name


def test_a_rebuild_gives_the_same_files_and_drops_stale_rows_and_columns(step_dir, host, deployment):
    build(step_dir, host, deployment)
    first = {name: (step_dir / name).read_text() for name in ("per-request.csv", "per-time-window.csv")}
    # an earlier build with a window and a column the data no longer gives, and a request no longer in client-requests.csv
    windows = KeyedCsv(step_dir / "per-time-window.csv", []).read()
    KeyedCsv(step_dir / "per-time-window.csv", [*windows[0], "gone.running.old"]).replace(
        [*windows, {"ts": "2026-11-24T09:00:00.000Z", "gone.running.old": "1"}]
    )
    KeyedCsv(step_dir / "per-request.csv", PerRequestWriter.COLUMNS).append([{"request_id": "r9"}])

    build(step_dir, host, deployment)

    assert {name: (step_dir / name).read_text() for name in first} == first


@pytest.mark.parametrize("key", ["throughput_latency_window_s", "time_window_s"])  # time_window_s: a step recorded before the rename
def test_per_window_uses_the_time_window_of_the_step_not_the_config(step_dir, host, deployment, key):
    metadata = json.loads((step_dir / "step-metadata.json").read_text())
    del metadata["throughput_latency_window_s"]
    (step_dir / "step-metadata.json").write_text(json.dumps(metadata | {key: 20}))

    rows = window_rows(PerWindowWriter(host, deployment).write(step_dir))

    assert [r["window_start"] for r in rows] == [at(0), at(20), at(40)]
    assert [r["tx_per_s"] for r in rows] == pytest.approx([0.15, 0.05, 0])


def test_window_grid_last_window_covers_the_end():
    assert len(WindowGrid(at(0), at(60), 10).windows) == 6
    assert len(WindowGrid(at(0), at(61), 10).windows) == 7
    assert len(WindowGrid(at(0), at(0), 10).windows) == 1


def test_window_grid_boundary_sample_falls_in_the_window_it_starts():
    grid = WindowGrid(at(0), at(0.6), 0.1)  # 0.3 / 0.1 is 2.999... in float seconds
    assert [grid.index(at(k / 10)) for k in range(6)] == [0, 1, 2, 3, 4, 5]
    assert len(grid.windows) == 6


def test_run_metadata(tmp_path, run_info, deployment):
    deployment.settings["host"] = "not-the-host"
    git = {"git_commit": "abc123", "git_dirty": True}
    RunMetadataWriter().write(tmp_path, run_info, at(0), deployment, (0.5, 2.0), git, True, 600)

    data = json.loads((tmp_path / "run-metadata.json").read_text())
    assert data["run_id"] == run_info.run_id and data["started"] == "2026-11-24T10:00:00.000Z"
    assert data["agent"] == "mock" and (data["mock_agent_min_delay_s"], data["mock_agent_max_delay_s"]) == (0.5, 2.0)
    assert data["region"] == "eu-west-1" and data["tiers"] is None and data["memory_mb"] == 512
    assert data["ak_version"] and data["ak_source"] == "local"
    assert (data["git_commit"], data["git_dirty"]) == ("abc123", True)
    assert data["host"] == run_info.host  # a host setting can't replace a harness field
    assert data["after_all_steps_wait_s"] == 600

    RunMetadataWriter().write(tmp_path, run_info, at(0), deployment, None, git, False, 0)
    data = json.loads((tmp_path / "run-metadata.json").read_text())
    assert data["agent"] == "real" and data["mock_agent_min_delay_s"] is None and data["ak_source"] == "pypi"
    assert data["ak_version"] == RunMetadataWriter.pinned_ak_version()  # the deployed release, not the harness's ak-py


def test_pinned_ak_version_reads_the_app_pin():
    assert f'"agentkernel=={RunMetadataWriter.pinned_ak_version()}"' in APP_PYPROJECT.read_text()


def test_git_state_reads_this_checkout():
    git = RunMetadataWriter.git_state()
    assert len(git["git_commit"]) == 40 and isinstance(git["git_dirty"], bool)


def test_step_metadata(tmp_path, config, host, run_info, record):
    host.fetchers.during_step[0].poll_interval_s = 2
    StepMetadataWriter().write(tmp_path, config, host, run_info, record)

    data = json.loads((tmp_path / "step-metadata.json").read_text())
    assert (data["test_type"], data["step"], data["seed"]) == ("steady", 1, 42)
    assert data["max_cooldown_s"] == 600  # host override
    assert data["poll_intervals_s"] == {"scaling": 2, "transport": 5, "trace": 5, "resource": 5, "resource2": 5}
    assert data["percentile_method"] == "linear" and data["throughput_latency_window_s"] == 10
    assert data["t_load_down"] == "2026-11-24T10:00:40.000000Z"  # step times to the microsecond, as client-requests.csv
    assert data["min_send_interval_s"] == config.steady_traffic.min_send_interval_s and data["load_time_s"] == config.steady_traffic.load_time_s

    StepMetadataWriter().write(tmp_path, config, host, run_info, replace(record, test_type="burst", seed=None))
    data = json.loads((tmp_path / "step-metadata.json").read_text())
    assert [data[k] for k in ("min_send_interval_s", "max_send_interval_s", "load_time_s", "seed")] == [None] * 4  # steady only


def test_step_metadata_after_step_wait_is_0_without_after_step_fetchers(tmp_path, config, host, run_info, record):
    config.step_run.after_step_wait_s = 60
    host.fetchers.after_step[:] = []
    StepMetadataWriter().write(tmp_path, config, host, run_info, record)
    assert json.loads((tmp_path / "step-metadata.json").read_text())["after_step_wait_s"] == 0
    host.fetchers.after_step.append(MockTraceFetcher("late-trace"))
    StepMetadataWriter().write(tmp_path, config, host, run_info, record)
    assert json.loads((tmp_path / "step-metadata.json").read_text())["after_step_wait_s"] == 60


def test_step_folder_padding(tmp_path):
    layout = ResultsLayout(tmp_path, "run")
    assert layout.step_dir("aws", "h", "async", "complete", "steady", 1, [1, 10, 100, 1000]).name == "step-0001"
    assert layout.step_dir("aws", "h", "async", "complete", "steady", 7, [1, 7]).name == "step-7"


def test_per_window_load_part_starts_at_the_first_send():
    # starting values read from 2 s to 4 s: no load sent there, so it stays `before`
    grid = WindowGrid(at(0), at(10.001), 1)

    assert PerWindowWriter._parts(grid, at(0), at(4.001), at(8.001), at(10.001)) == [*["before"] * 4, *["load"] * 4, *["cooldown"] * 3]
