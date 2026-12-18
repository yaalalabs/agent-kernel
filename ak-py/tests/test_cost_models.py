"""The cost models (#954, spec.md "Models"): validation, the key record's plaintext, page totals and the usage cursor."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from agentkernel.core.util.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from agentkernel.cost import Budget, KeyRecord, ModelUsage, UsageCursor, UsageQuery, UsageReport, UserKey

START, END = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 8, tzinfo=UTC)
SECRET = "sk-ak-the-real-key-value"


def _query(**overrides) -> UsageQuery:
    return UsageQuery(**({"user_id": "iss|alice", "start": START, "end": END} | overrides))


def _row(cost, input_tokens=10, output_tokens=20) -> ModelUsage:
    return ModelUsage(user_id="iss|alice", input_tokens=input_tokens, output_tokens=output_tokens, cost=cost, currency="USD", timestamp=START)


def test_the_package_loads_without_the_cost_extra():
    """`agentkernel.cost` must import in a deployment without httpx, litellm or cryptography loaded."""
    code = (
        "import sys, agentkernel.cost as c; c.UsageQuery; c.AttributionResolver; "
        "print(sorted(m for m in ('httpx', 'litellm', 'cryptography') if m in sys.modules))"
    )
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "[]"


class TestBudget:
    @pytest.mark.parametrize("max_budget", [0, -5])
    def test_a_budget_must_be_positive(self, max_budget):
        with pytest.raises(ValidationError, match="max_budget"):
            Budget(max_budget=max_budget, duration="30d")

    def test_a_budget_is_frozen(self):
        with pytest.raises(ValidationError):
            Budget(max_budget=10, duration="30d").max_budget = 20


class TestKeys:
    def test_the_key_never_shows_in_repr_or_str(self):
        for model in (UserKey(key=SECRET, alias="ak-1"), KeyRecord(key=SECRET, alias="ak-1", active=False)):
            assert SECRET not in repr(model) and SECRET not in str(model)

    def test_the_plaintext_round_trip_keeps_the_real_key_not_the_mask(self):
        record = KeyRecord(key=SECRET, alias="ak-1", active=False)
        plaintext = record.to_plaintext()
        assert SECRET.encode() in plaintext and b"**" not in plaintext
        restored = KeyRecord.from_plaintext(plaintext)
        assert (restored.key.get_secret_value(), restored.alias, restored.active) == (SECRET, "ak-1", False)


class TestUsageQuery:
    @pytest.mark.parametrize("ids", [{"user_id": "u"}, {"session_id": "s"}, {"request_id": "r"}])
    def test_any_one_id_is_enough(self, ids):
        assert UsageQuery(**ids, start=START, end=END)

    def test_at_least_one_id_is_required(self):
        with pytest.raises(ValidationError, match="needs a user_id, a session_id or a request_id"):
            UsageQuery(start=START, end=END)

    @pytest.mark.parametrize("end", [START, START - timedelta(seconds=1)])
    def test_start_must_be_before_end(self, end):
        with pytest.raises(ValidationError, match="start must be before its end"):
            _query(end=end)

    def test_naive_datetimes_are_read_as_utc_and_aware_ones_converted(self):
        query = _query(start=datetime(2026, 12, 1), end=datetime(2026, 12, 8, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))))
        assert (query.start, query.end) == (START, END)

    @pytest.mark.parametrize(
        "limit, expected", [(None, DEFAULT_PAGE_SIZE), (0, DEFAULT_PAGE_SIZE), (-3, DEFAULT_PAGE_SIZE), (7, 7), (10_000, MAX_PAGE_SIZE)]
    )
    def test_the_limit_is_clamped(self, limit, expected):
        assert _query(limit=limit).limit == expected

    @pytest.mark.parametrize("limit, expected", [("5", 5), ("500", MAX_PAGE_SIZE), ("0", DEFAULT_PAGE_SIZE)])
    def test_a_limit_from_a_query_string_is_parsed_before_it_is_clamped(self, limit, expected):
        assert _query(limit=limit).limit == expected

    def test_a_limit_that_is_not_a_number_is_a_validation_error(self):
        with pytest.raises(ValidationError, match="limit"):
            _query(limit="abc")

    def test_the_default_limit(self):
        assert _query().limit == DEFAULT_PAGE_SIZE


class TestUsageReport:
    def test_totals_cover_the_page_and_unpriced_rows_add_nothing(self):
        rows = [_row(Decimal("0.25")), _row(None, input_tokens=None), _row(Decimal("0"), output_tokens=None)]
        report = UsageReport.from_rows(_query(), "USD", rows, next_position=None)
        assert (report.cost, report.input_tokens, report.output_tokens, report.unpriced_requests) == (Decimal("0.25"), 20, 40, 1)
        assert report.rows == rows and report.next_cursor is None

    def test_an_empty_page_has_zero_totals(self):
        report = UsageReport.from_rows(_query(), "USD", [], next_position=None)
        assert (report.cost, report.input_tokens, report.unpriced_requests) == (Decimal(0), 0, 0)

    def test_the_next_cursor_keeps_the_first_pages_window(self):
        report = UsageReport.from_rows(_query(), "USD", [_row(Decimal("1"))], next_position="2")
        assert UsageCursor.decode(report.next_cursor) == UsageCursor(start=START, end=END, position="2")


class TestUsageCursor:
    def test_it_round_trips(self):
        cursor = UsageCursor(start=START, end=END, position="2026-12-08T09:10:48.221311+00:00|01a254eb")
        assert UsageCursor.decode(cursor.encode()) == cursor

    @pytest.mark.parametrize("bad", ["", "not-base64!!", "eyJub3QiOiAiYSBjdXJzb3IifQ==", "bnVsbA=="])
    def test_anything_else_is_a_value_error(self, bad):
        with pytest.raises(ValueError, match="Invalid usage cursor"):
            UsageCursor.decode(bad)
