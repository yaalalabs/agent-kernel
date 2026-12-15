from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from itertools import accumulate


class OpenSpans:
    """How many spans are open at each moment, as one (ts, count) per change."""

    @staticmethod
    def counts(spans: Iterable[tuple[datetime | None, datetime | None]], start: datetime, end: datetime) -> list[tuple[datetime, int]]:
        """Spans (opened, closed) clipped to [start, end]; None opened = open from start, None closed = still open at end."""
        changes: Counter[datetime] = Counter({start: 0, end: 0})
        for opened, closed in spans:
            opened, closed = max(opened or start, start), min(closed or end, end)
            if opened < closed:
                changes[opened] += 1
                if closed < end:  # the sample at end is the count the window closes with, so spans open up to end stay counted
                    changes[closed] -= 1
        times = sorted(changes)
        # one sample per time, with the count after all its changes: a close and an open in the same millisecond show no dip
        return list(zip(times, accumulate(changes[t] for t in times), strict=True))
