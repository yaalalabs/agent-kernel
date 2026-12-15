from datetime import UTC, datetime

import numpy
import pytest
from mocks.fetchers import MockCostFetcher
from test_results import at, build, deployment, host, step_dir  # noqa: F401  (fixtures shared with the CSV tests)

from ak_bench.fetchers.core.cost import CostInfo, CostItem
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.hosts.host import Deployment, Host
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.graphs.cost_graph import CostReport
from ak_bench.results.graphs.plots import Plots
from ak_bench.results.graphs.step_graphs import StepPlots, Timeline
from ak_bench.run.run_log import RunLog

STEP_GRAPHS = ["01-stage-times.png", "02-stage-breakdown.png", "03-timeline.png", "04-every-request.png", "05-resource-usage.png"]


@pytest.fixture
def run_log(tmp_path) -> RunLog:
    return RunLog(tmp_path / "run.log", "plot")


def errors(run_log: RunLog) -> list[str]:
    return [line for line in run_log.path.read_text().splitlines() if " ERROR " in line] if run_log.path.exists() else []


def test_every_steady_graph_from_recorded_data(step_dir, host, deployment, run_log):  # noqa: F811
    build(step_dir, host, deployment)

    StepPlots(run_log).draw(step_dir, "steady", host, deployment)

    assert sorted(p.name for p in (step_dir / "graphs").iterdir()) == STEP_GRAPHS
    assert not (step_dir.parent / "graphs").exists()  # no graphs comparing the steps (#786 Later)
    assert errors(run_log) == []


def test_burst_with_all_empty_resource_data_still_draws_every_panel(step_dir, host, deployment, run_log):  # noqa: F811
    (step_dir / "resource-usage.csv").unlink()
    host.fetchers.during_step[0].period_s = 60  # scaling as one value per minute: drawn as spans
    build(step_dir, host, deployment)
    second = step_dir.parent / "step-2"
    second.mkdir()  # a step with no data at all

    StepPlots(run_log).draw(step_dir, "burst", host, deployment)
    StepPlots(run_log).draw(second, "burst", host, deployment)

    expected = [g for g in STEP_GRAPHS if g != "04-every-request.png"]  # steady only
    assert sorted(p.name for p in (step_dir / "graphs").iterdir()) == expected
    assert sorted(p.name for p in (second / "graphs").iterdir()) == expected
    assert errors(run_log) == []


def test_every_request_bands_group_requests_by_send_window():
    windows = [{"ts": "2026-11-24T10:00:00.000Z"}, {"ts": "2026-11-24T10:00:01.000Z"}]
    row = lambda sent, latency, status="ok": {"sent": sent, "latency_s": latency, "status": status}
    requests = [
        row("2026-11-24T10:00:00.900Z", "0.5"),  # completes in window 1, but was sent in window 0
        row("2026-11-24T10:00:01.000Z", "0.2"),  # on the boundary: window 1
        row("2026-11-24T10:00:01.100Z", "", "timeout"),  # drawn on the timeout line, not in the bands
    ]

    p = StepPlots.by_send_window(windows, requests)

    assert list(p["p50"]) == [0.5, 0.2] and list(p["p100"]) == [0.5, 0.2]
    assert numpy.isnan(StepPlots.by_send_window(windows, [])["p50"]).all()


def test_a_failing_graph_is_logged_and_the_others_still_draw(step_dir, host, deployment, run_log, monkeypatch):  # noqa: F811
    build(step_dir, host, deployment)

    def broken(*_):
        raise ValueError("bad data")

    monkeypatch.setattr(StepPlots, "_stage_breakdown", broken)
    StepPlots(run_log).draw(step_dir, "steady", host, deployment)

    assert sorted(p.name for p in (step_dir / "graphs").iterdir()) == [g for g in STEP_GRAPHS if g != "02-stage-breakdown.png"]  # and no .tmp left
    [line] = errors(run_log)
    assert "02-stage-breakdown.png" in line and "ValueError: bad data" in line and "kept" not in line

    # a redraw that fails leaves the previous graph in place and says so
    monkeypatch.undo()
    StepPlots(run_log).draw(step_dir, "steady", host, deployment)
    before = (step_dir / "graphs" / "02-stage-breakdown.png").read_bytes()
    monkeypatch.setattr(StepPlots, "_stage_breakdown", broken)
    StepPlots(run_log).draw(step_dir, "steady", host, deployment)
    assert (step_dir / "graphs" / "02-stage-breakdown.png").read_bytes() == before
    assert errors(run_log)[-1].endswith("the previous graph is kept and is out of date")


@pytest.mark.parametrize(
    "values, labels",
    [
        ([0.2, 0.5], ["200 ms", "300 ms", "400 ms", "500 ms"]),  # inside one decade: every digit, never unlabelled
        ([0.21, 0.52, 30], ["200 ms", "500 ms", "1 s", "2 s", "5 s", "10 s", "20 s"]),  # wider: 1, 2, 5 per decade
    ],
)
def test_seconds_axis_labels_every_range(values, labels):
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    ax.plot(range(len(values)), values)
    Plots.seconds_axis(ax)
    fig.canvas.draw()
    lo, hi = ax.get_ylim()
    try:
        assert [t.get_text() for t, v in zip(ax.get_yticklabels(), ax.get_yticks(), strict=True) if lo <= v <= hi] == labels
        t_lo, t_top, t_hi = ax.yaxis.get_transform().transform([lo, max(values), hi])
        assert (t_hi - t_top) / (t_hi - t_lo) > 0.04  # headroom measured in symlog space: the top value is off the edge
    finally:
        plt.close(fig)


