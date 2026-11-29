from datetime import datetime

from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.transport import QueueDepth, QueueInfo, TransportCollector
from ak_bench.hosts.host import Deployment, RunInfo


class SqsTransportCollector(TransportCollector):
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
        samples = []
        for queue, ids in deployment.queues.items():
            # attribute values come back as strings
            counts = {k: int(v) for k, v in sqs.get_queue_attributes(QueueUrl=ids["url"], AttributeNames=self.ATTRIBUTES)["Attributes"].items()}
            # a delayed message (delay queue) is not picked up yet, like a visible one: both count as waiting, so the
            # cool-down never reads a queue as empty while a message is still on hold
            waiting = counts["ApproximateNumberOfMessages"] + counts["ApproximateNumberOfMessagesDelayed"]
            samples.append(QueueDepth(end, queue, waiting, counts["ApproximateNumberOfMessagesNotVisible"]))
        return QueueInfo(samples)
