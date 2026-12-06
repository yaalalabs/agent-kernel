from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.scaling.cloudwatch_metric import CloudWatchMetricScalingInfoFetcher
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
RESOURCES = {"request_handler": {"function": "b-req"}, "agent_runner": {"function": "b-runner"}}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, {}, {"region": "eu-west-1"})


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def stub(monkeypatch):
    # now = 10:05:30, metric_delay_s = 120: minutes up to 10:03 are known
    monkeypatch.setattr(CloudWatchMetricScalingInfoFetcher, "_now", staticmethod(lambda: at(5.5)))
    with Stubber(offline_client("cloudwatch")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def fetcher(stub) -> CloudWatchMetricScalingInfoFetcher:
    return CloudWatchMetricScalingInfoFetcher(FakeClients(stub.client), "AWS/Lambda", "ConcurrentExecutions", "FunctionName")


def expect(stub, start, end, results):
    stub.add_response(
        "get_metric_data",
        {"MetricDataResults": results},
        {
            "MetricDataQueries": [
                {
                    "Id": f"m{i}",
                    "MetricStat": {
                        "Metric": {
                            "Namespace": "AWS/Lambda",
                            "MetricName": "ConcurrentExecutions",
                            "Dimensions": [{"Name": "FunctionName", "Value": fn}],
                        },
                        "Period": 60,
                        "Stat": "Maximum",
                    },
                }
                for i, fn in enumerate(["b-req", "b-runner"])
            ],
            "StartTime": start,
            "EndTime": end,
            "ScanBy": "TimestampAscending",
        },
    )


def test_one_query_per_tier_period_end_ts_missing_minutes_zero_newer_left_out(stub, run_info):
    # 10:01 has no datapoint (idle minute); the runner tier has none at all (idle lookback); 10:03 and 10:04 are too new
    expect(stub, at(0), at(3), [{"Id": "m0", "Timestamps": [at(0), at(2)], "Values": [2.0, 5.0]}, {"Id": "m1", "Timestamps": [], "Values": []}])
    info = fetcher(stub).fetch(run_info, DEPLOYMENT, at(0), at(5))
    assert info.samples == [
        CountSample(at(1), "request_handler", "running", 2),
        CountSample(at(2), "request_handler", "running", 0),
        CountSample(at(3), "request_handler", "running", 5),
        CountSample(at(1), "agent_runner", "running", 0),
        CountSample(at(2), "agent_runner", "running", 0),
        CountSample(at(3), "agent_runner", "running", 0),
    ]
    assert info.spans == []


def test_short_read_moved_back_to_latest_known_minute(stub, run_info):
    # a step-end check reads [10:05, 10:05]: only 10:02 (ending 10:03) is known yet
    expect(stub, at(2), at(3), [{"Id": "m0", "Timestamps": [at(2)], "Values": [4.0]}, {"Id": "m1", "Timestamps": [at(2)], "Values": [1.0]}])
    info = fetcher(stub).fetch(run_info, DEPLOYMENT, at(5), at(5))
    assert info.samples == [CountSample(at(3), "request_handler", "running", 4), CountSample(at(3), "agent_runner", "running", 1)]


def test_datapoint_off_the_grid_raises_instead_of_reading_as_zero(stub, run_info):
    # e.g. a datapoint labelled with its period's end, or 30 s into a minute: it matches no period start
    expect(stub, at(0), at(3), [{"Id": "m0", "Timestamps": [at(0.5)], "Values": [4.0]}, {"Id": "m1", "Timestamps": [], "Values": []}])
    with pytest.raises(RuntimeError, match="off the 60 s grid"):
        fetcher(stub).fetch(run_info, DEPLOYMENT, at(0), at(5))


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = CloudWatchMetricScalingInfoFetcher(clients, "AWS/Lambda", "ConcurrentExecutions", "FunctionName").fetch(
        run_info, Deployment("", {}, {}, {}, {}), T0, at(5)
    )
    assert info == ScalingInfo() and clients.calls == []


def test_name_and_is_settled_through_the_base():
    f = CloudWatchMetricScalingInfoFetcher(FakeClients(None), "AWS/Lambda", "ConcurrentExecutions", "FunctionName")
    assert f.name == "aws.cloudwatch_metric.ConcurrentExecutions" and f.count_types == {"running"}
    start = ScalingInfo([CountSample(at(1), "agent_runner", "running", 0)])
    assert f.is_settled(ScalingInfo([CountSample(at(1), "agent_runner", "running", 3), CountSample(at(2), "agent_runner", "running", 0)]), start)
    assert not f.is_settled(ScalingInfo([CountSample(at(2), "agent_runner", "running", 2)]), start)


def test_old_step_read_at_the_end_of_the_run_has_every_minute_known(stub, run_info, monkeypatch):
    # after-all-steps reads a step [10:00, 10:05] hours later: no minute is cut off as not yet known
    monkeypatch.setattr(CloudWatchMetricScalingInfoFetcher, "_now", staticmethod(lambda: at(180)))
    expect(stub, at(0), at(5), [{"Id": "m0", "Timestamps": [at(4)], "Values": [3.0]}, {"Id": "m1", "Timestamps": [], "Values": []}])
    info = fetcher(stub).fetch(run_info, DEPLOYMENT, at(0), at(5))
    assert [s.ts for s in info.samples if s.tier == "request_handler"] == [at(m) for m in range(1, 6)]
    assert info.samples[4] == CountSample(at(5), "request_handler", "running", 3)
