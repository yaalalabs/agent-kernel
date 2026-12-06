from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from ak_bench.fetchers.core.base import BaseFetcher
from ak_bench.results.common.keyed_csv import KeyedCsv


@dataclass
class CostItem:
    period_start: datetime
    period_end: datetime
    service: str
    usd: float
    metric: str


@dataclass
class CostInfo:
    items: list[CostItem] = field(default_factory=list)


class CostFetcher(BaseFetcher[CostInfo]):
    result_type = CostInfo
    per_step = False

    def store(self, result: CostInfo, results: Path) -> None:
        KeyedCsv(
            results / "cost.csv",
            ["period_start", "period_end", "service", "usd", "metric", "fetcher"],
            ["period_start", "period_end", "service", "metric", "fetcher"],
        ).upsert({**asdict(item), "fetcher": self.name} for item in result.items)
