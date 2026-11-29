import threading

from ak_bench.fetchers.aws.common.session import AwsClients


def test_construction_makes_no_client():
    assert AwsClients()._clients == {}


def test_one_client_per_service_and_region_across_threads():
    clients = AwsClients()
    barrier = threading.Barrier(16)
    got = []

    def get():
        barrier.wait()
        got.append(clients.get("logs", "eu-west-1"))

    threads = [threading.Thread(target=get) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(got) == 16 and len({id(c) for c in got}) == 1
    other = clients.get("logs", "us-east-1")
    assert other is not got[0] and other.meta.region_name == "us-east-1"
    assert clients.get("sqs", "eu-west-1") is not got[0]
