from datetime import UTC, datetime, timedelta

import boto3
import pytest
from botocore.stub import Stubber

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights, LogsInsightsLimitError

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)  # a multiple of 60 s since the epoch
GROUPS = ["/aws/lambda/a", "/aws/lambda/b"]
LIMIT = LogsInsights.ROW_LIMIT


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def rows(n: int, tag: str = "r") -> list:
    return [[{"field": "v", "value": f"{tag}{i}"}, {"field": "@ptr", "value": "p"}] for i in range(n)]


@pytest.fixture
def stub():
    client = boto3.client("logs", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def expect(
    stub, lo, hi, results, matched=None, statuses=("Complete",), query="fields v", seconds=None, page_size=None, pages_read=None, end_token=False
):
    """One StartQuery for [lo, hi), its GetQueryResults polls, then one call per further page of `page_size` rows.

    `seconds` = expected (startTime, endTime), else lo / hi in whole seconds. `pages_read` = how many pages the code is
    expected to ask for (default all); `end_token` = the last page still carries a token.
    """
    start_s, end_s = seconds or (int(lo.timestamp()), int(hi.timestamp()))
    qid = f"q-{ms(lo)}-{ms(hi)}"
    stub.add_response(
        "start_query",
        {"queryId": qid},
        {
            "logGroupNames": GROUPS,
            "startTime": start_s,
            "endTime": end_s,
            "queryString": f"filter toMillis(@timestamp) >= {ms(lo)} and toMillis(@timestamp) < {ms(hi)} | {query}",
            "limit": LIMIT,
            "queryLanguage": "CWLI",
        },
    )
    size = page_size or max(len(results), 1)
    pages = [results[i : i + size] for i in range(0, len(results), size)] or [[]]
    stats = {"recordsMatched": float(len(results) if matched is None else matched)}
    for status in statuses[:-1]:
        stub.add_response("get_query_results", {"status": status, "results": [], "statistics": stats}, {"queryId": qid, "maxItems": LIMIT})
    for i, page in enumerate(pages[:pages_read]):
        response = {"status": statuses[-1], "results": page, "statistics": stats}
        if i + 1 < len(pages) or end_token:
            response["nextToken"] = f"t{i + 1}"
        stub.add_response("get_query_results", response, {"queryId": qid, "maxItems": LIMIT} | ({"nextToken": f"t{i}"} if i else {}))


def values(result):
    return [r["v"] for r in result]


def test_one_run_filters_exact_range_and_drops_ptr(stub):
    lo, hi = at(0.25), at(60.5)
    t0 = int(T0.timestamp())
    expect(stub, lo, hi, rows(2), seconds=(t0, t0 + 61))  # rounded out: [10:00:00, 10:01:01]
    result = LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", lo, hi)
    assert result == [{"v": "r0"}, {"v": "r1"}]


def test_cut_off_result_split_by_records_matched(stub):
    expect(stub, at(0), at(90), rows(LIMIT), matched=25_000)
    # ceil(25,000 / 10,000) = 3 sub-ranges whose filters chain [0,30) [30,60) [60,90)
    expect(stub, at(0), at(30), rows(1, "a"))
    expect(stub, at(30), at(60), rows(1, "b"))
    expect(stub, at(60), at(90), rows(1, "c"))
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(90))) == ["a0", "b0", "c0"]


def test_split_points_on_align_s_multiples(stub):
    query = "stats count(*) by bin(60s)"
    expect(stub, at(0), at(300), rows(LIMIT), query=query)
    # midpoint 150 s floored to 120 s, so no 60 s bin is cut in two
    expect(stub, at(0), at(120), rows(1, "a"), query=query)
    expect(stub, at(120), at(300), rows(1, "b"), query=query)
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, query, at(0), at(300), align_s=60)) == ["a0", "b0"]


@pytest.mark.parametrize(("lo", "hi"), [(at(0), at(119)), (at(30), at(70))], ids=["midpoint-floors-to-start", "unaligned-start"])
def test_split_clamped_to_bin_boundary_inside_range(stub, lo, hi):
    # the equal-width point floors to a bin edge at or before lo; the one edge inside, 60 s, is used instead
    query = "stats count(*) by bin(60s)"
    expect(stub, lo, hi, rows(LIMIT), query=query)
    expect(stub, lo, at(60), rows(1, "a"), query=query)
    expect(stub, at(60), hi, rows(1, "b"), query=query)
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, query, lo, hi, align_s=60)) == ["a0", "b0"]


def test_every_page_read_until_no_next_token(stub):
    expect(stub, at(0), at(60), rows(2500), page_size=1000)
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))) == [f"r{i}" for i in range(2500)]


def test_pages_adding_up_to_the_limit_split(stub):
    expect(stub, at(0), at(60), rows(LIMIT), matched=15_000, page_size=1000)
    expect(stub, at(0), at(30), rows(1, "a"))
    expect(stub, at(30), at(60), rows(1, "b"))
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))) == ["a0", "b0"]


def test_paging_stops_on_empty_page_with_token(stub):
    # pages: 1,000 rows, then an empty page that still hands back a token; no third call is made
    expect(stub, at(0), at(60), rows(1000), page_size=1000, end_token=True)
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": [], "nextToken": "t2"},
        {"queryId": f"q-{ms(at(0))}-{ms(at(60))}", "maxItems": LIMIT, "nextToken": "t1"},
    )
    assert len(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))) == 1000


def test_paging_stops_at_the_limit(stub):
    # 12 pages of 1,000 offered (limit ignored); only 10 are read, then the range is split
    expect(stub, at(0), at(60), rows(12_000), matched=12_000, page_size=1000, pages_read=10)
    expect(stub, at(0), at(30), rows(1, "a"))
    expect(stub, at(30), at(60), rows(1, "b"))
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))) == ["a0", "b0"]


def test_sub_range_still_at_limit_split_again(stub):
    expect(stub, at(0), at(4), rows(LIMIT))
    expect(stub, at(0), at(2), rows(LIMIT))
    expect(stub, at(0), at(1), rows(1, "a"))
    expect(stub, at(1), at(2), rows(1, "b"))
    expect(stub, at(2), at(4), rows(1, "c"))
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(4))) == ["a0", "b0", "c0"]


@pytest.mark.parametrize(("hi", "align_s"), [(at(60), 60), (at(1), None)], ids=["one-bin", "one-second"])
def test_range_that_cannot_split_raises(stub, hi, align_s):
    query = "stats count(*) by bin(60s)" if align_s else "fields v"
    expect(stub, at(0), hi, rows(LIMIT), query=query)
    with pytest.raises(LogsInsightsLimitError, match="can't be split further"):
        LogsInsights(stub.client, poll_s=0).query(GROUPS, query, at(0), hi, align_s=align_s)


def test_failed_query_raises(stub):
    expect(stub, at(0), at(60), [], statuses=("Failed",))
    with pytest.raises(RuntimeError, match="status Failed"):
        LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))


def test_running_polled_until_complete(stub):
    expect(stub, at(0), at(60), rows(1), statuses=("Scheduled", "Running", "Complete"))
    assert values(LogsInsights(stub.client, poll_s=0).query(GROUPS, "fields v", at(0), at(60))) == ["r0"]
