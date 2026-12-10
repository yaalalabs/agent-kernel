from ak_bench.fetchers.core.fetcher_schedule import FetcherSchedule
from ak_bench.hosts.host import Host
from mocks.fetchers import MockCostFetcher, MockQueueDepthFetcher, MockResourceFetcher, MockScalingFetcher, MockTraceFetcher


def mock_host() -> Host:
    """A Host built from fresh mock fetchers; scaling and transport are the same objects in both lists."""
    scaling = MockScalingFetcher("scaling")
    transport = MockQueueDepthFetcher("transport")
    return Host(
        platform="mock",
        fetchers=FetcherSchedule(
            during_step=[scaling, transport],
            cooldown_checks=[transport, scaling],
            after_step=[],
            after_all_steps=[MockTraceFetcher("trace"), MockResourceFetcher("resource")],
            after_teardown=[MockCostFetcher("cost")],
        ),
    )
