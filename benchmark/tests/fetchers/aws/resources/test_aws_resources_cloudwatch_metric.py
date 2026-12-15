from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.resources.cloudwatch_metric import CloudWatchMetricResourceFetcher
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
RESOURCES = {"rest_service": {"cluster": "akb", "service": "akb-rest"}, "runner": {"cluster": "akb", "service": "akb-runner"}}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, {}, {"region": "eu-west-1"})
METRICS = {"CPUUtilization": "cpu_pct", "MemoryUtilization": "mem_pct"}
STATS = ["Minimum", "Average", "Maximum"]


def at(minutes: float) -> datetime:
    """The time `minutes` after T0."""
    return T0 + timedelta(minutes=minutes)


def ecs_fetcher(clients) -> CloudWatchMetricResourceFetcher:
    """The ECS setup written in the comment in hosts/aws.py."""
    return CloudWatchMetricResourceFetcher(
        clients, "aws.ecs_service_metrics", "AWS/ECS", METRICS, {"ClusterName": "cluster", "ServiceName": "service"}
    )


@pytest.fixture
def stub(monkeypatch):
    """A stubbed CloudWatch client with the clock fixed at 10:05:30; every queued answer must be used."""
    # now = 10:05:30, metric_delay_s = 120: minutes up to 10:03 are known
    monkeypatch.setattr(CloudWatchMetricResourceFetcher, "_now", staticmethod(lambda: at(5.5)))
    with Stubber(offline_client("cloudwatch")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, start, end, results):
    """One get_metric_data call holding 2 tiers x 2 metrics x 3 statistics."""
    queries = [
        {
            "Id": f"m{t}_{m}_{s}",
            "MetricStat": {
                "Metric": {
                    "Namespace": "AWS/ECS",
                    "MetricName": metric,
                    "Dimensions": [{"Name": "ClusterName", "Value": "akb"}, {"Name": "ServiceName", "Value": service}],
                },
                "Period": 60,
                "Stat": stat,
            },
        }
        for t, service in enumerate(["akb-rest", "akb-runner"])
        for m, metric in enumerate(METRICS)
        for s, stat in enumerate(STATS)
    ]
    stub.add_response(
        "get_metric_data",
        {"MetricDataResults": results},
        {"MetricDataQueries": queries, "StartTime": start, "EndTime": end, "ScanBy": "TimestampAscending"},
    )


def test_one_call_stats_mapped_period_end_ts_newer_minutes_not_requested(stub, run_info):
    # EndTime = known_until (10:03): 10:03 and 10:04 aren't requested; the runner's 10:01 is missing (no running task)
    expect(
        stub,
        at(0),
        at(3),
        [
            {"Id": "m0_0_0", "Timestamps": [at(0)], "Values": [10.0]},
            {"Id": "m0_0_1", "Timestamps": [at(0)], "Values": [20.0]},
            {"Id": "m0_0_2", "Timestamps": [at(0)], "Values": [30.0]},
            {"Id": "m1_1_2", "Timestamps": [at(0), at(2)], "Values": [55.0, 60.0]},
        ],
    )
    usage = ecs_fetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, at(0), at(5))
    assert usage.samples == [
        ResourceSample(at(1), "rest_service", None, "cpu_pct", "min", 10.0),
        ResourceSample(at(1), "rest_service", None, "cpu_pct", "avg", 20.0),
        ResourceSample(at(1), "rest_service", None, "cpu_pct", "max", 30.0),
        ResourceSample(at(1), "runner", None, "mem_pct", "max", 55.0),
        ResourceSample(at(3), "runner", None, "mem_pct", "max", 60.0),
    ]


def test_no_datapoints_give_an_empty_result(stub, run_info):
    expect(stub, at(0), at(3), [])
    assert ecs_fetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, at(0), at(5)) == ResourceUsage()


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    assert ecs_fetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, at(5)) == ResourceUsage() and clients.calls == []


def test_name_period_and_the_six_metric_pairs():
    f = ecs_fetcher(FakeClients(None))
    assert f.name == "aws.ecs_service_metrics" and f.period_s == 60
    assert f.metrics == {(m, s) for m in ("cpu_pct", "mem_pct") for s in ("min", "avg", "max")}
