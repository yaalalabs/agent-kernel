from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from ak_bench.errors import FetcherTypeError
from ak_bench.hosts.host import Deployment, RunInfo


class BaseFetcher[T](ABC):
    """Reads one kind of information about a deployment and stores it under the results folder."""

    name: str
    result_type: ClassVar[type]
    # Every value is stored and drawn at the time it describes, with the precision its source has: None = a point reading, true at ts itself
    # (per-time-window.csv row at ts); else a span value over the period_s seconds ending at ts (CloudWatch: 60, "11:01-11:02" saved as 11:02)
    period_s: float | None = None
    # True: each point reading is true until the next one (a count of open spans), so it is drawn as steps
    holds_value: ClassVar[bool] = False
    # True: its data belongs to one step, read over that step's range; False: to the whole run (cost)
    per_step: ClassVar[bool] = True
    # Its family's file name; each fetcher writes its own `<family_file>.<name>.csv`, so no two fetchers share a file
    family_file: ClassVar[str] = ""

    def __init__(self, poll_interval_s: float | None = None, settle_window_s: float = 0):
        self.poll_interval_s = poll_interval_s
        self.settle_window_s = settle_window_s

    @abstractmethod
    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> T: ...

    @abstractmethod
    def store(self, result: T, results: Path) -> None: ...

    def is_settled(self, now: T, start: T | None) -> bool:
        raise NotImplementedError

    def has_value(self, result: T) -> bool:
        return True

    def errors(self, result: T) -> list[str]:
        """Problems the fetcher found in the source data; the harness logs each as an error, they are never stored."""
        return []

    def has_data_after(self, result: T, t: datetime) -> bool:
        """Whether the result already has data from t or later; a live reading always does, a late source (CloudWatch) may not yet."""
        return True

    def fetch_and_store(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime, results: Path, replace: bool = False) -> T:
        """Reads, then stores; `replace` first deletes this fetcher's file from an earlier read of the folder, only once this read succeeded."""
        result = self.fetch(run, deployment, start, end)
        if not isinstance(result, self.result_type):
            raise FetcherTypeError(f"fetcher '{self.name}': fetch() returned {type(result).__name__}, expected {self.result_type.__name__}")
        if replace:
            self.clear(results)
        self.store(result, results)
        return result

    def csv_path(self, results: Path) -> Path:
        """This fetcher's own CSV in the folder."""
        return results / f"{self.family_file}.{self.name}.csv"

    def clear(self, results: Path) -> None:
        """Deletes this fetcher's CSV in the folder, if an earlier read wrote one."""
        self.csv_path(results).unlink(missing_ok=True)
