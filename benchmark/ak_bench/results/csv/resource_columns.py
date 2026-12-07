from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import fmean
from typing import TYPE_CHECKING, Any

from ak_bench.fetchers.core.resources import ResourceUsageFetcher
from ak_bench.hosts.host import Deployment, Host
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.percentiles import percentiles

if TYPE_CHECKING:
    from ak_bench.results.csv.per_window import WindowGrid


class ResourceCollector:
    """CPU / memory columns from the resource-usage CSVs, per tier × metric × stat × fetcher.

    A `value` series (one value per worker) gives p0..p100 over the workers; a `min` / `avg` / `max` series gives one
    column, combined as min of min, mean of avg, max of max.
    """

    def __init__(self, host: Host, deployment: Deployment, periods: dict[str, float]):
        self.host = host
        self.deployment = deployment
        self.periods = periods

    def columns(self, step_dir: Path, grid: WindowGrid) -> dict[str, dict[datetime, Any]]:
        """{column: {row time: value}}: the workers' values of one moment (or period) combined on its row."""
        columns: dict[str, dict[datetime, Any]] = {c: {} for c in self._declared()}
        for (tier, metric, stat, fetcher), workers in self._series(step_dir).items():
            at_time: dict[datetime, list[float]] = defaultdict(list)
            for samples in workers.values():
                for ts, value in grid.place(samples, self.periods.get(fetcher)).items():
                    at_time[ts].append(value)
            for ts, values in at_time.items():
                for column, value in self._combine(tier, metric, stat, fetcher, values).items():
                    columns.setdefault(column, {})[ts] = value
        return columns

    def _declared(self) -> list[str]:
        """Columns laid out from the host and deployment, so a fetcher that stored nothing still has its empty columns."""
        return [
            column
            for f in self.host.fetchers.in_step_lists(ResourceUsageFetcher)
            for tier in self.deployment.resources
            for metric, stat in sorted(f.metrics)
            for column in self._combine(tier, metric, stat, f.name, [])
        ]

    @staticmethod
    def _series(step_dir: Path) -> dict[tuple, dict[str, list[tuple[datetime, float]]]]:
        """{(tier, metric, stat, fetcher): {worker: [(ts, value)]}}."""
        rows = KeyedCsv.series(
            KeyedCsv.family_rows(step_dir, ResourceUsageFetcher.family_file),
            lambda r: (r["tier"], r["metric"], r["stat"], r["fetcher"], r["worker"]),
            lambda r: float(r["value"]),
        )
        out: dict[tuple, dict[str, list[tuple[datetime, float]]]] = defaultdict(dict)
        for (*series, worker), samples in rows.items():
            out[tuple(series)][worker] = samples
        return out

    @staticmethod
    def _combine(tier: str, metric: str, stat: str, fetcher: str, values: list[float]) -> dict[str, float | None]:
        if stat == "value":
            return {f"{tier}.{metric}.{p}.{fetcher}": v for p, v in percentiles(values).items()}
        # shortcut: a stat other than min / max is averaged; add its rule here if a fetcher gives one (e.g. sum)
        combine = {"min": min, "max": max}.get(stat, fmean)
        return {f"{tier}.{metric}.{stat}.{fetcher}": combine(values) if values else None}
