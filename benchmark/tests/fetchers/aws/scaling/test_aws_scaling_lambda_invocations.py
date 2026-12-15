from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.scaling.lambda_invocations import LambdaInvocationsScalingInfoFetcher
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
RESOURCES = {"request_handler": {"function": "b-req"}, "runner": {"function": "b-runner"}}
LOGS = {"request_handler": "/aws/lambda/b-req", "runner": "/aws/lambda/b-runner"}
SETTINGS = {"region": "eu-west-1", "tiers": {"request_handler": {"timeout_s": 30}, "runner": {"timeout_s": 300}}}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, LOGS, SETTINGS)
INIT_START = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


@pytest.fixture
def stub():
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, group, start, end, messages):
    """One query of `group` over [start, end), answering (seconds from T0, @message[, @logStream]) rows."""
    lo, hi = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    stub.add_response(
        "start_query",
        {"queryId": group},
        {
            "logGroupNames": [group],
            "startTime": int(start.timestamp()),
            "endTime": int(end.timestamp()),
            "queryString": f"filter toMillis(@timestamp) >= {lo} and toMillis(@timestamp) < {hi} | {LambdaInvocationsScalingInfoFetcher.QUERY}",
            "limit": LogsInsights.ROW_LIMIT,
            "queryLanguage": "CWLI",
        },
    )
    results = [
        [
            {"field": "@timestamp", "value": at(s).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]},
            {"field": "@message", "value": m},
            {"field": "@logStream", "value": stream[0] if stream else "w1"},
        ]
        for s, m, *stream in messages
    ]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": group, "maxItems": LogsInsights.ROW_LIMIT},
    )


def report(request_id: str, duration_ms: float, init_ms: float | None = None) -> str:
    """A REPORT line as Lambda writes it, with `Init Duration` on a cold start."""
    line = f"REPORT RequestId: {request_id}\tDuration: {duration_ms:.2f} ms\tBilled Duration: {round(duration_ms) + 1} ms\tMemory Size: 1024 MB\tMax Memory Used: 210 MB"
    return line + (f"\tInit Duration: {init_ms:.2f} ms" if init_ms is not None else "")


def init_failed(init_ms: float, phase: str = "init") -> str:
    return f"INIT_REPORT Init Duration: {init_ms:.2f} ms\tPhase: {phase}\tStatus: timeout"


def request_handler(stub, run_info, messages, end: float = 10) -> tuple[list[tuple[datetime, int]], list[str]]:
    """The request handler's (ts, running) samples and the errors for a step from 0 s to `end`, the runner reading nothing."""
    expect(stub, "/aws/lambda/b-req", T0, at(end), messages)
    expect(stub, "/aws/lambda/b-runner", T0, at(end), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(end))
    return [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"], info.errors


def test_each_tier_reads_exactly_the_step_and_pairs_lines_per_log_stream(stub, run_info):
    expect(
        stub,
        "/aws/lambda/b-req",
        T0,
        at(10),
        [
            (1, "START RequestId: a Version: $LATEST", "w1"),
            (2, "START RequestId: b Version: $LATEST", "w2"),  # another worker: no END, still running at the step end
            (5, "START RequestId: c Version: $LATEST", "w1"),  # a's worker takes another request: a's END was lost
        ],
    )
    expect(stub, "/aws/lambda/b-runner", T0, at(10), [(3, "START RequestId: r Version: $LATEST", "w1")])
    clients = FakeClients(stub.client)
    info = LambdaInvocationsScalingInfoFetcher(clients).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert info.samples == [
        CountSample(T0, "request_handler", "running", 0),
        CountSample(at(1), "request_handler", "running", 1),
        CountSample(at(2), "request_handler", "running", 2),
        CountSample(at(5), "request_handler", "running", 2),  # a closes as c opens
        CountSample(at(10), "request_handler", "running", 2),
        CountSample(T0, "runner", "running", 0),
        CountSample(at(3), "runner", "running", 1),
        CountSample(at(10), "runner", "running", 1),
    ]
    assert info.errors == ["request_handler: invocation a has a START line at 2026-12-09T10:00:01.000Z but no END line"]
    assert clients.calls == [("logs", "eu-west-1")]


def test_a_warm_request_runs_from_its_start_to_its_end(stub, run_info):
    samples, errors = request_handler(stub, run_info, [(1, "START RequestId: a Version: $LATEST"), (3, "END RequestId: a"), (3, report("a", 2000))])
    assert samples == [(T0, 0), (at(1), 1), (at(3), 0), (at(10), 0)] and errors == []


def test_an_end_first_on_its_stream_runs_from_the_step_start_without_error(stub, run_info):  # scenarios 1, 7
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (2, "END RequestId: a", "w1"),
            (2, report("a", 5000), "w1"),  # from -3 s, clipped to the step start
            (4, "END RequestId: b", "w2"),  # no REPORT read either: from the step start
        ],
    )
    assert samples == [(T0, 2), (at(2), 1), (at(4), 0), (at(10), 0)] and errors == []


