from datetime import datetime

from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class EcsApiScalingInfoFetcher(ScalingInfoFetcher):
    """Desired and running task count of each tier's ECS service now, from DescribeServices (no history)."""

    name = "aws.ecs_api"
    count_types = frozenset({"desired", "running"})
    MAX_SERVICES = 10  # DescribeServices takes at most 10 services per call

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        """Each tier's desired and running count, read now and stamped at `end` (the harness passes the read time)."""
        if not deployment.resources:
            return ScalingInfo()
        tier_of: dict[str, dict[str, str]] = {}  # {cluster: {service: tier}}
        for tier, resource in deployment.resources.items():
            tier_of.setdefault(resource["cluster"], {})[resource["service"]] = tier
        ecs = self.clients.get("ecs", deployment.settings["region"])
        samples = []
        for cluster, services in tier_of.items():
            # shortcut: no splitting, as a deployment has two services; split the call if a host ever has more than 10
            if len(services) > self.MAX_SERVICES:
                raise ValueError(f"{self.name}: cluster {cluster} has {len(services)} services, more than the {self.MAX_SERVICES} one call takes")
            reply = ecs.describe_services(cluster=cluster, services=sorted(services))
            answered = {s["serviceName"]: s for s in reply["services"]}
            # a failure's arn is the service's ARN, whose last part is the name the request used
            reasons = {f.get("arn", "").rsplit("/", 1)[-1]: f.get("reason") for f in reply.get("failures", [])}
            for service, tier in services.items():
                found = answered.get(service)
                # a deleted service is still answered for a while, as DRAINING then INACTIVE, with stale counts
                if found is None or found["status"] != "ACTIVE":
                    reason = reasons.get(service) or (f"status {found['status']}" if found else "not returned")
                    raise RuntimeError(f"{self.name}: service {service} of tier {tier}: {reason}")
                samples.append(CountSample(end, tier, "desired", found["desiredCount"]))
                samples.append(CountSample(end, tier, "running", found["runningCount"]))
        return ScalingInfo(samples)

    def is_settled(self, now: ScalingInfo, start: ScalingInfo | None) -> bool:
        """Back at the start count, and each tier's desired equals its running: a late scale-out raises desired while running still holds."""
        desired = {s.tier: s.value for s in sorted(now.samples, key=lambda s: s.ts) if s.count_type == "desired"}
        return super().is_settled(now, start) and all(desired.get(tier) == value for tier, value in self._latest_running(now).items())
