from datetime import datetime

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.resources.memory_bins import MemoryBinsResourceFetcher
from ak_bench.fetchers.core.resources import ResourceUsage
from ak_bench.hosts.host import Deployment, RunInfo


class LambdaReportMemoryResourceFetcher(MemoryBinsResourceFetcher):
    """Memory per execution environment (log stream) per bin, from the REPORT line Lambda writes after every invocation."""

    name = "aws.lambda_report_memory"

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ResourceUsage:
        if not deployment.resources:
            return ResourceUsage()
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        query = (
            'filter @type = "REPORT" | stats max(@maxMemoryUsed) as used_max, avg(@maxMemoryUsed) as used_avg, '
            f"max(@memorySize) as size by @logStream, {self.bin_clause}"
        )
        usage = ResourceUsage()
        for tier in deployment.resources:
            for row in insights.query([deployment.logs[tier]], query, start, end, align_s=self.bin_s):
                used_max, used_avg, size = float(row["used_max"]), float(row["used_avg"]), float(row["size"])
                # Logs Insights turns the REPORT line's "128 MB" into 128000000, so ÷ 10^6 gives Lambda's MB back (÷ 1024² would read 122)
                mem_mb = (used_max / 1e6, used_avg / 1e6)
                mem_pct = (used_max / size * 100, used_avg / size * 100)
                usage.samples += self.row_samples(LogsInsights.parse_time(row["period"]), tier, row["@logStream"], mem_mb, mem_pct)
        return usage
