import re
from datetime import UTC, datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.common.open_spans import OpenSpans
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo
from ak_bench.results.common.keyed_csv import KeyedCsv


class LambdaInvocationsScalingInfoFetcher(ScalingInfoFetcher):
    """The `running` count per tier at each change: the invocations whose worker is taken (its INIT, then START to END)."""

    name = "aws.lambda_invocations"
    count_types = frozenset({"running"})
    holds_value = True
    QUERY = (
        "fields @timestamp, @message, @logStream"
        ' | filter @message like "START RequestId: " or @message like "END RequestId: "'
        ' or @message like "REPORT RequestId: " or @message like "INIT_REPORT"'
    )
    LINE = re.compile(r"^(START|END) RequestId: (\S+)")
    REPORT = re.compile(r"^REPORT RequestId: (\S+)\s+Duration: ([\d.]+) ms")
    INIT = re.compile(r"Init Duration: ([\d.]+) ms")
    INIT_REPORT = re.compile(r"^INIT_REPORT Init Duration: ([\d.]+) ms")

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
            spans, inits_left = self._spans(insights.query([deployment.logs[tier]], self.QUERY, start - timeout, read_end))
            for request_id, (opened, closed, ms) in sorted(spans.items(), key=lambda item: item[1][0] or item[1][1]):
                if opened is None and closed >= start:  # an END before the step can belong to a START before the read
                    info.errors.append(f"{tier}: invocation {request_id} has an END line at {KeyedCsv.cell(closed)} but no START line")
                elif closed is None and opened < end and opened + timeout <= read_end:  # else it may still be running
                    info.errors.append(f"{tier}: invocation {request_id} has a START line at {KeyedCsv.cell(opened)} but no END line")
                elif closed is not None and ms is None and closed >= start and opened < end:
                    info.errors.append(
                        f"{tier}: invocation {request_id} has an END line at {KeyedCsv.cell(closed)} but no REPORT line, counted from its START line"
                    )
            for stream, t in inits_left:
                if t < end and t + timeout <= read_end:  # else its request's REPORT may still come
                    info.errors.append(f"{tier}: log stream {stream} has an INIT_REPORT line at {KeyedCsv.cell(t)} but no REPORT line after it")
            busy = [(self._taken_at(opened, closed, ms), closed) for opened, closed, ms in spans.values()]
            info.samples += [CountSample(ts, tier, "running", n) for ts, n in OpenSpans.counts(busy, start, end)]
        return info

    def _spans(self, rows: list[dict[str, str]]) -> tuple[dict[str, list], list[tuple[str, datetime]]]:
        """{request id: [START time, END time, busy ms from REPORT]} and the INIT_REPORT lines no REPORT took, as (log stream, time)."""
        spans: dict[str, list] = {}
        inits: dict[str, list[tuple[datetime, float]]] = {}  # INIT_REPORT lines per log stream, waiting for the stream's next REPORT
        for row in sorted(rows, key=lambda row: row["@timestamp"]):
            message, t, stream = row.get("@message", ""), LogsInsights.parse_time(row["@timestamp"]), row.get("@logStream", "")
            if (match := self.INIT_REPORT.match(message)) is not None:
                if "Phase: invoke" not in message:  # an init re-run inside the request is already in its REPORT Duration
                    inits.setdefault(stream, []).append((t, float(match[1])))
            elif (match := self.REPORT.match(message)) is not None:
                # one log stream is one worker: its INIT_REPORT (an init that timed out) is waited for by its next request
                init = self.INIT.search(message)
                waited = [ms for _, ms in inits.pop(stream, [])]
                spans.setdefault(match[1], [None, None, None])[2] = float(match[2]) + (float(init[1]) if init else 0) + sum(waited)
            elif (match := self.LINE.match(message)) is not None:  # else an app line that happens to hold the words
                kind, request_id = match.groups()
                span = spans.setdefault(request_id, [None, None, None])
                if kind == "START":
                    span[0] = min(span[0] or t, t)
                else:
                    span[1] = max(span[1] or t, t)
        # a REPORT whose START and END lie outside the read (at its edge) has no span to move
        spans = {request_id: span for request_id, span in spans.items() if span[0] or span[1]}
        return spans, [(stream, t) for stream, waiting in inits.items() for t, _ in waiting]

    @staticmethod
    def _taken_at(opened: datetime | None, closed: datetime | None, ms: float | None) -> datetime | None:
        """When the worker was taken: END minus all the REPORT says the request waited for, or its START if earlier (a repeated START)."""
        if closed is None or ms is None:
            return opened
        since = closed - timedelta(milliseconds=ms)
        return min(opened or since, since)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
