import csv
import io
import json
import os
import threading
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar


class KeyedCsv:
    """A CSV file whose rows are appended or replaced as a whole; thread-safe within the process."""

    _locks: ClassVar[dict[Path, threading.Lock]] = {}
    _locks_guard: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, path: Path, columns: list[str]):
        self.path = Path(path)
        self.columns = columns

    @staticmethod
    def cell(value: Any, timespec: str = "milliseconds") -> str:
        """Datetimes as ISO 8601 UTC with milliseconds (or the given timespec) and Z, None as empty, dicts as compact JSON."""
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat(timespec=timespec).replace("+00:00", "Z")
        if isinstance(value, dict):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))
        return str(value)

    def append(self, rows: Iterable[dict[str, Any]]) -> None:
        """Adds rows at the end in one write, without reading the file; a new file gets its header first (through a temp file)."""
        new = [{c: self.cell(row.get(c)) for c in self.columns} for row in rows]
        if not new:
            return
        with self._lock():
            if not self.path.exists():
                self._write(new)
                return
            out = io.StringIO()
            csv.DictWriter(out, fieldnames=self.columns).writerows(new)
            # shortcut: not a temp-file write, so a crash mid-write can leave a cut last line; use a write-ahead file if that is ever seen
            with self.path.open("a", newline="") as f:
                f.write(out.getvalue())

    def replace(self, rows: Iterable[dict[str, Any]]) -> None:
        """Writes exactly these rows (the header even with none), dropping whatever the file held."""
        new = [{c: self.cell(row.get(c)) for c in self.columns} for row in rows]
        with self._lock():
            self._write(new)

    def read(self) -> list[dict[str, str]]:
        if not self.path.exists():
            return []
        with self.path.open(newline="") as f:
            return list(csv.DictReader(f))

    @staticmethod
    def family_rows(folder: Path, family_file: str) -> list[dict[str, str]]:
        """Rows of every fetcher's `<family_file>.<fetcher>.csv`, after an old shared `<family_file>.csv`'s rows of fetchers without one."""
        own = {p.name[len(family_file) + 1 : -len(".csv")]: KeyedCsv(p, []).read() for p in sorted(Path(folder).glob(f"{family_file}.*.csv"))}
        shared = [r for r in KeyedCsv(Path(folder) / f"{family_file}.csv", []).read() if r.get("fetcher", "") not in own]
        return shared + [r for rows in own.values() for r in rows]

    @staticmethod
    def series(
        rows: Iterable[dict[str, str]], key: Callable[[dict[str, str]], Hashable], value: Callable[[dict[str, str]], Any]
    ) -> dict[Any, list[tuple[datetime, Any]]]:
        """Long-form rows with a `ts` column as {key(row): [(ts, value(row))]}, in row order."""
        out: dict[Any, list[tuple[datetime, Any]]] = defaultdict(list)
        for row in rows:
            out[key(row)].append((KeyedCsv.parse_ts(row["ts"]), value(row)))
        return out

    @staticmethod
    def parse_ts(cell: str) -> datetime | None:
        """Reads back a datetime written by cell()."""
        return datetime.fromisoformat(cell) if cell else None

    def _write(self, rows: Iterable[dict[str, str]]) -> None:
        """Writes a temp file, then os.replace, so a stop mid-write leaves the previous complete file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=self.columns)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp, self.path)

    def _lock(self) -> threading.Lock:
        path = self.path.resolve()
        with self._locks_guard:
            return self._locks.setdefault(path, threading.Lock())
