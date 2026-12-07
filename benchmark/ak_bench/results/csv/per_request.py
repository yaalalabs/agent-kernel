from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from agentkernel.core import TraceStage

from ak_bench.fetchers.core.trace import TraceFetcher
from ak_bench.load.driver.base import ClientDriver
from ak_bench.load.records import RequestRecord
from ak_bench.results.common.keyed_csv import KeyedCsv

REQUEST_PATH_STAGES = [s for s in TraceStage if s not in (TraceStage.RESPONSE_POLL_START, TraceStage.RESPONSE_FOUND)]
CLIENT_RECEIVED = "CLIENT_RECEIVED"
DURATION_STAGES = [*(s.value for s in REQUEST_PATH_STAGES), CLIENT_RECEIVED]  # the <STAGE>_s columns, in order


class ClientRequests:
    """client-requests.csv: what the client saw of each request, written by `step`, read by the CSV writers in `plot`."""

    FILE = "client-requests.csv"
    COLUMNS: ClassVar[list[str]] = [
        "request_id",
        "session_id",
        "user_id",
        "scheduled_send",
        "sent",
        "first_chunk",
        "complete",
        "latency_s",
        "status",
        "settled",
        "error",
    ]
    TIMES = ("scheduled_send", "sent", "first_chunk", "complete", "settled")

    @classmethod
    def write(cls, step_dir: Path, records: list[RequestRecord]) -> None:
        """Replaces client-requests.csv with one row per request."""
        # Microseconds, so `plot` puts each request in the same time window the step's own clock would
        rows = ({c: KeyedCsv.cell(getattr(r, c), "microseconds") for c in cls.COLUMNS} for r in records)
        KeyedCsv(step_dir / cls.FILE, cls.COLUMNS).replace(rows)

    @classmethod
    def read(cls, step_dir: Path) -> list[dict[str, Any]]:
        """The rows with times as datetimes and latency_s as a float (None when empty)."""
        rows = KeyedCsv(step_dir / cls.FILE, []).read()
        for row in rows:
            row |= {c: KeyedCsv.parse_ts(row[c]) for c in cls.TIMES}
            row["latency_s"] = float(row["latency_s"]) if row["latency_s"] else None
        return rows


class PerRequestWriter:
    """Joins client-requests.csv to the stage-timestamps CSVs by request id and writes per-request.csv."""

    COLUMNS: ClassVar[list[str]] = [
        "request_id",
        "session_id",
        "user_id",
        "scheduled_send",
        "sent",
        "first_chunk",
        "complete",
        "latency_s",
        "status",
        *(f"{s}_ts" for s in REQUEST_PATH_STAGES),
        *(f"{s}_s" for s in DURATION_STAGES),
    ]

    def __init__(self, driver_cls: type[ClientDriver]):
        self.chain = driver_cls.trace_stages

    def write(self, step_dir: Path) -> list[dict[str, Any]]:
        """Replaces per-request.csv and returns its rows (datetimes and floats, not CSV cells)."""
        stages: dict[str, dict[str, datetime]] = defaultdict(dict)
        for row in KeyedCsv.family_rows(step_dir, TraceFetcher.family_file):
            stages[row["request_id"]][row["stage"]] = KeyedCsv.parse_ts(row["ts"])
        rows = [self._row(r, stages.get(r["request_id"], {})) for r in ClientRequests.read(step_dir)]
        KeyedCsv(step_dir / "per-request.csv", self.COLUMNS).replace(rows)
        return rows

    def _row(self, r: dict[str, Any], ts: dict[str, datetime]) -> dict[str, Any]:
        row = {
            **r,  # the client columns; replace() writes only COLUMNS, so settled and error stay out of the file
            **{f"{s}_ts": ts.get(s) for s in REQUEST_PATH_STAGES},
            **{f"{s}_s": None for s in DURATION_STAGES},
        }
        # Each duration is previous point -> this point along [client sent] + the driver's stages + [client complete]
        points = [r["sent"], *(ts.get(s) for s in self.chain), r["complete"]]
        names = [*self.chain, CLIENT_RECEIVED]
        for name, before, after in zip(names, points, points[1:], strict=False):
            if before is not None and after is not None:
                row[f"{name}_s"] = (after - before).total_seconds()
        return row
