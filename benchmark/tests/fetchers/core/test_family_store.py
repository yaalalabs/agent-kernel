import csv
import threading
from datetime import UTC, datetime, timedelta

import pytest
from agentkernel.core import TraceStage
from mocks.fetchers import MockCostFetcher, MockQueueDepthFetcher, MockResourceFetcher, MockScalingFetcher, MockTraceFetcher

from ak_bench.fetchers.core.cost import CostInfo, CostItem
from ak_bench.fetchers.core.queue_depth import QueueDepth, QueueInfo
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsage
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo
from ak_bench.fetchers.core.trace import TraceInfo
from ak_bench.results.common.keyed_csv import KeyedCsv

T0 = datetime(2026, 11, 23, 10, 4, tzinfo=UTC)
T1 = T0 + timedelta(seconds=1, milliseconds=5)


def rows(path):
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def test_scaling_appends_each_read_to_its_own_file(tmp_path):
    f = MockScalingFetcher("scaling")
    f.store(ScalingInfo([CountSample(T0, "api", "running", 1)]), tmp_path)
    f.store(ScalingInfo([CountSample(T1, "api", "running", 2)]), tmp_path)

    columns, samples = rows(tmp_path / "scaling-samples.scaling.csv")
    assert columns == ["ts", "tier", "count_type", "value", "fetcher"]
    assert [(r["ts"], r["value"]) for r in samples] == [("2026-11-23T10:04:00.000Z", "1"), ("2026-11-23T10:04:01.005Z", "2")]


def test_resource_none_worker_is_empty_cell(tmp_path):
    f = MockResourceFetcher("resource")
    f.store(
        ResourceUsage([ResourceSample(T0, "api", None, "cpu_pct", "max", 10.0), ResourceSample(T1, "api", "w1", "cpu_pct", "max", 5.0)]), tmp_path
    )

    columns, data = rows(tmp_path / "resource-usage.resource.csv")
    assert columns == ["ts", "tier", "worker", "metric", "stat", "value", "fetcher"]
    assert [(r["worker"], r["value"]) for r in data] == [("", "10.0"), ("w1", "5.0")]


def test_trace_writes_one_row_per_request_stage(tmp_path):
    MockTraceFetcher("trace").store(TraceInfo({"r1": {TraceStage.REQUEST_HANDLER_START: T0, TraceStage.AGENT_DONE: T1}}), tmp_path)

    columns, data = rows(tmp_path / "stage-timestamps.trace.csv")
    assert columns == ["request_id", "stage", "ts"]
    assert data == [
        {"request_id": "r1", "stage": "REQUEST_HANDLER_START", "ts": "2026-11-23T10:04:00.000Z"},
        {"request_id": "r1", "stage": "AGENT_DONE", "ts": "2026-11-23T10:04:01.005Z"},
    ]


def test_each_poll_is_appended_without_reading_the_file(tmp_path, monkeypatch):
    f = MockQueueDepthFetcher("sqs")
    f.store(QueueInfo([QueueDepth(T0, "input", 5, 1)]), tmp_path)

    def no_read(self):
        raise AssertionError("read the whole file to add a poll")

    monkeypatch.setattr(KeyedCsv, "read", no_read)
    f.store(QueueInfo([QueueDepth(T1, "input", 0, 0), QueueDepth(T1, "output", 2, 0)]), tmp_path)
    monkeypatch.undo()

    columns, data = rows(tmp_path / "queue-depth.sqs.csv")
    assert columns == ["ts", "queue", "waiting", "in_flight", "fetcher"]
    assert [(r["queue"], r["waiting"], r["in_flight"]) for r in data] == [("input", "5", "1"), ("input", "0", "0"), ("output", "2", "0")]


