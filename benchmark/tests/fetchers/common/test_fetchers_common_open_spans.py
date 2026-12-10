from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.common.open_spans import OpenSpans

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
END = T0 + timedelta(seconds=10)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def test_no_spans_give_zero_at_start_and_end():
    assert OpenSpans.counts([], T0, END) == [(T0, 0), (END, 0)]


def test_overlapping_spans_count_up_and_down_at_their_times():
    assert OpenSpans.counts([(at(1), at(5)), (at(2), at(4))], T0, END) == [(T0, 0), (at(1), 1), (at(2), 2), (at(4), 1), (at(5), 0), (END, 0)]


def test_span_opened_before_start_or_unseen_counts_from_start():
    assert OpenSpans.counts([(at(-3), at(2)), (None, at(4))], T0, END) == [(T0, 2), (at(2), 1), (at(4), 0), (END, 0)]


def test_span_never_closed_is_still_counted_at_end():
    assert OpenSpans.counts([(at(3), None), (at(4), at(12))], T0, END) == [(T0, 0), (at(3), 1), (at(4), 2), (END, 2)]


def test_spans_fully_outside_the_window_are_left_out():
    assert OpenSpans.counts([(at(-5), at(-1)), (at(-2), T0), (END, at(12)), (at(11), None)], T0, END) == [(T0, 0), (END, 0)]


def test_close_and_open_in_the_same_millisecond_give_one_sample_without_a_dip():
    assert OpenSpans.counts([(at(1), at(3)), (at(3), at(6))], T0, END) == [(T0, 0), (at(1), 1), (at(3), 1), (at(6), 0), (END, 0)]
