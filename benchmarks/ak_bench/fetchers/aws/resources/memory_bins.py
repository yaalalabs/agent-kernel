from datetime import timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.core.resources import ResourceSample, ResourceUsageFetcher


class MemoryBinsResourceFetcher(ResourceUsageFetcher):
    """Shared shape of the Lambda memory fetchers: a Logs Insights query reduced per log stream × bin(), one row -> four samples."""

    metrics = frozenset({("mem_mb", "max"), ("mem_mb", "avg"), ("mem_pct", "max"), ("mem_pct", "avg")})

    def __init__(self, clients: AwsClients, bin_s: int = 60, **kwargs):
        # bin() caps a seconds value at 60 (bin(300s) runs as 60 s), so the bin is written in minutes, which cap at 60
        if bin_s < 60 or bin_s > 3600 or bin_s % 60:
            raise ValueError(f"bin_s must be whole minutes from 60 to 3600, got {bin_s}")
        super().__init__(**kwargs)
        self.clients = clients
        self.bin_s = self.period_s = bin_s  # each sample describes the bin before its ts, so the graph draws it there

    @property
    def bin_clause(self) -> str:
        return f"bin({self.bin_s // 60}m) as period"

    def row_samples(
        self, row: dict[str, str], tier: str, worker: str | None, mem_mb: tuple[float, float], mem_pct: tuple[float, float]
    ) -> list[ResourceSample]:
        """Four samples of one row, `mem_mb` / `mem_pct` given as (max, avg); ts = the bin's end, when its values are known."""
        ts = LogsInsights.parse_time(row["period"]) + timedelta(seconds=self.bin_s)
        return [
            ResourceSample(ts, tier, worker, metric, stat, value)
            for metric, values in (("mem_mb", mem_mb), ("mem_pct", mem_pct))
            for stat, value in zip(("max", "avg"), values, strict=True)
        ]
