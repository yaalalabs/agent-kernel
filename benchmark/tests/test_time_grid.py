from datetime import UTC, datetime, timedelta

from ak_bench.time_grid import EPOCH, TimeGrid

T = datetime(2026, 11, 24, 10, 0, 0, 500_000, tzinfo=UTC)  # half a second off the epoch's minute grid


def at(seconds: float) -> datetime:
    return T + timedelta(seconds=seconds)


def test_the_slot_that_contains_a_time_gets_it():
    grid = TimeGrid(T, 1)
    assert [grid.slot(at(s)) for s in (0, 0.999999, 1, 30.6, -0.1)] == [0, 0, 1, 30, -1]
    assert grid.slot_start(at(30.6)) == at(30)
    assert grid.slot_start(at(-0.1)) == at(-1)


def test_boundary_time_is_exact_in_microseconds():
    grid = TimeGrid(T, 0.1)  # 0.3 / 0.1 is 2.999... in float seconds
    assert [grid.slot(at(k / 10)) for k in range(6)] == [0, 1, 2, 3, 4, 5]


def test_starts_lists_every_slot_start_in_the_half_open_range():
    grid = TimeGrid(T, 10)
    assert grid.starts(at(0), at(30)) == [at(0), at(10), at(20)]
    assert grid.starts(at(5), at(31)) == [at(10), at(20), at(30)]
    assert grid.starts(at(5), at(9)) == []
    assert grid.starts(at(30), at(0)) == []


def test_epoch_grid():
    grid = TimeGrid(EPOCH, 60)
    assert grid.slot_start(at(75)) == datetime(2026, 11, 24, 10, 1, tzinfo=UTC)
    assert grid.starts(at(0), at(120)) == [datetime(2026, 11, 24, 10, 1, tzinfo=UTC), datetime(2026, 11, 24, 10, 2, tzinfo=UTC)]
