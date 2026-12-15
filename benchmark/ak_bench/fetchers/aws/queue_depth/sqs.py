from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.queue_depth import QueueDepth, QueueDepthFetcher, QueueInfo
from ak_bench.hosts.host import Deployment, RunInfo


class SqsQueueDepthFetcher(QueueDepthFetcher):
    """Waiting and in-flight counts of each pipeline queue at `end`, from SQS GetQueueAttributes (approximate, current value only)."""

    name = "sqs"
    ATTRIBUTES = ("ApproximateNumberOfMessages", "ApproximateNumberOfMessagesDelayed", "ApproximateNumberOfMessagesNotVisible")

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> QueueInfo:
        if not deployment.queues:
            return QueueInfo()
        sqs = self.clients.get("sqs", deployment.settings["region"])
        # read every queue at once: a round takes one call's time, not one per queue
        with ThreadPoolExecutor(len(deployment.queues)) as pool:
            replies = pool.map(lambda ids: sqs.get_queue_attributes(QueueUrl=ids["url"], AttributeNames=self.ATTRIBUTES), deployment.queues.values())
        samples = []
        for queue, reply in zip(deployment.queues, replies, strict=True):
            # attribute values come back as strings
            counts = {k: int(v) for k, v in reply["Attributes"].items()}
            # a delayed message (delay queue) is not picked up yet, like a visible one: both count as waiting, so the
            # cool-down never reads a queue as empty while a message is still on hold
            waiting = counts["ApproximateNumberOfMessages"] + counts["ApproximateNumberOfMessagesDelayed"]
            samples.append(QueueDepth(end, queue, waiting, counts["ApproximateNumberOfMessagesNotVisible"]))
        return QueueInfo(samples)
