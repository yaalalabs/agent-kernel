from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.resources.lambda_insights import LambdaInsightsResourceFetcher
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(minutes=3)
RESOURCES = {"request_handler": {"function": "b-req"}, "runner": {"function": "b-runner"}}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, {}, {"region": "eu-west-1"})
TS = T0 + timedelta(minutes=1)
NOW = END + timedelta(minutes=10)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(LambdaInsightsResourceFetcher, "_now", staticmethod(lambda: NOW))


@pytest.fixture
def stub():
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def start_query_params(group_by):
    lo, hi, now = int(T0.timestamp() * 1000), int(END.timestamp() * 1000), int(NOW.timestamp() * 1000)
    query = (
        f'filter `_aws.Timestamp` >= {lo} and `_aws.Timestamp` < {hi} | filter function_name in ["b-req", "b-runner"] '
        "| fields floor(`_aws.Timestamp` / 60000) * 60000 as period "
        "| stats max(used_memory_max) as used_max, avg(used_memory_max) as used_avg, "
        f"max(memory_utilization) as pct_max, avg(memory_utilization) as pct_avg by {group_by}, period"
    )
    return {
        "logGroupNames": ["/aws/lambda-insights"],
        "startTime": int(T0.timestamp()),
        "endTime": int(NOW.timestamp()),  # events are written minutes after the invocation, so the search runs to now
        "queryString": f"filter toMillis(@timestamp) >= {lo} and toMillis(@timestamp) < {now} | {query}",
        "limit": LogsInsights.ROW_LIMIT,
        "queryLanguage": "CWLI",
    }


def expect(stub, rows, group_by="function_name, @logStream"):
    stub.add_response("start_query", {"queryId": "q1"}, start_query_params(group_by))
    results = [[{"field": k, "value": v} for k, v in row.items()] for row in rows]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": "q1", "maxItems": LogsInsights.ROW_LIMIT},
    )


def row(function, stream=None, used=("90", "60"), pct=("70.3", "46.9")):
    values = {"function_name": function, "period": str(int(T0.timestamp() * 1000))}  # the invocation-time bin, epoch ms
    if stream:
        values["@logStream"] = stream
    return {**values, "used_max": used[0], "used_avg": used[1], "pct_max": pct[0], "pct_avg": pct[1]}


def four(tier, worker):
    return [
        ResourceSample(TS, tier, worker, "mem_mb", "max", 90.0),
        ResourceSample(TS, tier, worker, "mem_mb", "avg", 60.0),
        ResourceSample(TS, tier, worker, "mem_pct", "max", 70.3),
        ResourceSample(TS, tier, worker, "mem_pct", "avg", 46.9),
    ]


def test_one_query_for_all_tiers_grouped_per_stream_function_to_tier_values_as_given(stub, run_info):
    expect(stub, [row("b-req", "s1"), row("b-runner", "s2"), row("someone-else", "s3")])
    clients = FakeClients(stub.client)
    usage = LambdaInsightsResourceFetcher(clients).fetch(run_info, DEPLOYMENT, T0, END)
    assert usage.samples == four("request_handler", "s1") + four("runner", "s2")  # unknown function skipped
    assert clients.calls == [("logs", "eu-west-1")]


def test_per_log_stream_false_groups_by_function_only_worker_none(stub, run_info):
    expect(stub, [row("b-runner")], group_by="function_name")
    usage = LambdaInsightsResourceFetcher(FakeClients(stub.client), per_log_stream=False).fetch(run_info, DEPLOYMENT, T0, END)
    assert usage.samples == four("runner", None)


def test_no_rows_is_empty(stub, run_info):
    expect(stub, [])
    assert LambdaInsightsResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END) == ResourceUsage()


def test_missing_log_group_is_no_events(stub, run_info):
    stub.add_client_error("start_query", "ResourceNotFoundException", expected_params=start_query_params("function_name, @logStream"))
    assert LambdaInsightsResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END) == ResourceUsage()


def test_other_client_error_raises(stub, run_info):
    stub.add_client_error("start_query", "AccessDeniedException")
    with pytest.raises(ClientError):
        LambdaInsightsResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    usage = LambdaInsightsResourceFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert usage == ResourceUsage() and clients.calls == []


def test_bin_refused_and_name():
    with pytest.raises(ValueError, match="bin_s"):
        LambdaInsightsResourceFetcher(FakeClients(None), bin_s=90)
    assert LambdaInsightsResourceFetcher(FakeClients(None)).name == "aws.lambda_insights"


def test_search_ends_at_the_window_end_when_it_is_later_than_now(stub, run_info, monkeypatch):
    monkeypatch.setattr(LambdaInsightsResourceFetcher, "_now", staticmethod(lambda: T0))
    params = start_query_params("function_name, @logStream")
    lo, hi = int(T0.timestamp() * 1000), int(END.timestamp() * 1000)
    params["endTime"] = int(END.timestamp())
    params["queryString"] = params["queryString"].replace(f"< {int(NOW.timestamp() * 1000)} |", f"< {hi} |", 1)
    assert f">= {lo} and toMillis(@timestamp) < {hi} |" in params["queryString"]
    stub.add_response("start_query", {"queryId": "q1"}, params)
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": [], "statistics": {"recordsMatched": 0.0}},
        {"queryId": "q1", "maxItems": LogsInsights.ROW_LIMIT},
    )
    assert LambdaInsightsResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END) == ResourceUsage()
