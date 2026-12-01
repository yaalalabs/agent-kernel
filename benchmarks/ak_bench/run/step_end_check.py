from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ak_bench.fetchers.core.info_fetcher import InfoFetcher
from ak_bench.run.fetcher_invoker import FetcherInvoker


@dataclass(frozen=True)
class StepEnd:
    at: datetime
    max_reached: bool


class StepEndCheck:
    """Decides when a step's cool-down ends: every request settled, then each cooldown_checks fetcher settled for its settle window."""

    LIST_NAME = "cooldown_checks"

    def __init__(self, checks: list[InfoFetcher], invoker: FetcherInvoker, all_settled: Callable[[], bool], lookback_s: float, max_cooldown_s: float):
        self.checks = checks
        self.invoker = invoker
        self.all_settled = all_settled
        self.lookback = timedelta(seconds=lookback_s)
        self.max_cooldown = timedelta(seconds=max_cooldown_s)
        self._start: dict[InfoFetcher, Any] = {}
        self._since: dict[InfoFetcher, datetime | None] = {f: None for f in checks}
        self.status = ""  # what the last poll saw, for progress lines

    def start(self, now: datetime) -> None:
        """Reads each check's starting value; a failed or empty read leaves it None (not met until the maximum cool-down)."""
        for f in self.checks:
            ok, result = self.invoker.fetch(f, self.LIST_NAME, now - self.lookback, now)
            if ok and not f.has_value(result):
                self.invoker.run_log.warning(f"{f.name}: no starting value")
            self._start[f] = result if ok and f.has_value(result) else None
            if self._start[f] is not None:  # a missing one is already logged as a warning or a fetcher error
                self.invoker.run_log.info(f"cool-down check {f.name}: starting value read")

    def poll(self, now: datetime, t_load_down: datetime) -> StepEnd | None:
        # Checked first, so the maximum ends the step even while a check keeps failing.
        if now - t_load_down >= self.max_cooldown:
            self.status = f"max cool-down of {self.max_cooldown.total_seconds():g} s reached"
            return StepEnd(now, max_reached=True)
        if not self.all_settled():
            self._reset(self.checks)
            self.status = "waiting for every request to settle; checks not read"
            return None
        notes = []
        for i, f in enumerate(self.checks):
            held = self._holds(f, now, t_load_down, notes)
            if not held:
                # Later checks are not read this poll, so their settle runs break too (a run means "held in every poll").
                self._reset(self.checks[i + 1 :])
                notes += [f"{later.name}: not read" for later in self.checks[i + 1 :]]
                self.status = "; ".join(notes)
                return None
        self.status = "; ".join(notes) + "; all checks held"
        return StepEnd(now, max_reached=False)

    def _holds(self, f: InfoFetcher, now: datetime, t_load_down: datetime, notes: list[str]) -> bool:
        """True when this check's read is from after the load, is settled, and has stayed settled for settle_window_s."""
        if self._start.get(f) is None:
            notes.append(f"{f.name}: no starting value, not met until the max cool-down")
            return False  # no starting value: not met until the maximum cool-down, whatever is_settled() would say
        ok, result = self.invoker.fetch(f, self.LIST_NAME, now - self.lookback, now)
        if ok and not f.has_value(result):
            self.invoker.run_log.warning(f"{f.name}: no value in cool-down read")
        if not ok or not f.has_value(result):
            self._since[f] = None
            notes.append(f"{f.name}: {'fetch failed' if not ok else 'no value'}")
            return False
        if not f.has_data_after(result, t_load_down):
            # Data still from before the load ended: "0 workers now == 0 at the start" would pass without seeing the load
            self._since[f] = None
            notes.append(f"{f.name}: newest data is from before the load ended")
            return False
        if not f.is_settled(result, self._start.get(f)):
            self._since[f] = None
            notes.append(f"{f.name}: not settled")
            return False
        self._since[f] = self._since[f] or now
        held_s = (now - self._since[f]).total_seconds()
        notes.append(f"{f.name}: settled, held {held_s:g}/{f.settle_window_s:g} s")
        return held_s >= f.settle_window_s

    def _reset(self, checks: list[InfoFetcher]) -> None:
        for f in checks:
            self._since[f] = None