def test_a_start_without_its_end_is_running_at_the_step_end_without_error(stub, run_info):  # scenarios 2, 3
    samples, errors = request_handler(stub, run_info, [(6, "START RequestId: a Version: $LATEST")])
    assert samples == [(T0, 0), (at(6), 1), (at(10), 1)] and errors == []


def test_an_init_start_near_the_step_end_without_a_start_is_running_from_it(stub, run_info):  # scenarios 4, 5, 6
    samples, errors = request_handler(stub, run_info, [(8, INIT_START)])
    assert samples == [(T0, 0), (at(8), 1), (at(10), 1)] and errors == []


def test_an_older_init_start_without_a_start_is_a_spare_not_counted_without_error(stub, run_info):  # scenario 5, spare
    samples, errors = request_handler(stub, run_info, [(5, INIT_START)], end=30)  # 25 s before the step end
    assert samples == [(T0, 0), (at(30), 0)] and errors == []


def test_a_lost_end_line_is_closed_by_its_report(stub, run_info):  # scenario 9
    samples, errors = request_handler(stub, run_info, [(0, "START RequestId: a Version: $LATEST"), (2, report("a", 2000))])
    assert samples == [(T0, 1), (at(2), 0), (at(10), 0)] and errors == []


def test_a_zip_cold_start_runs_from_end_minus_duration_minus_init_duration(stub, run_info):  # scenario 14
    samples, errors = request_handler(
        stub,
        run_info,
        [(1, INIT_START), (2.8, "START RequestId: a Version: $LATEST"), (7, "END RequestId: a"), (7, report("a", 4200, 1800))],
    )
    assert samples == [(T0, 0), (at(1), 1), (at(7), 0), (at(10), 0)] and errors == []


def test_an_image_cold_start_without_init_start_runs_from_end_minus_duration_minus_init_duration(stub, run_info):  # 14, image
    samples, errors = request_handler(
        stub, run_info, [(2.8, "START RequestId: a Version: $LATEST"), (7, "END RequestId: a"), (7, report("a", 4200, 1800))]
    )
    assert samples == [(T0, 0), (at(1), 1), (at(7), 0), (at(10), 0)] and errors == []


def test_an_init_timeout_adds_its_init_duration_to_the_streams_next_report(stub, run_info):  # scenario 15
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (1, INIT_START),
            (11, init_failed(10000)),
            (18, "START RequestId: a Version: $LATEST"),  # the init runs again inside the request
            (23, "END RequestId: a"),
            (23, report("a", 12000)),  # from 23 - 12 - the INIT_REPORT's 10 s
        ],
        end=40,
    )
    assert samples == [(T0, 0), (at(1), 1), (at(23), 0), (at(40), 0)] and errors == []


def test_a_failed_init_without_a_start_at_the_step_end_runs_from_its_init_start(stub, run_info):  # scenario 15 at the step end
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (50, init_failed(10000), "w1"),  # its request's START may come up to the 30 s timeout later: from 40 s
            (20, init_failed(10000), "w2"),  # 40 s before the step end: no request came, an error, not counted
        ],
        end=60,
    )
    assert samples == [(T0, 0), (at(40), 1), (at(60), 1)]
    assert errors == ["request_handler: log stream w2 has an INIT_REPORT line at 2026-12-09T10:00:20.000Z but no REPORT line after it"]


def test_an_init_re_run_inside_the_request_is_skipped(stub, run_info):  # scenario 16
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (2, init_failed(7065, "invoke"), "w1"),
            (2, "START RequestId: a Version: $LATEST", "w1"),
            (9, "END RequestId: a", "w1"),
            (9, report("a", 7000), "w1"),  # its Duration holds the re-run init: from its START
            (5, init_failed(2000, "invoke"), "w2"),  # alone on its stream: not a boot, no error
        ],
    )
    assert samples == [(T0, 0), (at(2), 1), (at(9), 0), (at(10), 0)] and errors == []


def test_a_spare_used_later_runs_from_its_start(stub, run_info):  # scenario 18
    samples, errors = request_handler(
        stub,
        run_info,
        [(1, INIT_START), (20, "START RequestId: a Version: $LATEST"), (21, "END RequestId: a"), (21, report("a", 1000))],  # no Init Duration
        end=30,
    )
    assert samples == [(T0, 0), (at(20), 1), (at(21), 0), (at(30), 0)] and errors == []


