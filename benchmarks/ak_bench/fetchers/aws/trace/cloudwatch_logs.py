from datetime import datetime

from agentkernel.core import TraceLine

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.trace import TraceCollector, TraceInfo
from ak_bench.hosts.host import Deployment, RunInfo


class CloudWatchLogsTraceCollector(TraceCollector):
    """AK TRACE lines from every deployment log group, read with one Logs Insights query over [start, end)."""

    name = "aws.cloudwatch_logs"
    QUERY = 'fields @message | filter @message like "- TRACE - ["'  # `like "..."` is a case-sensitive substring match

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> TraceInfo:
        info = TraceInfo()
        if not deployment.logs:
            return info
        # no align_s: a non-stats query, so recordsMatched is exact and a split may fall on any second
        rows = LogsInsights(self.clients.get("logs", deployment.settings["region"])).query(
            sorted(set(deployment.logs.values())), self.QUERY, start, end
        )
        for row in rows:
            line = TraceLine.parse(row.get("@message", ""))
            if line is None:
                continue
            # the line's own timestamp (app clock), not @timestamp; a redelivered message repeats a stage, keep the earliest
            stages = info.stages.setdefault(line.request_id, {})
            stages[line.stage] = min(stages.get(line.stage, line.timestamp), line.timestamp)
        return info
