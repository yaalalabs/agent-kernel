from datetime import UTC, datetime, timedelta

import pytest

from ak_bench.fetchers.aws.common.periods import DelayedPeriods

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
PERIODS = DelayedPeriods(period_s=60, delay_s=120)


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


@pytest.mark.parametrize(
    ("start", "end", "now", "read_start", "known_until"),
    [
        (at(10), at(200), at(1000), at(0), at(180)),  # both ends floored to the minute grid
        (at(0), at(600), at(400), at(0), at(240)),  # clipped at floor(now - delay)
        (at(605), at(605), at(700), at(480), at(540)),  # short read moved back one period before known_until
    ],
    ids=["floors", "clips-at-now-minus-delay", "short-read-moved-back"],
)
def test_window(start, end, now, read_start, known_until):
    assert PERIODS.window(start, end, now) == (read_start, known_until)


def test_starts_lists_every_period_start():
    assert PERIODS.starts(at(0), at(180)) == [at(0), at(60), at(120)]
    assert PERIODS.starts(at(480), at(540)) == [at(480)]
