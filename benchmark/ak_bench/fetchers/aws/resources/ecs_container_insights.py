from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage, ResourceUsageFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class EcsContainerInsightsResourceFetcher(ResourceUsageFetcher):
    """CPU and memory of every task per minute, from the Container Insights performance log events (Type = "Task")."""

    name = "aws.ecs_container_insights"
    metrics = frozenset({("cpu_pct", "value"), ("mem_pct", "value"), ("mem_mb", "value")})
    LOG_GROUP = "/aws/ecs/containerinsights/{cluster}/performance"
    PERIOD_S = 60
    # Timestamp is taken as the start of the minute the event covers; R5 checks it and sets 0 if it is the end
    TIMESTAMP_TO_END_S = 60
    # Events are written about once a minute; searching this long past the step's end finds the last minute's
    WRITE_DELAY_S = 300
    MIB_TO_MB = 1024**2 / 10**6  # AWS gives memory in MiB; mem_mb is MB on every host

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients
        self.period_s = self.PERIOD_S

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ResourceUsage:
        """One sample per task, minute and metric for the tasks of the deployment's families whose Timestamp is in the step."""
        if not deployment.resources:
            return ResourceUsage()
        families = {res["task_family"]: tier for tier, res in deployment.resources.items()}
        groups = sorted({self.LOG_GROUP.format(cluster=res["cluster"]) for res in deployment.resources.values()})
        names = ", ".join(f'"{family}"' for family in sorted(families))
        query = (
            f'filter Type = "Task" | filter TaskDefinitionFamily in [{names}] '
            "| fields TaskId, TaskDefinitionFamily, CpuUtilized, CpuReserved, MemoryUtilized, MemoryReserved, Timestamp"
        )
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        # a missing log group (ResourceNotFoundException) is left to raise: the harness logs it and the run carries on
        rows = insights.query(groups, query, start, end + timedelta(seconds=self.WRITE_DELAY_S))
        usage = ResourceUsage()
        for row in rows:
            tier = families.get(row["TaskDefinitionFamily"])
            if tier is None:
                continue
            # the step range is applied here: a Logs Insights comparison on a string-typed field could match nothing
            t = datetime.fromtimestamp(float(row["Timestamp"]) / 1000, UTC)
            if not start <= t < end:
                continue
            ts, worker = t + timedelta(seconds=self.TIMESTAMP_TO_END_S), row["TaskId"]
            cpu, cpu_reserved = float(row["CpuUtilized"]), float(row["CpuReserved"])
            mem, mem_reserved = float(row["MemoryUtilized"]), float(row["MemoryReserved"])
            if cpu_reserved > 0:
                usage.samples.append(ResourceSample(ts, tier, worker, "cpu_pct", "value", cpu / cpu_reserved * 100))
            if mem_reserved > 0:
                usage.samples.append(ResourceSample(ts, tier, worker, "mem_pct", "value", mem / mem_reserved * 100))
            usage.samples.append(ResourceSample(ts, tier, worker, "mem_mb", "value", mem * self.MIB_TO_MB))
        return usage
