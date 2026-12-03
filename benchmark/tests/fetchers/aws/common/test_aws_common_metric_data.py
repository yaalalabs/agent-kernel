from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import offline_client

from ak_bench.fetchers.aws.common.cloudwatch_metrics import MetricData, MetricQuery

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
M1 = T0 + timedelta(minutes=1)
QUERIES = [MetricQuery(f"m{i}", "AWS/Lambda", "ConcurrentExecutions", {"FunctionName": fn}, "Maximum") for i, fn in enumerate(["req", "runner"])]


def request(next_token=None):
    params = {
        "MetricDataQueries": [
            {
                "Id": q.id,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/Lambda",
                        "MetricName": "ConcurrentExecutions",
                        "Dimensions": [{"Name": "FunctionName", "Value": q.dimensions["FunctionName"]}],
                    },
                    "Period": 60,
                    "Stat": "Maximum",
                },
            }
            for q in QUERIES
        ],
        "StartTime": T0,
        "EndTime": T0 + timedelta(minutes=2),
        "ScanBy": "TimestampAscending",
    }
    return params | ({"NextToken": next_token} if next_token else {})


def test_one_call_for_all_queries_following_next_token():
    client = offline_client("cloudwatch")
    with Stubber(client) as stub:
        stub.add_response(
            "get_metric_data",
            {
                "MetricDataResults": [{"Id": "m0", "Timestamps": [T0], "Values": [3.0]}, {"Id": "m1", "Timestamps": [], "Values": []}],
                "NextToken": "page2",
            },
            request(),
        )
        stub.add_response("get_metric_data", {"MetricDataResults": [{"Id": "m0", "Timestamps": [M1], "Values": [5.0]}]}, request("page2"))

        values = MetricData(client).get(QUERIES, T0, T0 + timedelta(minutes=2), 60)

        stub.assert_no_pending_responses()
    assert values == {"m0": {T0: 3.0, M1: 5.0}, "m1": {}}


@pytest.mark.parametrize("status", ["Forbidden", "InternalError"])
def test_failed_query_raises(status):
    client = offline_client("cloudwatch")
    with Stubber(client) as stub:
        stub.add_response("get_metric_data", {"MetricDataResults": [{"Id": "m0", "Timestamps": [], "Values": [], "StatusCode": status}]}, request())
        with pytest.raises(RuntimeError, match=f"m0 returned {status}"):
            MetricData(client).get(QUERIES, T0, T0 + timedelta(minutes=2), 60)
