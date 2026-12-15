from datetime import UTC, datetime

import pytest
from mocks.fetchers import (
    MockCostFetcher,
    MockQueueDepthFetcher,
    MockResourceFetcher,
    MockScalingFetcher,
    MockTraceFetcher,
    RaisingFetcher,
    WrongTypeFetcher,
)

from ak_bench.errors import FetcherTypeError, HostRefused, ScriptFailed
from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.fetchers.core.resources import ResourceUsageFetcher
from ak_bench.fetchers.core.scaling import ScalingInfo
from ak_bench.hosts.host import Deployment
from ak_bench.run.fetcher_invoker import FetcherInvoker
from ak_bench.run.run_log import RunLog

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 24, 10, 1, tzinfo=UTC)


def test_validate_refuses_cooldown_fetcher_without_is_settled():
    with pytest.raises(HostRefused, match="host 'h'.*'resource'.*is_settled"):
        FetcherSchedule(cooldown_checks=[MockResourceFetcher("resource")]).validate("h")


def test_validate_refuses_scaling_cooldown_fetcher_without_running():
    scaling = MockScalingFetcher("scaling")
    scaling.count_types = frozenset({"desired"})
    with pytest.raises(HostRefused, match="host 'h'.*'scaling'.*running"):
        FetcherSchedule(cooldown_checks=[scaling]).validate("h")


def test_per_step_is_the_default_and_cost_is_whole_run():
    assert MockResourceFetcher("r").per_step and not MockCostFetcher("c").per_step


@pytest.mark.parametrize("list_name", ["during_step", "cooldown_checks", "after_step"])
def test_validate_refuses_a_whole_run_fetcher_in_a_step_list(list_name):
    with pytest.raises(HostRefused, match=f"host 'h': {list_name} fetcher 'c' is not per step"):
        FetcherSchedule(**{list_name: [MockCostFetcher("c")]}).validate("h")


def test_validate_accepts_a_whole_run_fetcher_in_after_all_steps_and_after_teardown():
    FetcherSchedule(after_all_steps=[MockCostFetcher("a")]).validate("h")
    FetcherSchedule(after_teardown=[MockCostFetcher("b")]).validate("h")


def test_validate_refuses_two_fetchers_of_one_family():
    with pytest.raises(HostRefused, match="host 'h': fetchers 'a' and 'b' are both resource-usage fetchers; bind only one"):
        FetcherSchedule(during_step=[MockResourceFetcher("a")], after_all_steps=[MockResourceFetcher("b")]).validate("h")


def test_in_step_lists_finds_per_step_fetchers_in_after_all_steps():
    during, late = MockResourceFetcher("during"), MockResourceFetcher("late")
    schedule = FetcherSchedule(during_step=[during], after_all_steps=[late, MockCostFetcher("cost")], after_teardown=[MockResourceFetcher("post")])
    assert schedule.in_step_lists(ResourceUsageFetcher) == [during, late]


def test_validate_refuses_nameless_fetcher():
    with pytest.raises(HostRefused, match="host 'h'.*MockTraceFetcher has no name"):
        FetcherSchedule(after_step=[MockTraceFetcher("")]).validate("h")


def test_validate_accepts_scaling_in_cooldown_and_any_fetcher_elsewhere():
    FetcherSchedule(during_step=[MockResourceFetcher("resource")], cooldown_checks=[MockScalingFetcher("scaling")]).validate("h")


def test_all_returns_distinct_fetchers_in_first_seen_order():
    a, b = MockScalingFetcher("a"), MockTraceFetcher("b")
    assert FetcherSchedule(during_step=[a], cooldown_checks=[a], after_step=[b, a]).all() == [a, b]


