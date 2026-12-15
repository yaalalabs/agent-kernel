from datetime import UTC, datetime

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.cost.cost_explorer import CostExplorerCostFetcher
from ak_bench.hosts.host import Deployment

# A deployment up across UTC midnight: both days are read, End is the day after teardown (exclusive)
START = datetime(2026, 11, 29, 23, 30, tzinfo=UTC)
END = datetime(2026, 11, 30, 0, 30, tzinfo=UTC)
DEPLOYMENT = Deployment("wss://x", {"runner": {"function": "f"}}, {}, {}, {"region": "us-east-2"})
DAY1, DAY2, DAY3 = "2026-11-29", "2026-11-30", "2026-12-01"


@pytest.fixture
def stub():
    with Stubber(offline_client("ce")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def request(run_info, token=None):
    params = {
        "TimePeriod": {"Start": DAY1, "End": DAY3},
        "Granularity": "DAILY",
        "Metrics": ["UnblendedCost"],
        "Filter": {"Tags": {"Key": "ak-bench-run-id", "Values": [run_info.deployment_id], "MatchOptions": ["EQUALS"]}},
        "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
    }
    return params | ({"NextPageToken": token} if token else {})


def day(start, end, *groups):
    return {
        "TimePeriod": {"Start": start, "End": end},
        "Groups": [{"Keys": [s, u], "Metrics": {"UnblendedCost": {"Amount": a, "Unit": "USD"}}} for s, u, a in groups],
    }


def expect(stub, run_info, days, token=None, next_token=None):
    stub.add_response("get_cost_and_usage", {"ResultsByTime": days} | ({"NextPageToken": next_token} if next_token else {}), request(run_info, token))


def rows(info):
    return sorted((i.period_start, i.period_end, i.service, round(i.usd, 6), i.metric) for i in info.items)


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def test_one_row_per_day_and_service_usage_types_summed(stub, run_info):
    expect(
        stub,
        run_info,
        [
            day(
                DAY1,
                DAY2,
                ("AWS Lambda", "USE2-Request", "0.25"),
                ("AWS Lambda", "USE2-Lambda-GB-Second", "1.5"),
                ("Amazon Simple Queue Service", "USE2-Requests-FIFO-Tier1", "0"),
            ),
            day(DAY2, DAY3, ("AWS Lambda", "USE2-Request", "0.5")),
        ],
    )
    clients = FakeClients(stub.client)
    info = CostExplorerCostFetcher(clients).fetch(run_info, DEPLOYMENT, START, END)
    assert rows(info) == [
        (at(DAY1), at(DAY2), "AWS Lambda", 1.75, "UnblendedCost"),
        (at(DAY1), at(DAY2), "Amazon Simple Queue Service", 0.0, "UnblendedCost"),  # zero amounts kept
        (at(DAY2), at(DAY3), "AWS Lambda", 0.5, "UnblendedCost"),
    ]
    assert clients.calls == [("ce", "us-east-1")]


def test_every_page_read_and_a_day_split_over_pages_summed(stub, run_info):
    expect(stub, run_info, [day(DAY1, DAY2, ("AWS Lambda", "USE2-Request", "1"))], next_token="p2")
    expect(stub, run_info, [day(DAY1, DAY2, ("AWS Lambda", "USE2-Lambda-GB-Second", "2"))], token="p2")
    info = CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, START, END)
    assert rows(info) == [(at(DAY1), at(DAY2), "AWS Lambda", 3.0, "UnblendedCost")]


def test_logs_insights_query_charges_dropped(stub, run_info):
    expect(
        stub,
        run_info,
        [
            day(
                DAY1,
                DAY2,
                ("AmazonCloudWatch", "USE2-DataScanned-Bytes", "4"),
                ("AmazonCloudWatch", "DataScanned-Bytes", "5"),
                ("AmazonCloudWatch", "Global-DataScanned-Bytes", "6"),
                ("AmazonCloudWatch", "USE1-Omni-DataScanned-Bytes", "7"),
                ("AmazonCloudWatch", "USE2-DataProcessing-Bytes", "0.75"),
            )
        ],
    )
    info = CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, START, END)
    assert rows(info) == [(at(DAY1), at(DAY2), "AmazonCloudWatch", 0.75, "UnblendedCost")]


def test_another_services_data_scanned_charge_kept(stub, run_info):
    expect(stub, run_info, [day(DAY1, DAY2, ("Amazon Timestream", "USE2-DataScanned-Bytes", "2"))])
    info = CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, START, END)
    assert rows(info) == [(at(DAY1), at(DAY2), "Amazon Timestream", 2.0, "UnblendedCost")]


def test_empty_deployment_gives_the_same_request(stub, run_info):
    expect(stub, run_info, [day(DAY1, DAY2), day(DAY2, DAY3)])  # days with no groups give no rows
    info = CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, Deployment("", {}, {}, {}, {}), START, END)
    assert info.items == []


def test_client_error_raises(stub, run_info):
    stub.add_client_error("get_cost_and_usage", "DataUnavailableException", expected_params=request(run_info))
    with pytest.raises(ClientError):
        CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, START, END)


def test_wrong_amount_raises_value_error(stub, run_info):
    expect(stub, run_info, [day(DAY1, DAY2, ("AWS Lambda", "USE2-Request", "n/a"))])
    with pytest.raises(ValueError):
        CostExplorerCostFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, START, END)


def test_constructing_makes_no_client():
    clients = FakeClients(None)
    CostExplorerCostFetcher(clients)
    assert clients.calls == []


def test_fetch_and_store_writes_cost_csv(stub, run_info, tmp_path):
    expect(stub, run_info, [day(DAY1, DAY2, ("AWS Lambda", "USE2-Request", "0.25"))])
    CostExplorerCostFetcher(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, START, END, tmp_path)
    lines = (tmp_path / "cost.aws.cost_explorer.csv").read_text().splitlines()
    assert lines[0] == "period_start,period_end,service,usd,metric,fetcher"
    assert len(lines) == 2 and lines[1].endswith(",AWS Lambda,0.25,UnblendedCost,aws.cost_explorer")