def test_a_re_read_replaces_its_own_file_and_leaves_the_others(tmp_path, run_info, deployment):
    # an after-all-steps run again: the new read replaces the old one; another fetcher of the same family has its own file
    MockResourceFetcher("other").store(ResourceUsage([ResourceSample(T0, "api", "w1", "mem_mb", "max", 7.0)]), tmp_path)
    f = MockResourceFetcher("resource", [ResourceUsage([ResourceSample(T0, "api", "w1", "mem_mb", "max", 9.0)])])
    f.store(ResourceUsage([ResourceSample(T0, "api", "w1", "mem_mb", "max", 8.0)]), tmp_path)

    f.fetch_and_store(run_info, deployment, T0, T1, tmp_path, replace=True)

    assert [r["value"] for r in rows(tmp_path / "resource-usage.resource.csv")[1]] == ["9.0"]
    assert [r["value"] for r in rows(tmp_path / "resource-usage.other.csv")[1]] == ["7.0"]


def test_a_failed_re_read_keeps_the_old_file(tmp_path, run_info, deployment):
    f = MockCostFetcher("cost", [RuntimeError("Cost Explorer down")])
    f.store(CostInfo([CostItem(T0, T1, "ECS", 1.5, "UnblendedCost")]), tmp_path)

    with pytest.raises(RuntimeError):
        f.fetch_and_store(run_info, deployment, T0, T1, tmp_path, replace=True)

    assert [r["usd"] for r in rows(tmp_path / "cost.cost.csv")[1]] == ["1.5"]


def test_clear_deletes_the_fetchers_file(tmp_path):
    f = MockTraceFetcher("trace")
    f.store(TraceInfo({"r1": {TraceStage.AGENT_DONE: T0}}), tmp_path)

    f.clear(tmp_path)
    f.clear(tmp_path)  # nothing stored there any more: nothing to clear

    assert not (tmp_path / "stage-timestamps.trace.csv").exists()


def test_family_rows_read_every_fetchers_file_over_an_old_shared_file(tmp_path):
    # results from before the split: one shared file; a fetcher with its own file now is read from that file only
    KeyedCsv(tmp_path / "queue-depth.csv", ["ts", "queue", "waiting", "in_flight", "fetcher"]).append(
        [
            {"ts": T0, "queue": "input", "waiting": 1, "in_flight": 0, "fetcher": "a"},
            {"ts": T0, "queue": "input", "waiting": 2, "in_flight": 0, "fetcher": "b"},
        ]
    )
    MockQueueDepthFetcher("b").store(QueueInfo([QueueDepth(T1, "input", 3, 0)]), tmp_path)
    MockQueueDepthFetcher("c").store(QueueInfo([QueueDepth(T1, "input", 4, 0)]), tmp_path)

    assert [(r["fetcher"], r["waiting"]) for r in KeyedCsv.family_rows(tmp_path, "queue-depth")] == [("a", "1"), ("b", "3"), ("c", "4")]


def test_two_fetchers_of_a_family_write_separate_files(tmp_path):
    MockQueueDepthFetcher("a").store(QueueInfo([QueueDepth(T0, "input", 1, 0)]), tmp_path)
    MockQueueDepthFetcher("b").store(QueueInfo([QueueDepth(T0, "input", 2, 0)]), tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["queue-depth.a.csv", "queue-depth.b.csv"]


def test_two_threads_storing_500_rows_each_into_one_file_lose_none(tmp_path):
    f = MockQueueDepthFetcher("a")  # one fetcher stored from two threads (a during_step poll and its last read)

    def store(offset):
        for i in range(500):
            f.store(QueueInfo([QueueDepth(T0 + timedelta(seconds=offset + i), "input", i, 0)]), tmp_path)

    threads = [threading.Thread(target=store, args=(offset,)) for offset in (0, 500)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    data = rows(tmp_path / "queue-depth.a.csv")[1]
    assert len(data) == 1000
    assert len({r["ts"] for r in data}) == 1000
    assert not list(tmp_path.glob("*.tmp"))


def test_keyed_csv_read_missing_file_is_empty(tmp_path):
    assert KeyedCsv(tmp_path / "none.csv", ["a"]).read() == []