def test_fetch_and_store_wrong_type_names_fetcher_and_types(tmp_path, run_info, deployment):
    with pytest.raises(FetcherTypeError, match="fetcher 'wrong': fetch\\(\\) returned ScalingInfo, expected ResourceUsage"):
        WrongTypeFetcher("wrong").fetch_and_store(run_info, deployment, T0, T1, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_deployment_json_round_trip_and_missing_key():
    data = {
        "endpoint": "ws://x",
        "resources": {"api": {"arn": "a"}},
        "queues": {"input": {}, "output": {}},
        "logs": {"api": "g"},
        "settings": {"k": 1},
    }
    assert Deployment.from_json(data).to_json() == data
    with pytest.raises(ScriptFailed, match="queues"):
        Deployment.from_json({k: v for k, v in data.items() if k != "queues"})
    with pytest.raises(ScriptFailed, match="must be a JSON object, got list"):
        Deployment.from_json([])


@pytest.mark.parametrize("fetcher", [RaisingFetcher("broken"), WrongTypeFetcher("broken")])
def test_invoker_logs_failure_and_stores_nothing(tmp_path, run_info, deployment, fetcher):
    log = RunLog(tmp_path / "run.log", "step")
    assert FetcherInvoker(run_info, deployment, log).fetch_and_store(fetcher, "after_step", T0, T1, tmp_path) is False
    assert not list(tmp_path.glob("*.csv"))
    line = (tmp_path / "run.log").read_text()
    assert " ERROR step fetcher broken in after_step failed: " in line


def test_invoker_fetch_returns_result_or_logs(tmp_path, run_info, deployment):
    invoker = FetcherInvoker(run_info, deployment, RunLog(tmp_path / "run.log", "step"))
    ok, result = invoker.fetch(MockScalingFetcher("scaling"), "cooldown_checks", T0, T1)
    assert ok and result.samples == []
    assert invoker.fetch(RaisingFetcher("broken"), "cooldown_checks", T0, T1) == (False, None)
    assert invoker.fetch(WrongTypeFetcher("wrong"), "cooldown_checks", T0, T1) == (False, None)
    assert "fetcher wrong in cooldown_checks failed: FetcherTypeError: " in (tmp_path / "run.log").read_text()
    assert "fetcher broken in cooldown_checks failed: RuntimeError: broken is broken" in (tmp_path / "run.log").read_text()


def test_invoker_logs_each_data_problem_the_fetcher_found_as_an_error_and_still_stores(tmp_path, run_info, deployment):
    log = RunLog(tmp_path / "run.log", "step")
    invoker = FetcherInvoker(run_info, deployment, log)
    problems = ScalingInfo(errors=["runner: invocation a has a START line but no END line", "runner: b"])
    assert invoker.fetch_and_store(MockScalingFetcher("scaling", [problems]), "after_all_steps", T0, T1, tmp_path)
    assert invoker.fetch(MockScalingFetcher("scaling", [ScalingInfo(errors=["c"])]), "cooldown_checks", T0, T1)[0]
    text = (tmp_path / "run.log").read_text()
    assert " ERROR step fetcher scaling in after_all_steps: runner: invocation a has a START line but no END line" in text
    assert " ERROR step fetcher scaling in after_all_steps: runner: b" in text
    assert " ERROR step fetcher scaling in cooldown_checks: c" in text
    assert "stored 10:00:00-10:01:00" in text


def test_validate_refuses_two_fetchers_with_one_name():
    with pytest.raises(HostRefused, match="host 'h': fetchers MockTraceFetcher and MockResourceFetcher both have the name 'x'"):
        FetcherSchedule(after_step=[MockTraceFetcher("x"), MockResourceFetcher("x")]).validate("h")


def test_validate_refuses_a_fetcher_in_two_storing_lists_but_allows_cooldown_checks():
    f = MockQueueDepthFetcher("sqs")
    FetcherSchedule(during_step=[f], cooldown_checks=[f]).validate("h")
    with pytest.raises(HostRefused, match="fetcher 'sqs' is in two storing lists \\(during_step, after_step\\); use two fetchers"):
        FetcherSchedule(during_step=[f], after_step=[f]).validate("h")


def test_validate_refuses_a_name_that_is_not_a_file_name():
    with pytest.raises(HostRefused, match="fetcher name 'aws/x' has a path separator"):
        FetcherSchedule(after_step=[MockTraceFetcher("aws/x")]).validate("h")


def test_validate_accepts_one_fetcher_in_several_lists():
    scaling = MockScalingFetcher("scaling")
    FetcherSchedule(during_step=[scaling], cooldown_checks=[scaling]).validate("h")
