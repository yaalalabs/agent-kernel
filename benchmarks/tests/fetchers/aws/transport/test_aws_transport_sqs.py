from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.transport.sqs import SqsTransportCollector
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(seconds=5)
URLS = {"input": "https://sqs.eu-west-1.amazonaws.com/1/in.fifo", "output": "https://sqs.eu-west-1.amazonaws.com/1/out.fifo"}
DEPLOYMENT = Deployment("wss://x", {}, {q: {"url": u} for q, u in URLS.items()}, {}, {"region": "eu-west-1"})


@pytest.fixture
def stub():
    with Stubber(offline_client("sqs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, url, visible, in_flight, delayed=0):
    attributes = {
        "ApproximateNumberOfMessages": visible,
        "ApproximateNumberOfMessagesDelayed": delayed,
        "ApproximateNumberOfMessagesNotVisible": in_flight,
    }
    stub.add_response(
        "get_queue_attributes",
        {"Attributes": {k: str(v) for k, v in attributes.items()}},
        {"QueueUrl": url, "AttributeNames": SqsTransportCollector.ATTRIBUTES},
    )


def test_reads_both_queues_by_url_one_sample_each_at_end(stub, run_info):
    expect(stub, URLS["input"], 7, 3, delayed=2)  # waiting = visible + delayed
    expect(stub, URLS["output"], 0, 1)
    clients = FakeClients(stub.client)
    info = SqsTransportCollector(clients).fetch(run_info, DEPLOYMENT, T0, END)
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
def test_is_settled_only_when_both_queues_are_empty(stub, run_info, input_counts, output_counts, settled):
    expect(stub, URLS["input"], *input_counts)
    expect(stub, URLS["output"], *output_counts)
    collector = SqsTransportCollector(FakeClients(stub.client))
    assert collector.is_settled(collector.fetch(run_info, DEPLOYMENT, T0, END), None) is settled


def test_empty_queues_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = SqsTransportCollector(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert info.samples == [] and clients.calls == []


def test_fetch_and_store_writes_queue_depth_csv(stub, run_info, tmp_path):
    expect(stub, URLS["input"], 1, 2)
    expect(stub, URLS["output"], 3, 4)
    SqsTransportCollector(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    lines = (tmp_path / "queue-depth.csv").read_text().splitlines()
    assert lines[0] == "ts,queue,waiting,in_flight,fetcher" and len(lines) == 3 and lines[1].endswith(",input,1,2,sqs")
