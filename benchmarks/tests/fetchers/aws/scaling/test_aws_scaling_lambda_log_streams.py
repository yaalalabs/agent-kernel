from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.scaling.lambda_log_streams import LambdaLogStreamsScalingInfoFetcher
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
RESOURCES = {"request_handler": {"function": "b-req"}, "agent_runner": {"function": "b-runner"}}
LOGS = {"request_handler": "/aws/lambda/b-req", "agent_runner": "/aws/lambda/b-runner"}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, LOGS, {"region": "eu-west-1"})


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def stub(monkeypatch):
    # now = 10:05:30, log_delay_s = 120: minutes up to 10:03 are known
    monkeypatch.setattr(LambdaLogStreamsScalingInfoFetcher, "_now", staticmethod(lambda: at(5.5)))
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, group, start, end, rows, bin_="1m"):
    query = f'filter @type = "REPORT" | stats count(*) as n by @logStream, bin({bin_}) as period'
    lo, hi = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    stub.add_response(
        "start_query",
        {"queryId": group},
        {
            "logGroupNames": [group],
            "startTime": int(start.timestamp()),
            "endTime": int(end.timestamp()),
            "queryString": f"filter toMillis(@timestamp) >= {lo} and toMillis(@timestamp) < {hi} | {query}",
            "limit": LogsInsights.ROW_LIMIT,
            "queryLanguage": "CWLI",
        },
    )
    results = [
        [{"field": "@logStream", "value": stream}, {"field": "period", "value": period}, {"field": "n", "value": "3"}] for stream, period in rows
    ]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(len(results))}},
        {"queryId": group, "maxItems": LogsInsights.ROW_LIMIT},
    )


def test_rows_per_period_are_the_running_count_missing_periods_zero_newer_left_out(stub, run_info):
    # read [10:00, 10:03) only: 10:03 and 10:04 are newer than log_delay_s
    expect(
        stub,
        "/aws/lambda/b-req",
        at(0),
        at(3),
        [("s1", "2026-11-29 10:00:00.000"), ("s2", "2026-11-29 10:00:00.000"), ("s1", "2026-11-29 10:02:00.000")],
    )
    expect(stub, "/aws/lambda/b-runner", at(0), at(3), [])  # idle lookback
    clients = FakeClients(stub.client)
    info = LambdaLogStreamsScalingInfoFetcher(clients).fetch(run_info, DEPLOYMENT, at(0), at(5))
    assert info.samples == [
        CountSample(at(1), "request_handler", "running", 2),
        CountSample(at(2), "request_handler", "running", 0),
        CountSample(at(3), "request_handler", "running", 1),
        CountSample(at(1), "agent_runner", "running", 0),
        CountSample(at(2), "agent_runner", "running", 0),
        CountSample(at(3), "agent_runner", "running", 0),
    ]
    assert info.spans == [] and clients.calls == [("logs", "eu-west-1")]


def test_short_read_moved_back_to_latest_known_period(stub, run_info):
    expect(stub, "/aws/lambda/b-req", at(2), at(3), [("s1", "2026-11-29 10:02:00.000")])
    expect(stub, "/aws/lambda/b-runner", at(2), at(3), [])
    info = LambdaLogStreamsScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, at(5), at(5))
    assert info.samples == [CountSample(at(3), "request_handler", "running", 1), CountSample(at(3), "agent_runner", "running", 0)]


def test_two_minute_period_bins_in_minutes(stub, run_info):
    # now 10:05:30 - 120 s floored to the 2-minute grid: 10:02; read moved back to [10:00, 10:02)
    expect(stub, "/aws/lambda/b-req", at(0), at(2), [("s1", "2026-11-29 10:00:00.000")], bin_="2m")
    expect(stub, "/aws/lambda/b-runner", at(0), at(2), [], bin_="2m")
    info = LambdaLogStreamsScalingInfoFetcher(FakeClients(stub.client), period_s=120).fetch(run_info, DEPLOYMENT, at(0), at(5))
    assert info.samples == [CountSample(at(2), "request_handler", "running", 1), CountSample(at(2), "agent_runner", "running", 0)]


def test_bin_off_the_grid_raises_instead_of_reading_as_zero(stub, run_info):
    # a 2-minute bin starting at an odd minute (10:01) matches no period start of the epoch grid
    expect(stub, "/aws/lambda/b-req", at(0), at(2), [("s1", "2026-11-29 10:01:00.000")], bin_="2m")
    with pytest.raises(RuntimeError, match="off the 120 s grid"):
        LambdaLogStreamsScalingInfoFetcher(FakeClients(stub.client), period_s=120).fetch(run_info, DEPLOYMENT, at(0), at(5))


@pytest.mark.parametrize("period_s", [30, 90, 3660])
def test_period_not_whole_minutes_up_to_an_hour_refused(period_s):
    with pytest.raises(ValueError, match="period_s"):
        LambdaLogStreamsScalingInfoFetcher(FakeClients(None), period_s=period_s)


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = LambdaLogStreamsScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, at(5))
    assert info == ScalingInfo() and clients.calls == []


def test_name():
    assert LambdaLogStreamsScalingInfoFetcher(FakeClients(None)).name == "aws.lambda_log_streams"
