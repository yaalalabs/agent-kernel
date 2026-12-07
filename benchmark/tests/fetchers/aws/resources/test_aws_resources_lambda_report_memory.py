import csv
from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.resources.lambda_report_memory import LambdaReportMemoryResourceFetcher
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(minutes=3)
RESOURCES = {"request_handler": {"function": "b-req"}, "runner": {"function": "b-runner"}}
LOGS = {"request_handler": "/aws/lambda/b-req", "runner": "/aws/lambda/b-runner"}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, LOGS, {"region": "eu-west-1"})


@pytest.fixture
def stub():
    with Stubber(offline_client("logs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, group, rows, bin_="1m", start=T0, end=END, matched=None):
    query = (
        'filter @type = "REPORT" | stats max(@maxMemoryUsed) as used_max, avg(@maxMemoryUsed) as used_avg, '
        f"max(@memorySize) as size by @logStream, bin({bin_}) as period"
    )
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
    results = [[{"field": k, "value": v} for k, v in row.items()] for row in rows]
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": results, "statistics": {"recordsMatched": float(matched or len(results))}},
        {"queryId": group, "maxItems": LogsInsights.ROW_LIMIT},
    )


def row(stream, period, used_max, used_avg, size):
    return {"@logStream": stream, "period": period, "used_max": used_max, "used_avg": used_avg, "size": size}


def test_report_values_to_mb_and_pct_at_bin_end_per_log_stream(stub, run_info):
    # Logs Insights gives the REPORT line's "128 MB" / "64 MB" as 128000000 / 64000000
    expect(stub, "/aws/lambda/b-req", [row("s1", "2026-11-29 10:01:00.000", "64000000", "32000000", "128000000")])
    expect(stub, "/aws/lambda/b-runner", [])
    clients = FakeClients(stub.client)
    usage = LambdaReportMemoryResourceFetcher(clients).fetch(run_info, DEPLOYMENT, T0, END)
    ts = T0 + timedelta(minutes=2)
    assert usage.samples == [
        ResourceSample(ts, "request_handler", "s1", "mem_mb", "max", 64.0),
        ResourceSample(ts, "request_handler", "s1", "mem_mb", "avg", 32.0),
        ResourceSample(ts, "request_handler", "s1", "mem_pct", "max", 50.0),
        ResourceSample(ts, "request_handler", "s1", "mem_pct", "avg", 25.0),
    ]
    assert clients.calls == [("logs", "eu-west-1")]


def test_two_minute_bin_written_in_minutes_and_ts_at_its_end(stub, run_info):
    expect(stub, "/aws/lambda/b-req", [row("s1", "2026-11-29 10:00:00.000", "1000000", "1000000", "100000000")], bin_="2m")
    expect(stub, "/aws/lambda/b-runner", [], bin_="2m")
    usage = LambdaReportMemoryResourceFetcher(FakeClients(stub.client), bin_s=120).fetch(run_info, DEPLOYMENT, T0, END)
    assert {s.ts for s in usage.samples} == {T0 + timedelta(minutes=2)}


def test_cut_off_result_split_on_the_bin_grid(stub, run_info, monkeypatch):
    # midpoint of [10:00, 10:03) is 10:01:30; aligned to the 60 s bin the split is 10:01, so no bin is read in two halves
    monkeypatch.setattr(LogsInsights, "ROW_LIMIT", 2)
    full = [row("s1", "2026-11-29 10:00:00.000", "1000000", "1000000", "100000000")] * 2
    expect(stub, "/aws/lambda/b-req", full, matched=3)
    expect(stub, "/aws/lambda/b-req", full[:1], end=T0 + timedelta(minutes=1))
    expect(stub, "/aws/lambda/b-req", [row("s1", "2026-11-29 10:02:00.000", "1000000", "1000000", "100000000")], start=T0 + timedelta(minutes=1))
    expect(stub, "/aws/lambda/b-runner", [])
    usage = LambdaReportMemoryResourceFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)
    assert sorted({s.ts for s in usage.samples}) == [T0 + timedelta(minutes=1), T0 + timedelta(minutes=3)]


def test_fetch_and_store_writes_resource_usage_csv(stub, run_info, tmp_path):
    expect(stub, "/aws/lambda/b-req", [])
    expect(stub, "/aws/lambda/b-runner", [row("s9", "2026-11-29 10:00:00.000", "256000000", "128000000", "512000000")])
    LambdaReportMemoryResourceFetcher(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    with (tmp_path / "resource-usage.aws.lambda_report_memory.csv").open(newline="") as f:
        data = list(csv.DictReader(f))
    assert [(r["tier"], r["worker"], r["metric"], r["stat"], r["value"], r["fetcher"]) for r in data] == [
        ("runner", "s9", "mem_mb", "max", "256.0", "aws.lambda_report_memory"),
        ("runner", "s9", "mem_mb", "avg", "128.0", "aws.lambda_report_memory"),
        ("runner", "s9", "mem_pct", "max", "50.0", "aws.lambda_report_memory"),
        ("runner", "s9", "mem_pct", "avg", "25.0", "aws.lambda_report_memory"),
    ]


@pytest.mark.parametrize("bin_s", [30, 90, 3660])
def test_bin_not_whole_minutes_up_to_an_hour_refused(bin_s):
    with pytest.raises(ValueError, match="bin_s"):
        LambdaReportMemoryResourceFetcher(FakeClients(None), bin_s=bin_s)


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    usage = LambdaReportMemoryResourceFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert usage == ResourceUsage() and clients.calls == []


def test_name_and_memory_metrics_only():
    fetcher = LambdaReportMemoryResourceFetcher(FakeClients(None))
    assert fetcher.name == "aws.lambda_report_memory"
    assert fetcher.metrics == {("mem_mb", "max"), ("mem_mb", "avg"), ("mem_pct", "max"), ("mem_pct", "avg")}
