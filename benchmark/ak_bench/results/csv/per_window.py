import json
from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from ak_bench.fetchers.core.queue_depth import QueueDepthFetcher
from ak_bench.hosts.host import Deployment, Host
from ak_bench.load.records import RequestStatus
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.percentiles import percentiles
from ak_bench.results.csv.per_request import ClientRequests
from ak_bench.results.csv.resource_columns import ResourceCollector
from ak_bench.results.csv.scaling_columns import ScalingCollector
from ak_bench.time_grid import TimeGrid


class WindowGrid(TimeGrid):
    """The step's time windows, counted from the step start, with at least one window."""

    def __init__(self, started: datetime, ended: datetime, time_window_s: float):
        super().__init__(started, time_window_s)
        self.w = time_window_s
        self.windows = [(start, start + self.size) for start in self.starts(started, ended) or [started]]

    def index(self, ts: datetime | None) -> int | None:
        """The window ts falls in, None outside the grid."""
        if ts is None:
            return None
        k = self.slot(ts)
        return k if 0 <= k < len(self.windows) else None

    def bucket(self, items: Iterable[tuple[datetime | None, Any]]) -> list[list[Any]]:
        """Items grouped by the window their time falls in."""
        out: list[list[Any]] = [[] for _ in self.windows]
        for ts, item in items:
            if (k := self.index(ts)) is not None:
                out[k].append(item)
        return out

    # A live reading is kept 1.5 × its poll interval: a slow read no longer breaks the line, a missed poll still shows a gap
    POLL_CARRY = 1.5

    def fill(self, samples: list[tuple[datetime, Any]], poll_interval_s: float | None, period_s: float | None = None) -> list[Any]:
        """Per window, the newest sample at or before its end, kept only while still fresh; else None."""
        samples = sorted(samples, key=lambda s: s[0])
        if period_s is not None:  # a per-minute value goes in the minute it describes, not the minute after its ts
            return self.fill_periods(samples, period_s)
        carry = poll_interval_s * self.POLL_CARRY if poll_interval_s is not None else self.sample_period([ts for ts, _ in samples])
        out, last, i = [], None, 0
        for start, end in self.windows:
            while i < len(samples) and samples[i][0] <= end:
                last, i = samples[i], i + 1
            if last is None:
                out.append(None)
            elif carry is None:
                out.append(last[1] if start <= last[0] < end else None)
            else:
                out.append(last[1] if (end - last[0]).total_seconds() <= carry else None)
        return out

    def fill_periods(self, samples: list[tuple[datetime, Any]], period_s: float) -> list[Any]:
        """Per window, the value of the latest period that overlaps it; a sample's ts is the end of its period."""
        period = timedelta(seconds=period_s)
        out: list[Any] = [None] * len(self.windows)
        for ts, value in samples:  # sorted by ts, so a window across a period edge ends up with the later period
            for start in self.starts(self.slot_start(ts - period), ts):
                if (k := self.index(start)) is not None:
                    out[k] = value
        return out

    @staticmethod
    def sample_period(times: list[datetime]) -> float | None:
        return min((g for a, b in pairwise(sorted(times)) if (g := (b - a).total_seconds()) > 0), default=None)


