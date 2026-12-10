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
    """One query of `group` over [start, end), answering (seconds from T0, @message) rows."""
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
        [{"field": "@timestamp", "value": at(s).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]}, {"field": "@message", "value": m}] for s, m in messages
    ]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": group, "maxItems": LogsInsights.ROW_LIMIT},
    )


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
            (3, "app log: START RequestId: x"),  # not a Lambda line
            (3.5, "END RequestId: b"),  # repeated: the latest END is kept
            (4, "END RequestId: b"),
            (6, "START RequestId: c Version: $LATEST"),  # END after the step: open to the step end, no error
            (12, "END RequestId: c"),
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
            (-10, "START RequestId: lost-end Version: $LATEST"),  # its END was due by 20 s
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


def test_no_tiers_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = LambdaInvocationsScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, at(10))
    assert info == ScalingInfo() and clients.calls == []


def test_name_and_drawn_as_steps():
    fetcher = LambdaInvocationsScalingInfoFetcher(FakeClients(None))
    assert fetcher.name == "aws.lambda_invocations" and fetcher.holds_value and fetcher.period_s is None
