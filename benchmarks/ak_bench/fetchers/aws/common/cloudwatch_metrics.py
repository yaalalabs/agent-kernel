from dataclasses import dataclass
from datetime import datetime

from botocore.client import BaseClient


@dataclass(frozen=True)
class MetricQuery:
    id: str  # GetMetricData Id: [a-z][a-zA-Z0-9_]*
    namespace: str
    metric: str
    dimensions: dict[str, str]
    stat: str


class MetricData:
    """All queries in one GetMetricData call, following NextToken."""

    def __init__(self, client: BaseClient):
        self.client = client

    def get(self, queries: list[MetricQuery], start: datetime, end: datetime, period_s: int) -> dict[str, dict[datetime, float]]:
        """{query id: {period start (UTC): value}}; a query with no datapoints maps to {}."""
        values: dict[str, dict[datetime, float]] = {q.id: {} for q in queries}
        request = {
            "MetricDataQueries": [
                {
                    "Id": q.id,
                    "MetricStat": {
                        "Metric": {
                            "Namespace": q.namespace,
                            "MetricName": q.metric,
                            "Dimensions": [{"Name": k, "Value": v} for k, v in q.dimensions.items()],
                        },
                        "Period": period_s,
                        "Stat": q.stat,
                    },
                }
                for q in queries
            ],
            "StartTime": start,
            "EndTime": end,
            "ScanBy": "TimestampAscending",
        }
        while True:
            response = self.client.get_metric_data(**request)
            for result in response["MetricDataResults"]:
                # a failed query must raise, not read as missing datapoints (which a fetcher turns into zeros)
                if result.get("StatusCode") in ("Forbidden", "InternalError"):
                    raise RuntimeError(f"GetMetricData query {result['Id']} returned {result['StatusCode']}: {result.get('Messages')}")
                values[result["Id"]].update(zip(result["Timestamps"], result["Values"], strict=True))
            if not response.get("NextToken"):
                return values
            request["NextToken"] = response["NextToken"]
