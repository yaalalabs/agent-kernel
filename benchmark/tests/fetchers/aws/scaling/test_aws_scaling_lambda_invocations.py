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


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def now_is(monkeypatch, seconds: float) -> None:
    monkeypatch.setattr(LambdaInvocationsScalingInfoFetcher, "_now", staticmethod(lambda: at(seconds)))


@pytest.fixture
def stub(monkeypatch):
    now_is(monkeypatch, 1000)  # long after every read window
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


def test_start_and_end_lines_paired_by_id_read_back_by_each_tier_timeout_repeats_widen(stub, run_info):
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(40),  # 30 s timeout on both sides of the step
        [
            (-40, "END RequestId: old"),  # its START was before the read: left out, no error
            (-5, "START RequestId: a Version: $LATEST"),  # started before the step: counted from its start
            (1.5, "START RequestId: b Version: $LATEST"),
            (1.75, "START RequestId: b Version: $LATEST"),  # repeated: the earliest START is kept
            (2.25, "END RequestId: a"),
            (2.25, report("a", 7250)),  # warm: END - Duration is its START
            (3, "app log: START RequestId: x"),  # not a Lambda line
            (3.5, "END RequestId: b"),  # repeated: the latest END is kept
            (4, "END RequestId: b"),
            (4, report("b", 2250)),  # the run of the repeated START: the earlier START is kept
            (6, "START RequestId: c Version: $LATEST"),  # END after the step: open to the step end, no error
            (12, "END RequestId: c"),
            (12, report("c", 6000)),
            (12, "START RequestId: next Version: $LATEST"),  # the next step's: left out, no error
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(310), [])
    clients = FakeClients(stub.client)
    info = LambdaInvocationsScalingInfoFetcher(clients).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert info.samples == [
        CountSample(T0, "request_handler", "running", 1),
        CountSample(at(1.5), "request_handler", "running", 2),
        CountSample(at(2.25), "request_handler", "running", 1),
        CountSample(at(4), "request_handler", "running", 0),
        CountSample(at(6), "request_handler", "running", 1),
        CountSample(at(10), "request_handler", "running", 1),
        CountSample(T0, "runner", "running", 0),
        CountSample(at(10), "runner", "running", 0),
    ]
    assert info.errors == [] and clients.calls == [("logs", "eu-west-1")]


