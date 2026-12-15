from collections import defaultdict
from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.cost import CostFetcher, CostInfo, CostItem
from ak_bench.hosts.host import Deployment, RunInfo


class CostExplorerCostFetcher(CostFetcher):
    """Billed cost of one deployment per UTC day x service, from Cost Explorer, by the ak-bench-run-id tag."""

    name = "aws.cost_explorer"
    TAG = "ak-bench-run-id"
    METRIC = "UnblendedCost"
    REGION = "us-east-1"  # Cost Explorer's one endpoint
    EXCLUDED_SERVICE = "AmazonCloudWatch"  # Logs Insights query charge: the benchmark measuring, not AK running
    EXCLUDED_USAGE = "DataScanned-Bytes"  # Timestream bills a usage type with the same suffix, so the service is checked too

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> CostInfo:
        # reads nothing from `deployment`: a deployment stopped before deployment.json still gets its bill
        ce = self.clients.get("ce", self.REGION)
        request = {
            # End is exclusive in Cost Explorer: + 1 day keeps the teardown day
            "TimePeriod": {"Start": start.astimezone(UTC).date().isoformat(), "End": (end.astimezone(UTC).date() + timedelta(days=1)).isoformat()},
            "Granularity": "DAILY",
            "Metrics": [self.METRIC],
            "Filter": {"Tags": {"Key": self.TAG, "Values": [run.deployment_id], "MatchOptions": ["EQUALS"]}},
            # usage type only to drop the Logs Insights charge: its region prefix (USE1-, USE2-, Global-) rules out a Not filter
            "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
        }
        usd: dict[tuple[str, str, str], float] = defaultdict(float)
        while True:
            page = ce.get_cost_and_usage(**request)
            for entry in page["ResultsByTime"]:
                for group in entry["Groups"]:
                    service, usage_type = group["Keys"]
                    if service == self.EXCLUDED_SERVICE and usage_type.endswith(self.EXCLUDED_USAGE):
                        continue
                    # pages split by group, so one day can come back on several pages: summed before the rows are made
                    usd[(entry["TimePeriod"]["Start"], entry["TimePeriod"]["End"], service)] += float(group["Metrics"][self.METRIC]["Amount"])
            if not page.get("NextPageToken"):
                break
            request["NextPageToken"] = page["NextPageToken"]
        return CostInfo([CostItem(self._day(s), self._day(e), service, amount, self.METRIC) for (s, e, service), amount in usd.items()])

    @staticmethod
    def _day(value: str) -> datetime:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