def test_seconds_axis_headroom_is_added_before_the_ticks_are_picked():
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    ax.plot([0, 1], [0.2, 0.5])
    Plots.seconds_axis(ax, headroom=4)
    fig.canvas.draw()
    lo, hi = ax.get_ylim()
    try:
        assert hi > 2  # room for the legend above the 0.5 s top
        shown = [t.get_text() for t, v in zip(ax.get_yticklabels(), ax.get_yticks(), strict=True) if lo <= v <= hi]
        assert shown == ["200 ms", "500 ms", "1 s", "2 s"]  # 1, 2, 5 per decade, not every digit
    finally:
        plt.close(fig)


def test_count_axis_starts_at_zero_and_period_edges_sit_on_the_minute():
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    try:
        flat = numpy.full(130, 5.0)
        Plots.zero_based(ax, [flat], integer=True)
        assert ax.get_ylim() == (0, 8.0)  # a flat 5 is not drawn as 4.8-5.2
        tl = Timeline([{"ts": "2026-12-07T06:22:16.472Z", "window_start": "2026-12-07T06:22:16.472Z"}], Host("mock", FetcherSchedule()))
        tl.end = 130.0
        StepPlots._period_edges(ax, tl, 60)
        assert [line.get_xdata()[0] for line in ax.lines] == pytest.approx([43.528, 103.528])  # exactly 06:23:00 and 06:24:00
    finally:
        plt.close(fig)


def timeline_row(seconds: float, window: bool = False, **cells: str) -> dict[str, str]:
    """A per-time-window.csv row `seconds` after 10:00:00 (an epoch-minute edge)."""
    ts = KeyedCsv.cell(at(seconds))
    return {"ts": ts, "window_start": ts if window else ""} | cells


def test_timeline_draws_each_reading_at_its_exact_time_and_joins_over_a_failed_poll(host):  # noqa: F811
    # readings at 0.25, 0.5, 1 and 5 s; the polls between 1 s and 5 s failed, so they have no row
    rows = [timeline_row(0, True), timeline_row(0.25, q="1"), timeline_row(0.5, q="2"), timeline_row(1, True, q="3"), timeline_row(5, q="4")]

    x, y = Timeline(rows, host).series("q", "transport")

    assert list(x) == [0.25, 0.5, 1, 5] and list(y) == [1, 2, 3, 4]  # exact times, one joined line


def test_timeline_draws_a_span_value_flat_across_its_period_clipped_to_the_step(host):  # noqa: F811
    host.fetchers.during_step[0].period_s = 60  # scaling: one value per minute
    rows = [timeline_row(30, True, c="1"), timeline_row(60, c="2"), timeline_row(90, True), timeline_row(150, True), timeline_row(180, c="5")]

    x, y = Timeline(rows, host, KeyedCsv.cell(at(205))).series("c", "scaling")

    # step from 10:00:30 to 10:03:25: 30-60 s clipped to the step start, 60-120 s, no 120-180 value (a gap), 180-240 s clipped to the step end
    assert numpy.allclose(x, [0, 30, 30, 90, numpy.nan, 150, 175], equal_nan=True)
    assert numpy.allclose(y, [1, 1, 2, 2, numpy.nan, 5, 5], equal_nan=True)


def test_a_held_count_and_queue_are_drawn_as_steps_without_dots(host, deployment, run_log):  # noqa: F811
    import matplotlib.pyplot as plt

    scaling, transport = host.fetchers.during_step
    scaling.holds_value = transport.holds_value = True  # a count of open spans: true until the next change
    scaling.count_types = frozenset({"running"})
    rows = [
        timeline_row(0, True, **{"runner.running.scaling": "1", "input.waiting.transport": "2"}),
        timeline_row(2.5, **{"runner.running.scaling": "3"}),
    ]
    tl = Timeline(rows, host, KeyedCsv.cell(at(5)))
    fig, axes = plt.subplots(4)
    try:
        StepPlots(run_log)._queue_panels(axes[:2], tl, host, deployment)
        StepPlots(run_log)._count_panels(axes[2:], tl, host, deployment)
        lines = [line for ax in axes for line in ax.lines]
        assert lines and all(line.get_drawstyle() == "steps-post" and line.get_marker() in ("None", None, "") for line in lines)
    finally:
        plt.close(fig)


def test_tiers_are_drawn_in_the_request_path_order():
    # deployment.json lists them alphabetically (Terraform sorts keys); a tier not in TIER_ORDER goes last
    resources = {"api": {}, "request_handler": {}, "response_handler": {}, "rest_service": {}, "runner": {}}
    tiered = Deployment("ws://127.0.0.1:1", resources, {}, {}, {})

    assert StepPlots._tiers(tiered) == ["rest_service", "request_handler", "runner", "response_handler", "api"]
    assert StepPlots._tiers(Deployment("ws://127.0.0.1:1", {}, {}, {}, {})) == [""]


def test_cost_graph_only_when_cost_csv_exists(tmp_path, run_log):
    CostReport(run_log).draw(tmp_path)
    assert not (tmp_path / "graphs").exists()

    day = datetime(2026, 11, 24, tzinfo=UTC)
    items = [CostItem(day, at(86400), "AmazonECS", 1.25, "UnblendedCost"), CostItem(day, at(86400), "AWSLambda", 0.1, "UnblendedCost")]
    MockCostFetcher("cost").store(CostInfo(items), tmp_path)
    CostReport(run_log).draw(tmp_path)

    assert (tmp_path / "graphs" / "cost-by-service.png").stat().st_size > 0
    assert errors(run_log) == []
