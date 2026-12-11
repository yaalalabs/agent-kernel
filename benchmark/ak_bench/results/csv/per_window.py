import json
from collections.abc import Iterable
from datetime import datetime, timedelta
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

    def __init__(self, started: datetime, ended: datetime, window_s: float):
        super().__init__(started, window_s)
        self.w = window_s
        self.ended = ended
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

    def place(self, samples: Iterable[tuple[datetime, Any]], period_s: float | None) -> dict[datetime, Any]:
        """Each sample at the time it describes: a point reading at its ts, a span value at its period start (clipped to the step start); outside the step left out."""
        out = {}
        for ts, value in samples:
            if period_s is None:
                if self.start <= ts <= self.ended:
                    out[ts] = value
            elif ts > self.start and (at := max(ts - timedelta(seconds=period_s), self.start)) < self.ended:
                out[at] = value
        return out


class PerWindowWriter:
    """Writes per-time-window.csv from client-requests.csv, step-metadata.json and the step's raw fetcher files."""

    TIMES = ("started", "t_load_up", "t_load_down", "ended")

    def __init__(self, host: Host, deployment: Deployment):
        self.host = host
        self.deployment = deployment
        self.periods = {f.name: f.period_s for f in host.fetchers.all() if f.period_s}  # fetchers whose samples are per-period

    def write(self, step_dir: Path) -> list[dict[str, Any]]:
        """Replaces the file and returns its rows (values, not CSV cells): one per window start and one per reading time."""
        # The step's own settings, not the current ak-bench.yaml's, which can change between steps
        metadata = json.loads((step_dir / "step-metadata.json").read_text())
        times = [KeyedCsv.parse_ts(metadata[k]) for k in self.TIMES]
        # steps recorded before the rename have time_window_s
        grid = WindowGrid(times[0], times[-1], metadata.get("throughput_latency_window_s", metadata.get("time_window_s")))
        windows = {"step_part": self._parts(grid, *times), **self._client_columns(grid, ClientRequests.read(step_dir))}
        rows = {start: {"ts": start, "window_start": start} | {c: v[k] for c, v in windows.items()} for k, (start, _) in enumerate(grid.windows)}
        readings = self._queue_columns(step_dir, grid)
        readings |= ScalingCollector(self.host, self.deployment, self.periods).columns(step_dir, grid)
        readings |= ResourceCollector(self.host, self.deployment, self.periods).columns(step_dir, grid)
        for column, cells in readings.items():
            for ts, value in cells.items():  # a reading on a window edge shares the window's row
                rows.setdefault(ts, {"ts": ts, "step_part": self._part_at(ts, times[1], times[2])})[column] = value
        header = ["ts", "window_start", *windows, *readings]
        out = [{c: row.get(c) for c in header} for _, row in sorted(rows.items())]
        KeyedCsv(step_dir / "per-time-window.csv", header).replace(out)
        return out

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

    def _queue_columns(self, step_dir: Path, grid: WindowGrid) -> dict[str, dict[datetime, Any]]:
        fetchers = [f.name for f in self.host.fetchers.in_step_lists(QueueDepthFetcher)]
        columns: dict[str, dict[datetime, Any]] = {}
        for queue in self.deployment.queues:
            for fetcher in fetchers:
                columns[f"{queue}.waiting.{fetcher}"] = columns[f"{queue}.in_flight.{fetcher}"] = {}
        series = KeyedCsv.series(
            KeyedCsv.family_rows(step_dir, QueueDepthFetcher.family_file),
            lambda r: (r["queue"], r["fetcher"]),
            lambda r: (int(r["waiting"]), int(r["in_flight"])),
        )
        for (queue, fetcher), samples in series.items():
            placed = grid.place(samples, self.periods.get(fetcher))
            columns[f"{queue}.waiting.{fetcher}"] = {ts: v[0] for ts, v in placed.items()}
            columns[f"{queue}.in_flight.{fetcher}"] = {ts: v[1] for ts, v in placed.items()}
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

    @staticmethod
    def _part_at(ts: datetime, t_load_up: datetime, t_load_down: datetime) -> str:
        """The step part a reading's time falls in."""
        return "before" if ts < t_load_up else "load" if ts < t_load_down else "cooldown"
