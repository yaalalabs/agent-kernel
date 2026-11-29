from datetime import datetime

from botocore.exceptions import ClientError

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.aws.resources.memory_bins import MemoryBinsResourceFetcher
from ak_bench.fetchers.core.resources import ResourceUsage
from ak_bench.hosts.host import Deployment, RunInfo


class LambdaInsightsResourceFetcher(MemoryBinsResourceFetcher):
    """Memory per bin from the Lambda Insights performance events (one per invocation) in AWS's shared log group."""

    name = "aws.lambda_insights"
    LOG_GROUP = "/aws/lambda-insights"

    def __init__(self, clients: AwsClients, bin_s: int = 60, per_log_stream: bool = True, **kwargs):
        super().__init__(clients, bin_s, **kwargs)
        self.per_log_stream = per_log_stream

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ResourceUsage:
        if not deployment.resources:
            return ResourceUsage()
        tiers = {res["function"]: tier for tier, res in deployment.resources.items()}
        names = ", ".join(f'"{function}"' for function in tiers)
        group_by = "function_name, @logStream" if self.per_log_stream else "function_name"
        query = (
            f"filter function_name in [{names}] | stats max(used_memory_max) as used_max, avg(used_memory_max) as used_avg, "
            f"max(memory_utilization) as pct_max, avg(memory_utilization) as pct_avg by {group_by}, {self.bin_clause}"
        )
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        try:
            rows = insights.query([self.LOG_GROUP], query, start, end, align_s=self.bin_s)
        except ClientError as error:
            # the extension creates the log group on first use: an account that never ran it has no events, not a failure
            if error.response["Error"]["Code"] == "ResourceNotFoundException":
                return ResourceUsage()
            raise
        usage = ResourceUsage()
        for row in rows:
            tier = tiers.get(row.get("function_name", ""))
            if tier is None:
                continue
            worker = row["@logStream"] if self.per_log_stream else None
            # used_memory_max is already MB, memory_utilization already %: recorded as given
            mem_mb = (float(row["used_max"]), float(row["used_avg"]))
            mem_pct = (float(row["pct_max"]), float(row["pct_avg"]))
            usage.samples += self.row_samples(row, tier, worker, mem_mb, mem_pct)
        return usage
