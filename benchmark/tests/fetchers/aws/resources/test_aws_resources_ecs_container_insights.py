from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.resources.ecs_container_insights import EcsContainerInsightsResourceFetcher
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(minutes=3)
SEARCH_END = END + timedelta(seconds=300)
RESOURCES = {
    "rest_service": {"cluster": "akb", "service": "akb-rest", "task_family": "akb-rest"},
    "runner": {"cluster": "akb", "service": "akb-runner", "task_family": "akb-runner"},
}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, {}, {"region": "eu-west-1"})
QUERY = (
    'filter Type = "Task" | filter TaskDefinitionFamily in ["akb-rest", "akb-runner"] '
    "| fields TaskId, TaskDefinitionFamily, CpuUtilized, CpuReserved, MemoryUtilized, MemoryReserved, Timestamp"
)


@pytest.fixture
def stub():
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def start_query_params():
    """The StartQuery the fetcher makes: the cluster's performance group, searched to the step's end + 300 s."""
    lo, hi = int(T0.timestamp() * 1000), int(SEARCH_END.timestamp() * 1000)
    return {
        "logGroupNames": ["/aws/ecs/containerinsights/akb/performance"],
        "startTime": int(T0.timestamp()),
        "endTime": int(SEARCH_END.timestamp()),
        "queryString": f"filter toMillis(@timestamp) >= {lo} and toMillis(@timestamp) < {hi} | {QUERY}",
        "limit": LogsInsights.ROW_LIMIT,
        "queryLanguage": "CWLI",
    }


def expect(stub, rows):
    """One query answered with `rows`, as Logs Insights gives them (every value a string)."""
    stub.add_response("start_query", {"queryId": "q1"}, start_query_params())
    results = [[{"field": k, "value": v} for k, v in row.items()] for row in rows]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": "q1", "maxItems": LogsInsights.ROW_LIMIT},
    )


def row(family="akb-runner", task="t1", at=T0, cpu=("128", "256"), mem=("500", "2048")):
    """A Type = "Task" event's fields; Timestamp is epoch ms."""
    return {
        "TaskId": task,
        "TaskDefinitionFamily": family,
        "CpuUtilized": cpu[0],
        "CpuReserved": cpu[1],
        "MemoryUtilized": mem[0],
        "MemoryReserved": mem[1],
        "Timestamp": str(int(at.timestamp() * 1000)),
    }


def fetch(stub, run_info):
    """The fetcher's read of the step [T0, END) through the stubbed client."""
    return EcsContainerInsightsResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)


def test_maths_tier_from_family_worker_is_task_and_ts_is_minute_end(stub, run_info):
    expect(stub, [row(), row("akb-rest", "t2", T0 + timedelta(minutes=1))])
    usage = fetch(stub, run_info)
    ts = T0 + timedelta(seconds=60)
    assert usage.samples[:3] == [
        ResourceSample(ts, "runner", "t1", "cpu_pct", "value", 50.0),  # 128 / 256 x 100
        ResourceSample(ts, "runner", "t1", "mem_pct", "value", 500 / 2048 * 100),
        ResourceSample(ts, "runner", "t1", "mem_mb", "value", pytest.approx(524.288)),  # 500 MiB
    ]
    assert {(s.ts, s.tier, s.worker) for s in usage.samples[3:]} == {(ts + timedelta(minutes=1), "rest_service", "t2")}


def test_rows_outside_the_step_or_of_another_family_skipped(stub, run_info):
    expect(stub, [row(at=T0 - timedelta(minutes=1)), row(at=END), row("someone-else"), row(at=END - timedelta(minutes=1))])
    assert {s.ts for s in fetch(stub, run_info).samples} == {END}


def test_timestamp_in_e_notation_is_read(stub, run_info):
    ms = int((T0 + timedelta(minutes=1)).timestamp() * 1000)
    expect(stub, [{**row(), "Timestamp": f"{ms / 10**12}E12"}])
    assert {s.ts for s in fetch(stub, run_info).samples} == {T0 + timedelta(minutes=2)}


def test_zero_reserved_gives_no_pct_sample(stub, run_info):
    expect(stub, [row(cpu=("0", "0"), mem=("100", "0"))])
    assert [s.metric for s in fetch(stub, run_info).samples] == ["mem_mb"]


def test_no_rows_is_empty(stub, run_info):
    expect(stub, [])
    assert fetch(stub, run_info) == ResourceUsage()


def test_missing_log_group_raises(stub, run_info):
    stub.add_client_error("start_query", "ResourceNotFoundException", expected_params=start_query_params())
    with pytest.raises(ClientError, match="ResourceNotFoundException"):
        fetch(stub, run_info)


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    usage = EcsContainerInsightsResourceFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert usage == ResourceUsage() and clients.calls == []


def test_name_and_period():
    fetcher = EcsContainerInsightsResourceFetcher(FakeClients(None))
    assert fetcher.name == "aws.ecs_container_insights" and fetcher.period_s == 60


def test_fetch_and_store_writes_resource_usage_csv(stub, run_info, tmp_path):
    expect(stub, [row()])
    EcsContainerInsightsResourceFetcher(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    lines = (tmp_path / "resource-usage.aws.ecs_container_insights.csv").read_text().splitlines()
    assert lines[0] == "ts,tier,worker,metric,stat,value,fetcher" and len(lines) == 4
    assert lines[1].endswith(",runner,t1,cpu_pct,value,50.0,aws.ecs_container_insights")
