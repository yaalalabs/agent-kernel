from datetime import datetime, timedelta

from ak_bench.time_grid import EPOCH, TimeGrid


class DelayedPeriods:
    """Window rules for a metric that is published `delay_s` late, on a grid of `period_s` since the epoch."""

    def __init__(self, period_s: int, delay_s: float):
        self.period_s = period_s
        self.delay_s = delay_s
        self.grid = TimeGrid(EPOCH, period_s)

    def window(self, start: datetime, end: datetime, now: datetime) -> tuple[datetime, datetime]:
        """(read_start, known_until): known_until = floor(min(end, now - delay_s)); read_start = min(floor(start), known_until - period_s)."""
        known_until = self.grid.slot_start(min(end, now - timedelta(seconds=self.delay_s)))
        return min(self.grid.slot_start(start), known_until - self.grid.size), known_until

    def starts(self, read_start: datetime, known_until: datetime) -> list[datetime]:
        """Every period start in [read_start, known_until)."""
        return self.grid.starts(read_start, known_until)