def test_a_line_without_its_pair_is_an_error_unless_its_pair_may_still_come(stub, run_info, monkeypatch):
    now_is(monkeypatch, 20)  # the read stops at now, before 10 s + the 30 s timeout
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(20),
        [
            (-12, "START RequestId: before Version: $LATEST"),
            (-11, "END RequestId: before"),  # no REPORT, but before the step: no error
            (-10, "START RequestId: lost-end Version: $LATEST"),  # its END was due by 20 s
            (8, "INIT_REPORT Init Duration: 10000.00 ms\tPhase: init\tStatus: timeout", "w9"),  # its REPORT may still come
            (3, "END RequestId: lost-start"),  # its START was due after -30 s
            (8, "START RequestId: running Version: $LATEST"),  # its END may still come (due by 38 s)
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(20), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert info.errors == [
        "request_handler: invocation lost-end has a START line at 2026-12-09T09:59:50.000Z but no END line",
        "request_handler: invocation lost-start has an END line at 2026-12-09T10:00:03.000Z but no START line",
    ]
    # still counted: lost-end from the step start to its end, lost-start from the step start to its END
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [(T0, 2), (at(3), 1), (at(8), 2), (at(10), 2)]


def test_a_cold_start_counts_from_its_init_the_init_timeout_from_its_init_report_on_the_same_log_stream(stub, run_info):
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(60),
        [
            (-20, report("edge", 5), "w6"),  # its START and END outside the read: nothing to move
            (1, "START RequestId: warm Version: $LATEST", "w1"),
            (4, "END RequestId: warm", "w1"),
            (4, report("warm", 3000), "w1"),  # no Init Duration: from END - 3 s, its START
            (2, "INIT_REPORT Init Duration: 10000.00 ms\tPhase: init\tStatus: timeout", "w3"),
            (5, "START RequestId: lost-report Version: $LATEST", "w4"),
            (8, "END RequestId: lost-report", "w4"),  # no REPORT: from its START, an error
            (10, "START RequestId: cold Version: $LATEST", "w2"),
            (12.01, "START RequestId: timed-out Version: $LATEST", "w3"),
            (14, "INIT_REPORT Init Duration: 2000.00 ms\tPhase: invoke\tStatus: error\tError Type: Runtime.Unknown", "w3"),  # inside its Duration
            (14.3, "END RequestId: cold", "w2"),
            (14.3, report("cold", 4300, 8500), "w2"),  # from END - 4.3 s - 8.5 s
            (20, "INIT_REPORT Init Duration: 10000.00 ms\tPhase: init\tStatus: timeout", "w5"),  # no REPORT after it: an error
            (24, "END RequestId: timed-out", "w3"),
            (24, report("timed-out", 12000), "w3"),  # from END - 12 s - the 10 s INIT_REPORT of its log stream
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(330), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(30))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [
        (T0, 0),
        (at(1), 1),
        (at(1.5), 2),  # cold
        (at(2), 3),  # timed-out
        (at(4), 2),
        (at(5), 3),
        (at(8), 2),
        (at(14.3), 1),
        (at(24), 0),
        (at(30), 0),
    ]
    assert info.errors == [
        "request_handler: invocation lost-report has an END line at 2026-12-09T10:00:08.000Z but no REPORT line, counted from its START line",
        "request_handler: log stream w5 has an INIT_REPORT line at 2026-12-09T10:00:20.000Z but no REPORT line after it",
    ]


def test_an_init_across_the_step_end_counts_from_its_init_start_a_worker_started_ahead_from_its_start(stub, run_info, monkeypatch):
    now_is(monkeypatch, 20)  # the read stops at now, before 10 s + the 30 s timeout
    init = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(20),
        [
            (-25, init, "w5"),  # started ahead of any request (proactive init), idle until its START
            (-15, init, "w4"),  # started ahead, never given a request: not counted, no error
            (1, "START RequestId: ahead Version: $LATEST", "w5"),
            (2, init, "w2"),
            (3, "END RequestId: ahead", "w5"),
            (3, report("ahead", 2000), "w5"),  # no Init Duration: from END - 2 s, its START, not its INIT_START
            (4, "START RequestId: cold Version: $LATEST", "w2"),
            (6, "END RequestId: cold", "w2"),
            (6, report("cold", 2000, 2000), "w2"),  # from END - 2 s - 2 s, as its INIT_START
            (-20, init, "w6"),
            (9, "START RequestId: ahead-edge Version: $LATEST", "w6"),  # started ahead, END past the read: from its START
            (9.5, init, "w1"),  # init across the step end: from 9.5 s though its END and REPORT are past the read
            (10.5, "START RequestId: edge Version: $LATEST", "w1"),
            (12, init, "w3"),  # no START yet: still starting at the read's edge, after the step
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(20), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [
        (T0, 0),
        (at(1), 1),
        (at(2), 2),
        (at(3), 1),
        (at(6), 0),
        (at(9), 1),
        (at(9.5), 2),
        (at(10), 2),
    ]
    assert info.errors == []


def test_a_worker_still_starting_at_the_read_edge_counts_from_its_init_start(stub, run_info, monkeypatch):
    now_is(monkeypatch, 15)
    init = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"
    expect(stub, "/aws/lambda/b-req", at(-30), at(15), [(8, init, "w1")])  # within the init limit of the read end
    expect(stub, "/aws/lambda/b-runner", at(-300), at(15), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [(T0, 0), (at(8), 1), (at(10), 1)]
    assert info.errors == []


def test_an_init_start_inside_a_request_is_not_a_new_boot(stub, run_info, monkeypatch):
    now_is(monkeypatch, 15)  # the read stops within the init limit of the second INIT_START
    init = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(15),
        [
            (-10, init, "w1"),
            (0, "INIT_REPORT Init Duration: 10000.00 ms\tPhase: init\tStatus: timeout", "w1"),
            (0.1, "START RequestId: r Version: $LATEST", "w1"),
            (1, init, "w1"),  # the init run again inside r: not a worker booting
            (3, "INIT_REPORT Init Duration: 2000.00 ms\tPhase: invoke\tStatus: success", "w1"),
            (5, "END RequestId: r", "w1"),
            (5, report("r", 4900), "w1"),  # from END - 4.9 s - the 10 s INIT_REPORT: its first INIT_START
            (6, "START RequestId: next Version: $LATEST", "w1"),  # warm, END past the read: from its START, not 1 s
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(15), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [(T0, 1), (at(5), 0), (at(6), 1), (at(10), 1)]
    assert info.errors == []


def test_an_init_start_inside_a_request_is_not_a_worker_booting_at_the_read_edge(stub, run_info, monkeypatch):
    now_is(monkeypatch, 12)  # the read stops within the init limit of the second INIT_START, no START after it
    init = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(12),
        [
            (-10, init, "w1"),
            (0, "INIT_REPORT Init Duration: 10000.00 ms\tPhase: init\tStatus: timeout", "w1"),
            (0.1, "START RequestId: r Version: $LATEST", "w1"),
            (1, init, "w1"),  # the init run again inside r: not counted as a second worker
            (5, "END RequestId: r", "w1"),
            (5, report("r", 4900), "w1"),
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(12), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [(T0, 1), (at(5), 0), (at(10), 0)]
    assert info.errors == []


def test_a_lost_end_line_still_frees_the_stream_at_its_report(stub, run_info, monkeypatch):
    now_is(monkeypatch, 12)
    init = "INIT_START Runtime Version: python:3.12.v38\tRuntime Version ARN: arn:aws:lambda:eu-west-1::runtime:abc"
    expect(
        stub,
        "/aws/lambda/b-req",
        at(-30),
        at(12),
        [
            (0, "START RequestId: r Version: $LATEST", "w1"),
            (2, report("r", 2000), "w1"),  # its END line lost: open to the step end, as before
            (8.5, init, "w1"),  # the worker boots again after r: a new boot, not inside r
            (9.5, "START RequestId: s Version: $LATEST", "w1"),  # END past the read: from its INIT_START
        ],
    )
    expect(stub, "/aws/lambda/b-runner", at(-300), at(12), [])
    info = LambdaInvocationsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, at(10))
    assert [(s.ts, s.value) for s in info.samples if s.tier == "request_handler"] == [(T0, 1), (at(8.5), 2), (at(10), 2)]
    assert info.errors == []


def test_no_tiers_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = LambdaInvocationsScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, at(10))
    assert info == ScalingInfo() and clients.calls == []


def test_name_and_drawn_as_steps():
    fetcher = LambdaInvocationsScalingInfoFetcher(FakeClients(None))
    assert fetcher.name == "aws.lambda_invocations" and fetcher.holds_value and fetcher.period_s is None
