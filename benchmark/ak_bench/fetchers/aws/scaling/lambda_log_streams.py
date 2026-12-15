from collections import Counter
from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.periods import DelayedPeriods
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class LambdaLogStreamsScalingInfoFetcher(ScalingInfoFetcher):
    """One `running` count per tier per period: the log streams (one per execution environment) with a REPORT line in it."""

    name = "aws.lambda_log_streams"
    count_types = frozenset({"running"})

    def __init__(self, clients: AwsClients, period_s: int = 60, log_delay_s: float = 120, **kwargs):
        # bin() caps a seconds value at 60 (bin(300s) runs as 60 s), so the bin is written in minutes, which cap at 60
        if period_s < 60 or period_s > 3600 or period_s % 60:
            raise ValueError(f"period_s must be whole minutes from 60 to 3600, got {period_s}")
        super().__init__(**kwargs)
        self.clients = clients
        self.period_s = period_s
        self.log_delay_s = log_delay_s

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        if not deployment.resources:
            return ScalingInfo()
        periods = DelayedPeriods(self.period_s, self.log_delay_s)
        read_start, known_until = periods.window(start, end, self._now())
        period_starts = periods.starts(read_start, known_until)
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        # How "running" is counted, per period (bin):
        # - each execution environment writes to its own log stream, and writes a REPORT line when an invocation ends;
        # - the query takes the REPORT lines of each period and groups them by log stream, so a stream that finished
        #   several invocations in one period still gives one row (stream A, B, A, C, A -> rows A, B, C);
        # - the code below counts the rows of each period: that is the number of environments running in it.
        # A busy environment writes nothing until its invocation ends, so the period is whole minutes, never seconds.
        query = f'filter @type = "REPORT" | stats count(*) as n by @logStream, bin({self.period_s // 60}m) as period'
        samples = []
        for tier in deployment.resources:
            log_group = deployment.logs[tier]
            rows = insights.query([log_group], query, read_start, known_until, align_s=self.period_s)

            # One row per (log stream, period), so the rows of a period = the environments running in it
            running_in_period: Counter[datetime] = Counter()
            for row in rows:
                running_in_period[LogsInsights.parse_time(row["period"])] += 1

            # bin() alignment isn't documented: a bin off the epoch grid would match no period below and read as 0
            # running, silently, so the read fails instead
            off_grid = sorted(period for period in running_in_period if period not in period_starts)
            if off_grid:
                raise RuntimeError(f"bin() values {[t.isoformat() for t in off_grid]} of {log_group} are off the {self.period_s} s grid")

            for period_start in period_starts:
                period_end = period_start + timedelta(seconds=self.period_s)  # a period's count is known once it ends
                samples.append(CountSample(ts=period_end, tier=tier, count_type="running", value=running_in_period[period_start]))
        return ScalingInfo(samples)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
