from datetime import UTC, datetime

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
        lo, hi, bin_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000), self.bin_s * 1000
        # The extension writes an invocation's event when its environment is next invoked or shut down (minutes later),
        # so @timestamp is the write time: events are picked and binned by the invocation start `_aws.Timestamp` instead
        query = (
            f"filter `_aws.Timestamp` >= {lo} and `_aws.Timestamp` < {hi} | filter function_name in [{names}] "
            f"| fields floor(`_aws.Timestamp` / {bin_ms}) * {bin_ms} as period "
            f"| stats max(used_memory_max) as used_max, avg(used_memory_max) as used_avg, "
            f"max(memory_utilization) as pct_max, avg(memory_utilization) as pct_avg by {group_by}, period"
        )
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        try:
            # shortcut: a range split at the row limit cuts by @timestamp, so one bin could come back as two partial rows;
            # only at 10,000 (stream, bin) rows per fetch, upgrade if a run gets near that
            rows = insights.query([self.LOG_GROUP], query, start, max(end, self._now()))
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
            period = datetime.fromtimestamp(float(row["period"]) / 1000, UTC)
            # used_memory_max is already MB, memory_utilization already %: recorded as given
            mem_mb = (float(row["used_max"]), float(row["used_avg"]))
            mem_pct = (float(row["pct_max"]), float(row["pct_avg"]))
            usage.samples += self.row_samples(period, tier, worker, mem_mb, mem_pct)
        return usage

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
