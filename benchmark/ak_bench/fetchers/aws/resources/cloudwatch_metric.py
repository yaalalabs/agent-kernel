from datetime import UTC, datetime, timedelta
from typing import ClassVar

from ak_bench.fetchers.aws.common.cloudwatch_metrics import MetricData, MetricQuery
from ak_bench.fetchers.aws.common.periods import DelayedPeriods
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage, ResourceUsageFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class CloudWatchMetricResourceFetcher(ResourceUsageFetcher):
    """min / avg / max per period of CloudWatch metrics per tier; worker = None (the metric is per service)."""

    STATS: ClassVar[dict[str, str]] = {"Minimum": "min", "Average": "avg", "Maximum": "max"}

    def __init__(
        self,
        clients: AwsClients,
        name: str,
        namespace: str,
        metrics: dict[str, str],  # CloudWatch metric name -> the resource-usage metric (cpu_pct / mem_pct)
        dimensions: dict[str, str],  # CloudWatch dimension name -> the key of deployment.resources[tier] holding its value
        period_s: int = 60,
        metric_delay_s: float = 120,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.name = name
        self.clients = clients
        self.namespace = namespace
        self.metric_names = metrics
        self.dimensions = dimensions
        self.period_s = period_s  # each sample describes the period before its ts
        self.metric_delay_s = metric_delay_s
        self.metrics = frozenset((m, s) for m in metrics.values() for s in self.STATS.values())

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ResourceUsage:
        """Every known period of [start, end) in one GetMetricData call; minutes newer than metric_delay_s are not read."""
        if not deployment.resources:
            return ResourceUsage()
        read_start, known_until = DelayedPeriods(self.period_s, self.metric_delay_s).window(start, end, self._now())
        # {query id: (tier, resource-usage metric, stat)}, one query per (tier, metric, statistic)
        keys: dict[str, tuple[str, str, str]] = {}
        queries = []
        for t, (tier, resource) in enumerate(deployment.resources.items()):
            dimensions = {dim: resource[key] for dim, key in self.dimensions.items()}
            for m, (metric, usage_metric) in enumerate(self.metric_names.items()):
                for s, (stat, usage_stat) in enumerate(self.STATS.items()):
                    query_id = f"m{t}_{m}_{s}"  # GetMetricData ids must be unique and start with a lowercase letter
                    keys[query_id] = (tier, usage_metric, usage_stat)
                    queries.append(MetricQuery(query_id, self.namespace, metric, dimensions, stat))
        cloudwatch = self.clients.get("cloudwatch", deployment.settings["region"])
        values = MetricData(cloudwatch).get(queries, read_start, known_until, self.period_s)
        period = timedelta(seconds=self.period_s)
        # a missing minute (e.g. AWS/ECS publishes nothing while a service has no running task) gives no sample
        return ResourceUsage(
            [
                ResourceSample(t + period, tier, None, metric, stat, v)
                for query_id, (tier, metric, stat) in keys.items()
                for t, v in values[query_id].items()
            ]
        )

    @staticmethod
    def _now() -> datetime:
        """The clock; tests patch it."""
        return datetime.now(UTC)
