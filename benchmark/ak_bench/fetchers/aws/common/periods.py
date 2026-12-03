import math
from datetime import UTC, datetime, timedelta


class DelayedPeriods:
    """Window rules for a metric that is published `delay_s` late, on a grid of `period_s` since the epoch."""

    def __init__(self, period_s: int, delay_s: float):
        self.period_s = period_s
        self.delay_s = delay_s

    def window(self, start: datetime, end: datetime, now: datetime) -> tuple[datetime, datetime]:
        """(read_start, known_until): known_until = floor(min(end, now - delay_s)); read_start = min(floor(start), known_until - period_s)."""
        known_until = self._floor(min(end, now - timedelta(seconds=self.delay_s)))
        return min(self._floor(start), known_until - timedelta(seconds=self.period_s)), known_until

    def starts(self, read_start: datetime, known_until: datetime) -> list[datetime]:
        """Every period start in [read_start, known_until)."""
        step = timedelta(seconds=self.period_s)
        return [read_start + i * step for i in range(math.ceil((known_until - read_start) / step))]

    def _floor(self, t: datetime) -> datetime:
        return datetime.fromtimestamp(t.timestamp() // self.period_s * self.period_s, UTC)
