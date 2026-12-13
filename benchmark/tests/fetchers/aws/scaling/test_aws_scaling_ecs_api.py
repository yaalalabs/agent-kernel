from datetime import UTC, datetime, timedelta

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.scaling.ecs_api import EcsApiScalingInfoFetcher
from ak_bench.fetchers.core.scaling import CountSample
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(seconds=5)
RESOURCES = {"rest_service": {"cluster": "akb", "service": "akb-rest"}, "runner": {"cluster": "akb", "service": "akb-runner"}}
DEPLOYMENT = Deployment("wss://x", RESOURCES, {}, {}, {"region": "eu-west-1"})


@pytest.fixture
def stub():
    with Stubber(offline_client("ecs")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(stub, cluster, counts, failures=(), status="ACTIVE"):
    """One describe_services call for `cluster` and the services of `counts`, sorted; answers {service: (desired, running)}."""
    services = [{"serviceName": s, "status": status, "desiredCount": d, "runningCount": r} for s, (d, r) in counts.items()]
    names = sorted({*counts, *(f["arn"].rsplit("/", 1)[-1] for f in failures)})
    stub.add_response("describe_services", {"services": services, "failures": list(failures)}, {"cluster": cluster, "services": names})


def test_both_tiers_in_one_call_desired_and_running_at_end(stub, run_info):
    expect(stub, "akb", {"akb-runner": (3, 2), "akb-rest": (1, 1)})
    clients = FakeClients(stub.client)
    info = EcsApiScalingInfoFetcher(clients).fetch(run_info, DEPLOYMENT, T0, END)
    assert info.samples == [
        CountSample(END, "rest_service", "desired", 1),
        CountSample(END, "rest_service", "running", 1),
        CountSample(END, "runner", "desired", 3),
        CountSample(END, "runner", "running", 2),
    ]
    assert clients.calls == [("ecs", "eu-west-1")]


def test_count_types_and_name():
    assert EcsApiScalingInfoFetcher.count_types == {"desired", "running"}
    assert EcsApiScalingInfoFetcher.name == "aws.ecs_api"


def test_a_failure_raises_naming_the_tier(stub, run_info):
    arn = "arn:aws:ecs:eu-west-1:1:service/akb/akb-runner"
    expect(stub, "akb", {"akb-rest": (1, 1)}, [{"arn": arn, "reason": "MISSING"}])
    with pytest.raises(RuntimeError, match="service akb-runner of tier runner: MISSING"):
        EcsApiScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)


def test_a_service_not_returned_raises(stub, run_info):
    stub.add_response(
        "describe_services",
        {"services": [{"serviceName": "akb-rest", "status": "ACTIVE", "desiredCount": 1, "runningCount": 1}]},
        {"cluster": "akb", "services": ["akb-rest", "akb-runner"]},
    )
    with pytest.raises(RuntimeError, match="service akb-runner of tier runner: not returned"):
        EcsApiScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)


@pytest.mark.parametrize("status", ["DRAINING", "INACTIVE"])
def test_a_deleted_service_raises_naming_its_status(stub, run_info, status):
    expect(stub, "akb", {"akb-rest": (1, 1), "akb-runner": (0, 0)}, status=status)
    with pytest.raises(RuntimeError, match=f"service akb-rest of tier rest_service: status {status}"):
        EcsApiScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, DEPLOYMENT, T0, END)


def test_two_clusters_make_two_calls(stub, run_info):
    resources = {"rest_service": {"cluster": "a", "service": "rest"}, "runner": {"cluster": "b", "service": "runner"}}
    expect(stub, "a", {"rest": (1, 1)})
    expect(stub, "b", {"runner": (2, 2)})
    info = EcsApiScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, Deployment("", resources, {}, {}, {"region": "eu-west-1"}), T0, END)
    assert {(s.tier, s.count_type, s.value) for s in info.samples} == {
        ("rest_service", "desired", 1),
        ("rest_service", "running", 1),
        ("runner", "desired", 2),
        ("runner", "running", 2),
    }


def test_eleven_services_in_one_cluster_raise(run_info):
    resources = {f"t{i}": {"cluster": "akb", "service": f"s{i}"} for i in range(11)}
    clients = FakeClients(None)
    with pytest.raises(ValueError, match="cluster akb has 11 services"):
        EcsApiScalingInfoFetcher(clients).fetch(run_info, Deployment("", resources, {}, {}, {"region": "eu-west-1"}), T0, END)


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    assert EcsApiScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END).samples == []
    assert clients.calls == []


@pytest.mark.parametrize(
    ("rest_now", "runner_now", "settled"),
    [
        ((1, 1), (2, 2), True),
        ((1, 1), (3, 3), False),
        ((1, 1), (4, 2), False),
        ((1, 1), (2, 3), False),
        ((3, 3), (2, 2), False),
        ((2, 1), (2, 2), False),
        ((1, 2), (2, 2), False),
    ],
    ids=[
        "back-to-start",
        "runner-differs",
        "runner-late-scale-out",
        "runner-scaling-in",
        "rest-differs",
        "rest-late-scale-out",
        "rest-scaling-in",
    ],
)
def test_is_settled_once_every_tier_is_back_at_its_start_count_and_desired_equals_running(stub, run_info, rest_now, runner_now, settled):
    # late-scale-out: desired went up while the new tasks still start, so running equals the start count too early
    expect(stub, "akb", {"akb-rest": (1, 1), "akb-runner": (2, 2)})
    expect(stub, "akb", {"akb-rest": rest_now, "akb-runner": runner_now})
    fetcher = EcsApiScalingInfoFetcher(FakeClients(stub.client))
    at_start = fetcher.fetch(run_info, DEPLOYMENT, T0, T0)
    assert fetcher.is_settled(fetcher.fetch(run_info, DEPLOYMENT, T0, END), at_start) is settled


def test_fetch_and_store_writes_scaling_samples_csv(stub, run_info, tmp_path):
    expect(stub, "akb", {"akb-rest": (1, 1), "akb-runner": (3, 2)})
    EcsApiScalingInfoFetcher(FakeClients(stub.client)).fetch_and_store(run_info, DEPLOYMENT, T0, END, tmp_path)
    lines = (tmp_path / "scaling-samples.aws.ecs_api.csv").read_text().splitlines()
    assert lines[0] == "ts,tier,count_type,value,fetcher" and len(lines) == 5 and lines[4].endswith(",runner,running,2,aws.ecs_api")
