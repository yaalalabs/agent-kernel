from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_metrics import MetricData, MetricQuery
from ak_bench.fetchers.aws.common.periods import DelayedPeriods
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class CloudWatchMetricScalingInfoFetcher(ScalingInfoFetcher):
    """One `running` count per tier per period: the Maximum of a CloudWatch metric with one dimension set to the tier's function."""

    count_types = frozenset({"running"})

    def __init__(self, clients: AwsClients, namespace: str, metric: str, dimension: str, period_s: int = 60, metric_delay_s: float = 120, **kwargs):
        super().__init__(**kwargs)
        self.name = f"aws.cloudwatch_metric.{metric}"
        self.clients = clients
        self.namespace = namespace
        self.metric = metric
        self.dimension = dimension
        self.period_s = period_s
        self.metric_delay_s = metric_delay_s

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        if not deployment.resources:
            return ScalingInfo()
        periods = DelayedPeriods(self.period_s, self.metric_delay_s)
        read_start, known_until = periods.window(start, end, self._now())
        period_starts = periods.starts(read_start, known_until)

        # One metric query per tier, e.g. ConcurrentExecutions where FunctionName = the tier's Lambda function
        query_of_tier: dict[str, MetricQuery] = {}
        for index, (tier, resource) in enumerate(deployment.resources.items()):
            query_of_tier[tier] = MetricQuery(
                id=f"m{index}",  # GetMetricData needs a unique id per query, starting with a lowercase letter
                namespace=self.namespace,
                metric=self.metric,
                dimensions={self.dimension: resource["function"]},
                stat="Maximum",  # the highest value in each period, as AWS advises for ConcurrentExecutions
            )

        # All tiers in one call: {query id: {period start: value}}
        cloudwatch = self.clients.get("cloudwatch", deployment.settings["region"])
        values_of_query = MetricData(cloudwatch).get(list(query_of_tier.values()), read_start, known_until, self.period_s)

        samples = []
        for tier, query in query_of_tier.items():
            values = values_of_query[query.id]
            # Datapoints are expected at period starts on this grid (not documented by AWS). One elsewhere would match
            # no period below and read as 0 running, silently, so the read fails instead.
            off_grid = sorted(timestamp for timestamp in values if timestamp not in period_starts)
            if off_grid:
                raise RuntimeError(f"{self.name} datapoints at {[t.isoformat() for t in off_grid]} are off the {self.period_s} s grid")
            for period_start in period_starts:
                # An idle period has no datapoint (ConcurrentExecutions isn't published then), so it counts as 0
                running = int(values.get(period_start, 0))
                period_end = period_start + timedelta(seconds=self.period_s)  # a period's value is known once it ends
                samples.append(CountSample(ts=period_end, tier=tier, count_type="running", value=running))
        return ScalingInfo(samples)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
