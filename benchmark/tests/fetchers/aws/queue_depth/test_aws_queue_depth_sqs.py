import threading
from datetime import UTC, datetime, timedelta

import pytest
from mocks.aws import FakeClients

from ak_bench.fetchers.aws.queue_depth.sqs import SqsQueueDepthFetcher
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(seconds=5)
URLS = {"input": "https://sqs.eu-west-1.amazonaws.com/1/in.fifo", "output": "https://sqs.eu-west-1.amazonaws.com/1/out.fifo"}
DEPLOYMENT = Deployment("wss://x", {}, {q: {"url": u} for q, u in URLS.items()}, {}, {"region": "eu-west-1"})


class FakeSqs:
    """An SQS client that answers get_queue_attributes by queue URL; the calls must overlap, as the fetcher reads queues in parallel."""

    def __init__(self):
        self.replies: dict[str, dict] = {}
        self.together = threading.Barrier(len(URLS), timeout=5)

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        assert AttributeNames == SqsQueueDepthFetcher.ATTRIBUTES
        self.together.wait()  # BrokenBarrierError if the queues were read one after the other
        return self.replies.pop(QueueUrl)


@pytest.fixture
def sqs():
    sqs = FakeSqs()
    yield sqs
    assert not sqs.replies


def expect(sqs, url, visible, in_flight, delayed=0):
    attributes = {
        "ApproximateNumberOfMessages": visible,
        "ApproximateNumberOfMessagesDelayed": delayed,
        "ApproximateNumberOfMessagesNotVisible": in_flight,
    }
    sqs.replies[url] = {"Attributes": {k: str(v) for k, v in attributes.items()}}


def test_reads_both_queues_by_url_in_parallel_one_sample_each_at_end(sqs, run_info):
    expect(sqs, URLS["input"], 7, 3, delayed=2)  # waiting = visible + delayed
    expect(sqs, URLS["output"], 0, 1)
    clients = FakeClients(sqs)
    info = SqsQueueDepthFetcher(clients).fetch(run_info, DEPLOYMENT, T0, END)
    assert [(s.ts, s.queue, s.waiting, s.in_flight) for s in info.samples] == [(END, "input", 9, 3), (END, "output", 0, 1)]
    assert clients.calls == [("sqs", "eu-west-1")]


@pytest.mark.parametrize(
    ("input_counts", "output_counts", "settled"),
    [
        ((0, 0, 0), (0, 0, 0), True),
        ((2, 0, 0), (0, 0, 0), False),
        ((0, 1, 0), (0, 0, 0), False),
        ((0, 0, 4), (0, 0, 0), False),
        ((0, 0, 0), (3, 0, 0), False),
        ((0, 0, 0), (0, 1, 0), False),
        ((0, 0, 0), (0, 0, 5), False),
    ],
    ids=["all-zero", "input-visible", "input-in-flight", "input-delayed", "output-visible", "output-in-flight", "output-delayed"],
)
def test_is_settled_only_when_both_queues_are_empty(sqs, run_info, input_counts, output_counts, settled):
    expect(sqs, URLS["input"], *input_counts)
    expect(sqs, URLS["output"], *output_counts)
    collector = SqsQueueDepthFetcher(FakeClients(sqs))
    assert collector.is_settled(collector.fetch(run_info, DEPLOYMENT, T0, END), None) is settled


def test_empty_queues_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = SqsQueueDepthFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert info.samples == [] and clients.calls == []


def test_fetch_and_store_writes_queue_depth_csv(sqs, run_info, tmp_path):
    expect(sqs, URLS["input"], 1, 2)
    expect(sqs, URLS["output"], 3, 4)
    SqsQueueDepthFetcher(FakeClients(sqs)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    lines = (tmp_path / "queue-depth.sqs.csv").read_text().splitlines()
    assert lines[0] == "ts,queue,waiting,in_flight,fetcher" and len(lines) == 3 and lines[1].endswith(",input,1,2,sqs")
