from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agentkernel.core import TraceStage

from ak_bench.fetchers.core.base import BaseFetcher
from ak_bench.results.common.keyed_csv import KeyedCsv


@dataclass
class TraceInfo:
    stages: dict[str, dict[TraceStage, datetime]] = field(default_factory=dict)  # {request_id: {stage: ts}}


class TraceFetcher(BaseFetcher[TraceInfo]):
    result_type = TraceInfo
    family_file = "stage-timestamps"

    def store(self, result: TraceInfo, results: Path) -> None:
        KeyedCsv(self.csv_path(results), ["request_id", "stage", "ts"]).append(
            {"request_id": request_id, "stage": stage, "ts": ts} for request_id, stages in result.stages.items() for stage, ts in stages.items()
        )
