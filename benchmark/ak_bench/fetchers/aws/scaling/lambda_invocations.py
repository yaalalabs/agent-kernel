import re
from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.common.open_spans import OpenSpans
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo
from ak_bench.results.common.keyed_csv import KeyedCsv


class LambdaInvocationsScalingInfoFetcher(ScalingInfoFetcher):
    """The `running` count per tier at each change: the invocations whose START line is written and END line is not yet."""

    name = "aws.lambda_invocations"
    count_types = frozenset({"running"})
    holds_value = True
    QUERY = 'fields @timestamp, @message | filter @message like "START RequestId: " or @message like "END RequestId: "'
    LINE = re.compile(r"^(START|END) RequestId: (\S+)")

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        info = ScalingInfo()
        if not deployment.resources:
            return info
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        for tier in deployment.resources:
            # no invocation runs longer than the tier's timeout, so reading that far on both sides of the step gives every
            # line paired with one inside it: a line still without its pair is a lost line, logged as an error
            timeout = timedelta(seconds=deployment.settings["tiers"][tier]["timeout_s"])
            read_end = min(end + timeout, self._now())
            spans = self._spans(insights.query([deployment.logs[tier]], self.QUERY, start - timeout, read_end))
            for request_id, (opened, closed) in sorted(spans.items(), key=lambda item: item[1][0] or item[1][1]):
                if opened is None and closed >= start:  # an END before the step can belong to a START before the read
                    info.errors.append(f"{tier}: invocation {request_id} has an END line at {KeyedCsv.cell(closed)} but no START line")
                elif closed is None and opened < end and opened + timeout <= read_end:  # else it may still be running
                    info.errors.append(f"{tier}: invocation {request_id} has a START line at {KeyedCsv.cell(opened)} but no END line")
            info.samples += [CountSample(ts, tier, "running", n) for ts, n in OpenSpans.counts(spans.values(), start, end)]
        return info

    def _spans(self, rows: list[dict[str, str]]) -> dict[str, list[datetime | None]]:
        """{request id: [START time, END time]}, None for a line not read; a repeated line keeps the earliest START and the latest END."""
        spans: dict[str, list[datetime | None]] = {}
        for row in rows:
            match = self.LINE.match(row.get("@message", ""))
            if match is None:  # an app line that happens to hold the words
                continue
            kind, request_id = match.groups()
            t = LogsInsights.parse_time(row["@timestamp"])
            span = spans.setdefault(request_id, [None, None])
            if kind == "START":
                span[0] = min(span[0] or t, t)
            else:
                span[1] = max(span[1] or t, t)
        return spans

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
