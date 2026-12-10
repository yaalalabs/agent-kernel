import itertools
import random

import pytest

from ak_bench.load.schedule import BurstSchedule, SteadySchedule


def test_burst_is_one_offset_per_client():
    assert BurstSchedule().plans(3) == [[0.0], [0.0], [0.0]]


def test_steady_next_send_is_previous_scheduled_plus_gap():
    (offsets,) = SteadySchedule(1, 5, 60, random.Random(7)).plans(1)
    replay, expected, t = random.Random(7), [], 0.0
    while (t := t + replay.uniform(1, 5)) <= 65:
        expected.append(t)
    assert offsets == [x for x in expected if x <= expected[0] + 60]
    assert all(1 <= b - a <= 5 for a, b in itertools.pairwise(offsets))


def test_steady_first_send_waits_a_gap():
    plans = SteadySchedule(3, 5, 60, random.Random(1)).plans(1000)
    assert all(3 <= plan[0] <= 5 for plan in plans)
    # spread over the gap range, not all at one moment
    assert max(plan[0] for plan in plans) - min(plan[0] for plan in plans) > 1.5


def test_steady_load_time_counts_from_the_first_send():
    plans = SteadySchedule(1, 5, 60, random.Random(3)).plans(50)
    first = min(plan[0] for plan in plans)
    assert max(t for plan in plans for t in plan) <= first + 60
    assert max(t for plan in plans for t in plan) > first + 55  # the load runs to its end, no gap before t_load_down


def test_steady_min_equal_max_gives_fixed_interval():
    assert SteadySchedule(1, 1, 5, random.Random()).plans(1) == [pytest.approx([1, 2, 3, 4, 5, 6])]


def test_steady_clients_draw_different_gaps():
    first, second = SteadySchedule(1, 5, 60, random.Random(3)).plans(2)
    assert first != second