def test_without_its_report_the_first_request_runs_from_its_boot_start(stub, run_info):  # rule 4
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (15, INIT_START, "w1"),
            (20, "START RequestId: a Version: $LATEST", "w1"),  # 5 s after its INIT_START: from 15 s
            (1, INIT_START, "w2"),
            (20, "START RequestId: b Version: $LATEST", "w2"),  # 19 s after: a spare, from its START
            (22, init_failed(10000), "w3"),
            (22.05, "START RequestId: c Version: $LATEST", "w3"),
            (27, "END RequestId: c", "w3"),  # REPORT past the step end: from its failed init's start, 12 s
        ],
        end=30,
    )
    assert samples == [(T0, 0), (at(12), 1), (at(15), 2), (at(20), 3), (at(27), 2), (at(30), 2)] and errors == []


def test_an_init_start_after_the_streams_first_request_is_not_a_new_worker(stub, run_info):  # rule 5
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (1, "START RequestId: a Version: $LATEST", "w1"),
            (2, "END RequestId: a", "w1"),
            (2, report("a", 1000), "w1"),
            (8, INIT_START, "w1"),  # no START after it: not counted
            (0.5, "START RequestId: b Version: $LATEST", "w2"),
            (1, "END RequestId: b", "w2"),
            (1, report("b", 500), "w2"),
            (8, INIT_START, "w2"),
            (9, "START RequestId: c Version: $LATEST", "w2"),  # not the first request: from its START
        ],
    )
    assert samples == [(T0, 0), (at(0.5), 1), (at(1), 1), (at(2), 0), (at(9), 1), (at(10), 1)] and errors == []


def test_an_end_without_its_start_mid_stream_is_an_error_counted_only_from_its_report(stub, run_info):  # rule 6
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (1, "START RequestId: a Version: $LATEST"),
            (2, "END RequestId: a"),
            (2, report("a", 1000)),
            (5, "END RequestId: b"),
            (5, report("b", 2000)),  # from 3 s
            (7, "END RequestId: c"),  # no REPORT either: not counted
            (8, report("d", 500)),  # END lost too: the error names its REPORT, counted from 7.5 s
        ],
    )
    assert samples == [(T0, 0), (at(1), 1), (at(2), 0), (at(3), 1), (at(5), 0), (at(7.5), 1), (at(8), 0), (at(10), 0)]
    assert errors == [
        "request_handler: invocation b has an END line at 2026-12-09T10:00:05.000Z but no START line",
        "request_handler: invocation c has an END line at 2026-12-09T10:00:07.000Z but no START line",
        "request_handler: invocation d has a REPORT line at 2026-12-09T10:00:08.000Z but no START line",
    ]


def test_a_start_followed_by_another_start_is_an_error_closed_by_the_next_one(stub, run_info):  # rule 3
    samples, errors = request_handler(
        stub,
        run_info,
        [(1, "START RequestId: a Version: $LATEST"), (4, "START RequestId: b Version: $LATEST"), (6, "END RequestId: b"), (6, report("b", 2000))],
    )
    assert samples == [(T0, 0), (at(1), 1), (at(4), 1), (at(6), 0), (at(10), 0)]
    assert errors == ["request_handler: invocation a has a START line at 2026-12-09T10:00:01.000Z but no END line"]


def test_app_lines_holding_the_words_are_skipped_and_repeated_lines_widen(stub, run_info):
    samples, errors = request_handler(
        stub,
        run_info,
        [
            (1, "app log: INIT_START and START RequestId: x"),
            (1.5, "START RequestId: b Version: $LATEST"),
            (1.75, "START RequestId: b Version: $LATEST"),  # repeated: the earliest START is kept
            (3, "app log: END RequestId: b"),
            (3.5, "END RequestId: b"),
            (4, "END RequestId: b"),  # repeated: the latest END is kept
            (4, report("b", 2250)),
        ],
    )
    assert samples == [(T0, 0), (at(1.5), 1), (at(4), 0), (at(10), 0)] and errors == []


def test_no_tiers_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = LambdaInvocationsScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, at(10))
    assert info == ScalingInfo() and clients.calls == []


def test_name_and_drawn_as_steps():
    fetcher = LambdaInvocationsScalingInfoFetcher(FakeClients(None))
    assert fetcher.name == "aws.lambda_invocations" and fetcher.holds_value and fetcher.period_s is None