class PerWindowWriter:
    """Writes per-time-window.csv from client-requests.csv, step-metadata.json and the step's raw fetcher files."""

    TIMES = ("started", "t_load_up", "t_load_down", "ended")

    def __init__(self, host: Host, deployment: Deployment):
        self.host = host
        self.deployment = deployment
        self.periods = {f.name: f.period_s for f in host.fetchers.all() if f.period_s}  # fetchers whose samples are per-period

    def write(self, step_dir: Path) -> list[dict[str, Any]]:
        """Replaces the file and returns its rows (values, not CSV cells)."""
        # The step's own settings, not the current ak-bench.yaml's, which can change between steps
        metadata = json.loads((step_dir / "step-metadata.json").read_text())
        started, t_load_up, t_load_down, ended = (KeyedCsv.parse_ts(metadata[k]) for k in self.TIMES)
        # Carry limit of a polled series: the fetcher's poll interval in the step
        polled = {f.name: metadata["poll_intervals_s"].get(f.name) for f in self.host.fetchers.during_step}
        grid = WindowGrid(started, ended, metadata["time_window_s"])
        columns = {
            "window_start": [start for start, _ in grid.windows],
            "step_part": self._parts(grid, started, t_load_up, t_load_down, ended),
            **self._client_columns(grid, ClientRequests.read(step_dir)),
        }
        columns |= self._queue_columns(step_dir, grid, polled)
        columns |= ScalingCollector(self.host, self.deployment, polled, self.periods).columns(step_dir, grid)
        columns |= ResourceCollector(self.host, self.deployment, polled, self.periods).columns(step_dir, grid)
        rows = [{c: values[k] for c, values in columns.items()} for k in range(len(grid.windows))]
        KeyedCsv(step_dir / "per-time-window.csv", list(columns), ["window_start"]).replace(rows)
        return rows

    @staticmethod
    def _client_columns(grid: WindowGrid, requests: list[dict[str, Any]]) -> dict[str, list[Any]]:
        w = grid.w
        sent = grid.bucket((r["sent"], r) for r in requests)
        ok = grid.bucket((r["complete"], r["latency_s"]) for r in requests if r["status"] == RequestStatus.OK)
        errors = grid.bucket((r["settled"], r) for r in requests if r["status"] == RequestStatus.ERROR)
        timeouts = grid.bucket((r["settled"], r) for r in requests if r["status"] == RequestStatus.TIMEOUT)
        latency = [percentiles(latencies) for latencies in ok]
        return {
            "tx_per_s": [len(b) / w for b in sent],
            "rx_per_s": [len(b) / w for b in ok],
            "errors": [len(b) for b in errors],
            "timeouts": [len(b) for b in timeouts],
            **{f"latency_{p}": [pct[p] for pct in latency] for p in latency[0]},
        }

    def _queue_columns(self, step_dir: Path, grid: WindowGrid, polled: dict[str, float | None]) -> dict[str, list[Any]]:
        fetchers = [f.name for f in self.host.fetchers.in_step_lists(QueueDepthFetcher)]
        columns: dict[str, list[Any]] = {}
        for queue in self.deployment.queues:
            for fetcher in fetchers:
                columns[f"{queue}.waiting.{fetcher}"] = columns[f"{queue}.in_flight.{fetcher}"] = [None] * len(grid.windows)
        series = KeyedCsv(step_dir / "queue-depth.csv", [], []).series(
            lambda r: (r["queue"], r["fetcher"]), lambda r: (int(r["waiting"]), int(r["in_flight"]))
        )
        for (queue, fetcher), samples in series.items():
            filled = grid.fill(samples, polled.get(fetcher), self.periods.get(fetcher))
            columns[f"{queue}.waiting.{fetcher}"] = [v and v[0] for v in filled]
            columns[f"{queue}.in_flight.{fetcher}"] = [v and v[1] for v in filled]
        return columns

    @staticmethod
    def _parts(grid: WindowGrid, started: datetime, t_load_up: datetime, t_load_down: datetime, ended: datetime) -> list[str]:
        """Per window, its step part (before / load / cooldown): the one that covers most of it, but the window the load starts in is load."""
        parts = {
            "before": (started, t_load_up),  # load starts at the first send, not where the before window ends
            "load": (t_load_up, t_load_down),
            "cooldown": (t_load_down, ended),
        }
        load_start = grid.slot_start(t_load_up)
        out = []
        for start, end in grid.windows:
            overlap = {part: min(end, b) - max(start, a) for part, (a, b) in parts.items()}
            out.append("load" if start == load_start else max(overlap, key=overlap.__getitem__))
        return out
