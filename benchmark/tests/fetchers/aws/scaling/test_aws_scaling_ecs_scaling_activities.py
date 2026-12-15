from datetime import UTC, datetime, timedelta, timezone

import pytest
from botocore.stub import Stubber
from mocks.aws import FakeClients, offline_client

from ak_bench.fetchers.aws.scaling.ecs_scaling_activities import EcsScalingActivitiesScalingInfoFetcher
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo
from ak_bench.hosts.host import Deployment

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
END = T0 + timedelta(minutes=10)
RUNNER = {"runner": {"cluster": "akb", "service": "akb-runner"}}


def at(minutes: float) -> datetime:
    """The time `minutes` after T0."""
    return T0 + timedelta(minutes=minutes)


def deployment(resources) -> Deployment:
    """A deployment in eu-west-1 holding `resources`."""
    return Deployment("wss://x", resources, {}, {}, {"region": "eu-west-1"})


@pytest.fixture
def stub():
    """A stubbed Application Auto Scaling client; every queued answer must be used."""
    with Stubber(offline_client("application-autoscaling")) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def activity(activity_id: str, started: datetime, description: str, status: str = "Successful", **extra) -> dict:
    """One scaling activity as DescribeScalingActivities answers it."""
    return {
        **extra,
        "ActivityId": activity_id,
        "ServiceNamespace": "ecs",
        "ResourceId": "service/akb/akb-runner",
        "ScalableDimension": "ecs:service:DesiredCount",
        "Description": description,
        "Cause": "monitor alarm TargetTracking-AlarmHigh in state ALARM triggered policy queue-depth",
        "StartTime": started,
        "StatusCode": status,
    }


def expect(stub, service, activities, next_token=None, token=None):
    """One describe_scaling_activities page for `service` of cluster akb."""
    params = {"ServiceNamespace": "ecs", "ResourceId": f"service/akb/{service}", "ScalableDimension": "ecs:service:DesiredCount"}
    stub.add_response(
        "describe_scaling_activities",
        {"ScalingActivities": activities, **({"NextToken": next_token} if next_token else {})},
        {**params, **({"NextToken": token} if token else {})},
    )


def test_a_desired_count_gives_one_sample_at_start_time(stub, run_info):
    expect(stub, "akb-runner", [activity("a1", at(2), "Setting desired count to 3.")])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info == ScalingInfo([CountSample(at(2), "runner", "desired", 3)])


def test_two_pages_are_read_through_next_token(stub, run_info):
    expect(stub, "akb-runner", [activity("a2", at(5), "Setting desired count to 1.")], next_token="t1")
    expect(stub, "akb-runner", [activity("a1", at(2), "Setting desired count to 4.")], token="t1")
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info.samples == [CountSample(at(5), "runner", "desired", 1), CountSample(at(2), "runner", "desired", 4)]


def test_activities_before_start_or_at_end_are_left_out(stub, run_info):
    expect(stub, "akb-runner", [activity("a3", END, "Setting desired count to 1."), activity("a1", at(-1), "Setting desired count to 2.")])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info == ScalingInfo()


def test_an_unparseable_description_gives_no_sample_and_one_error(stub, run_info):
    expect(stub, "akb-runner", [activity("a1", at(2), "Attempting to scale due to alarm triggered")])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info.samples == []
    assert info.errors == [
        f"aws.ecs_scaling_activities: tier runner: activity a1 at {at(2).isoformat()}: no desired count in 'Attempting to scale due to alarm triggered'"
    ]


def test_a_failed_activity_gives_no_sample_and_one_error(stub, run_info):
    failed = activity("a1", at(2), "Setting desired count to 5.", "Failed", StatusMessage="Failed to set desired count to 5.")
    # AWS: an activity times out (Unfulfilled) when ECS doesn't meet the desired count set, so its sample stands
    expect(stub, "akb-runner", [failed, activity("a2", at(3), "Setting desired count to 4.", "Unfulfilled")])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info.samples == [CountSample(at(3), "runner", "desired", 4)]
    assert info.errors == [
        f"aws.ecs_scaling_activities: tier runner: activity a1 at {at(2).isoformat()}: Failed: 'Failed to set desired count to 5.'"
    ]


def test_the_error_time_is_in_utc(stub, run_info):
    local = at(2).astimezone(timezone(timedelta(hours=5, minutes=30)))  # boto gives StartTime in the machine's zone
    expect(stub, "akb-runner", [activity("a1", local, "Attempting to scale due to alarm triggered")])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert "at 2026-11-29T10:02:00+00:00:" in info.errors[0]


def test_both_tiers_activities_are_read(stub, run_info):
    # the rest service scales too: the upstream ECS service module's default CPU / memory target tracking
    resources = {"rest_service": {"cluster": "akb", "service": "akb-rest"}, **RUNNER}
    expect(stub, "akb-rest", [activity("r1", at(1), "Setting desired count to 3.")])
    expect(stub, "akb-runner", [activity("a1", at(2), "Setting desired count to 2.")])
    clients = FakeClients(stub.client)
    info = EcsScalingActivitiesScalingInfoFetcher(clients).fetch(run_info, deployment(resources), T0, END)
    assert info == ScalingInfo([CountSample(at(1), "rest_service", "desired", 3), CountSample(at(2), "runner", "desired", 2)])
    assert clients.calls == [("application-autoscaling", "eu-west-1")]


def test_a_tier_with_no_activity_gives_nothing(stub, run_info):
    expect(stub, "akb-runner", [])
    info = EcsScalingActivitiesScalingInfoFetcher(FakeClients(stub.client)).fetch(run_info, deployment(RUNNER), T0, END)
    assert info == ScalingInfo()


def test_empty_resources_make_no_call_and_need_no_region(run_info):
    clients = FakeClients(None)
    info = EcsScalingActivitiesScalingInfoFetcher(clients).fetch(run_info, Deployment("", {}, {}, {}, {}), T0, END)
    assert info == ScalingInfo() and clients.calls == []


def test_name_and_count_types_keep_it_out_of_cooldown_checks():
    f = EcsScalingActivitiesScalingInfoFetcher(FakeClients(None))
    assert f.name == "aws.ecs_scaling_activities" and f.count_types == {"desired"}
    assert not f.has_value(ScalingInfo([CountSample(at(2), "runner", "desired", 2)]))
