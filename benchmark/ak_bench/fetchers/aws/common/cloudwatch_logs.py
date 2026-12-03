import math
import time
from datetime import UTC, datetime
from itertools import pairwise

from botocore.client import BaseClient


class LogsInsightsLimitError(RuntimeError):
    """A range that can't be split further still hits the row limit."""


class LogsInsights:
    """Runs a Logs Insights query over an exact half-open range, splitting the range when a result is cut off."""

    ROW_LIMIT = 10_000
    PENDING = ("Scheduled", "Running")

    def __init__(self, client: BaseClient, poll_s: float = 1.0):
        self.client = client
        self.poll_s = poll_s

    def query(self, log_groups: list[str], query: str, start: datetime, end: datetime, align_s: int | None = None) -> list[dict[str, str]]:
        """Rows of `query` for events with start <= @timestamp < end; `align_s` is the query's bin() size, so a split never cuts a bin."""
        rows, matched = self._run(log_groups, query, start, end)
        if len(rows) < self.ROW_LIMIT:
            return rows
        points = self._split_points(start, end, max(2, math.ceil(matched / self.ROW_LIMIT)), align_s or 1)
        if not points:
            raise LogsInsightsLimitError(
                f"{self.ROW_LIMIT} rows from {log_groups} in [{start.isoformat()}, {end.isoformat()}), which can't be split further"
            )
        return [row for lo, hi in pairwise([start, *points, end]) for row in self.query(log_groups, query, lo, hi, align_s)]

    def _run(self, log_groups: list[str], query: str, start: datetime, end: datetime) -> tuple[list[dict[str, str]], float]:
        # StartQuery takes whole seconds, both ends inclusive; the toMillis filter makes the range exact and half-open
        query_id = self.client.start_query(
            logGroupNames=log_groups,
            startTime=math.floor(start.timestamp()),
            endTime=math.ceil(end.timestamp()),
            queryString=f"filter toMillis(@timestamp) >= {self._ms(start)} and toMillis(@timestamp) < {self._ms(end)} | {query}",
            limit=self.ROW_LIMIT,
            queryLanguage="CWLI",  # the row limit and result paging apply to Logs Insights QL only
        )["queryId"]
        while (response := self.client.get_query_results(queryId=query_id, maxItems=self.ROW_LIMIT))["status"] in self.PENDING:
            time.sleep(self.poll_s)
        if response["status"] != "Complete":
            raise RuntimeError(f"Logs Insights query {query_id} ended with status {response['status']}")
        matched, results = response["statistics"]["recordsMatched"], list(response["results"])
        # a page may hold fewer than maxItems rows: read pages until no nextToken is left. Stop early on an empty page
        # (a token handed back at the end would loop forever) or at ROW_LIMIT rows (the range gets split anyway).
        while (token := response.get("nextToken")) and response["results"] and len(results) < self.ROW_LIMIT:
            response = self.client.get_query_results(queryId=query_id, maxItems=self.ROW_LIMIT, nextToken=token)
            results += response["results"]
        return [{f["field"]: f["value"] for f in row if f["field"] != "@ptr"} for row in results], matched

    @staticmethod
    def _split_points(start: datetime, end: datetime, n: int, step: int) -> list[datetime]:
        """n - 1 equal-width points floored to multiples of `step` epoch seconds and clamped to the multiples strictly inside (start, end)."""
        first = (math.floor(start.timestamp() / step) + 1) * step  # smallest multiple > start
        last = (math.ceil(end.timestamp() / step) - 1) * step  # largest multiple < end
        if first > last:
            return []
        width = (end - start) / n
        targets = ((start + i * width).timestamp() // step * step for i in range(1, n))
        return sorted({datetime.fromtimestamp(min(max(t, first), last), UTC) for t in targets})

    @staticmethod
    def parse_time(value: str) -> datetime:
        """A timestamp field of a result row (`@timestamp`, a `bin()` value): "YYYY-MM-DD HH:MM:SS.mmm" in UTC."""
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=UTC)

    @staticmethod
    def _ms(t: datetime) -> int:
        return int(t.timestamp() * 1000)
