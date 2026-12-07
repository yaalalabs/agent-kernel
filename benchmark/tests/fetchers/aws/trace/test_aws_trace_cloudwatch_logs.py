from datetime import UTC, datetime, timedelta

import pytest
from agentkernel.core import TraceStage
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.trace.cloudwatch_logs import CloudWatchLogsTraceFetcher
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(seconds=60)
# two components share a log group: it is queried once
LOGS = {"api": "/aws/lambda/b-api", "agent": "/aws/lambda/a-agent", "connect": "/aws/lambda/b-api"}
DEPLOYMENT = Deployment("wss://x", {}, {}, LOGS, {"region": "eu-west-1"})


@pytest.fixture
def stub():
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def trace(ts: str, stage: str, request_id: str, logger: str = "ak.pipeline.agent_runner") -> str:
    # a leading prefix (as some log backends add) must not stop the parse
    return f"[TRACE]\t{ts} - {logger} - TRACE - [{stage}] request_id={request_id}"


def expect(stub, messages):
    lo, hi = int(T0.timestamp() * 1000), int(END.timestamp() * 1000)
    stub.add_response(
        "start_query",
        {"queryId": "q1"},
        {
            "logGroupNames": ["/aws/lambda/a-agent", "/aws/lambda/b-api"],
            "startTime": int(T0.timestamp()),
            "endTime": int(END.timestamp()),
            "queryString": f"filter toMillis(@timestamp) >= {lo} and toMillis(@timestamp) < {hi} | {CloudWatchLogsTraceFetcher.QUERY}",
            "limit": LogsInsights.ROW_LIMIT,
            "queryLanguage": "CWLI",
        },
    )
    results = [
        [{"field": "@timestamp", "value": "2026-11-29 10:00:59.000"}, {"field": "@message", "value": m}, {"field": "@ptr", "value": "p"}]
        for m in messages
    ]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": "q1", "maxItems": LogsInsights.ROW_LIMIT},
    )


def test_parses_trace_lines_skips_others_one_query_for_all_groups(stub, run_info):
    expect(
        stub,
        [
            trace("2026-11-29T10:00:01.250Z", "REQUEST_HANDLER_START", "req-1"),
            "START RequestId: abc Version: $LATEST",
            "2026-11-29T10:00:02.000Z - ak - TRACE - [NOT_A_STAGE] request_id=req-1",
            trace("2026-11-29T10:00:03.500Z", "AGENT_DONE", "req-1"),
            trace("2026-11-29T10:00:04.000Z", "REQUEST_HANDLER_START", "req 2 with spaces"),
        ],
    )
    clients = FakeClients(stub.client)
    info = CloudWatchLogsTraceFetcher(clients).fetch(run_info, DEPLOYMENT, T0, END)
    assert info.stages == {
        "req-1": {TraceStage.REQUEST_HANDLER_START: T0 + timedelta(seconds=1.25), TraceStage.AGENT_DONE: T0 + timedelta(seconds=3.5)},
        "req 2 with spaces": {TraceStage.REQUEST_HANDLER_START: T0 + timedelta(seconds=4)},
    }
    assert clients.calls == [("logs", "eu-west-1")]


def test_repeated_stage_keeps_earliest_line_timestamp(stub, run_info):
    # later line first: order in the result must not matter; @timestamp (10:00:59) is never used
    expect(stub, [trace("2026-11-29T10:00:09.000Z", "AGENT_DONE", "req-1"), trace("2026-11-29T10:00:05.000Z", "AGENT_DONE", "req-1")])
    info = CloudWatchLogsTraceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)
    assert info.stages == {"req-1": {TraceStage.AGENT_DONE: T0 + timedelta(seconds=5)}}


def test_empty_logs_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = CloudWatchLogsTraceFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert info.stages == {} and clients.calls == []


def test_fetch_and_store_writes_stage_timestamps_csv(stub, run_info, tmp_path):
    expect(stub, [trace("2026-11-29T10:00:01.000Z", "REQUEST_HANDLER_START", "req-1")])
    CloudWatchLogsTraceFetcher(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    lines = (tmp_path / "stage-timestamps.aws.cloudwatch_logs.csv").read_text().splitlines()
    assert lines[0] == "request_id,stage,ts" and len(lines) == 2 and lines[1].startswith("req-1,")
