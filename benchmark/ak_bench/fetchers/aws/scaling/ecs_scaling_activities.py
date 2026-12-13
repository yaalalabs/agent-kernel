import re
from datetime import UTC, datetime

from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class EcsScalingActivitiesScalingInfoFetcher(ScalingInfoFetcher):
    """One `desired` sample per Application Auto Scaling activity of each tier's service, at the activity's start."""

    name = "aws.ecs_scaling_activities"
    count_types = frozenset({"desired"})
    DESIRED = re.compile(r"Setting desired count to (\d+)\.")

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        """The desired count each activity that started in [start, end) set; AWS keeps six weeks of activities."""
        if not deployment.resources:
            return ScalingInfo()
        pages = self.clients.get("application-autoscaling", deployment.settings["region"]).get_paginator("describe_scaling_activities")
        info = ScalingInfo()
        for tier, resource in deployment.resources.items():
            # a tier with no activity in the range (or no scalable target) gets an empty list: no samples and no error
            for page in pages.paginate(
                ServiceNamespace="ecs",
                ResourceId=f"service/{resource['cluster']}/{resource['service']}",
                ScalableDimension="ecs:service:DesiredCount",
            ):
                for activity in page["ScalingActivities"]:
                    started = activity["StartTime"]
                    if not start <= started < end:
                        continue
                    where = f"{self.name}: tier {tier}: activity {activity['ActivityId']} at {started.astimezone(UTC).isoformat()}"
                    # a Failed activity hit an error, so the desired count it names was not set
                    if activity["StatusCode"] == "Failed":
                        info.errors.append(f"{where}: Failed: {activity.get('StatusMessage', '')!r}")
                    elif match := self.DESIRED.search(activity["Description"]):
                        info.samples.append(CountSample(started, tier, "desired", int(match.group(1))))
                    else:
                        info.errors.append(f"{where}: no desired count in {activity['Description']!r}")
        return info
