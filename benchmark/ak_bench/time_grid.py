from datetime import UTC, datetime, timedelta

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class TimeGrid:
    """Equal time slots counted from a start time; a time belongs to the slot it falls in."""

    def __init__(self, start: datetime, size_s: float):
        self.start = start
        # timedelta arithmetic is exact in microseconds; float seconds would put a boundary time in the slot before it
        self.size = timedelta(seconds=size_s)

    def slot(self, t: datetime) -> int:
        """The number of the slot t is in (negative before start)."""
        return (t - self.start) // self.size

    def slot_start(self, t: datetime) -> datetime:
        """Where the slot t is in starts."""
        return self.start + self.slot(t) * self.size

    def starts(self, a: datetime, b: datetime) -> list[datetime]:
        """Every slot start from a (included) up to b (left out)."""
        first, end = -((self.start - a) // self.size), -((self.start - b) // self.size)  # the first slot starting at or after each time
        return [self.start + k * self.size for k in range(first, end)]
