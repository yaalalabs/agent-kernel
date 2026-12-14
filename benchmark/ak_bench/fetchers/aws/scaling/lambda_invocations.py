import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from ak_bench.fetchers.aws.common.cloudwatch_logs import LogsInsights
from ak_bench.fetchers.aws.common.session import AwsClients
from ak_bench.fetchers.common.open_spans import OpenSpans
from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo
from ak_bench.results.common.keyed_csv import KeyedCsv

Span = tuple[datetime | None, datetime | None]


class LambdaInvocationsScalingInfoFetcher(ScalingInfoFetcher):
    """The approximate `running` count per tier at each change: the invocations whose worker is taken (its INIT, then START to END)."""

    name = "aws.lambda_invocations"
    count_types = frozenset({"running"})
    holds_value = True
    QUERY = (
        "fields @timestamp, @message, @logStream"
        ' | filter @message like "START RequestId: " or @message like "END RequestId: "'
        ' or @message like "REPORT RequestId: " or @message like "INIT_REPORT" or @message like "INIT_START"'
    )

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        info = ScalingInfo()
        if not deployment.resources:
            return info
        insights = LogsInsights(self.clients.get("logs", deployment.settings["region"]))
        for tier in deployment.resources:
            timeout = timedelta(seconds=deployment.settings["tiers"][tier]["timeout_s"])
            # nothing outside the step is read: a line pair cut by the step edge is normal there, not a lost line
            streams: dict[str, list[dict[str, str]]] = {}
            for row in insights.query([deployment.logs[tier]], self.QUERY, start, end):
                streams.setdefault(row.get("@logStream", ""), []).append(row)
            spans: list[Span] = []
            for stream, rows in streams.items():
                stream_spans, errors = LambdaLogStream(stream, rows).spans(start, end, timeout)
                spans += stream_spans
                info.errors += [f"{tier}: {error}" for error in errors]
            info.samples += [CountSample(ts, tier, "running", n) for ts, n in OpenSpans.counts(spans, start, end)]
        return info


@dataclass
class Request:
    """One invocation on a log stream, from the lines of it that were read."""

    request_id: str
    started: datetime | None = None  # earliest START (a repeated START keeps the earliest)
    ended: datetime | None = None  # latest END
    reported: datetime | None = None  # REPORT time, a backup END when the END line is lost
    busy_ms: float | None = None  # REPORT's Duration + Init Duration

    @property
    def closed(self) -> datetime | None:
        return self.ended or self.reported

    @property
    def seen(self) -> datetime:
        return min(t for t in (self.started, self.ended, self.reported) if t is not None)


class LambdaLogStream:
    """The lines of one log stream (one worker, one request at a time) and the busy spans they show."""

    LINE = re.compile(r"^(START|END) RequestId: (\S+)")
    REPORT = re.compile(r"^REPORT RequestId: (\S+)\s+Duration: ([\d.]+) ms")
    INIT = re.compile(r"Init Duration: ([\d.]+) ms")
    INIT_REPORT = re.compile(r"^INIT_REPORT Init Duration: ([\d.]+) ms")
    PHASE_INIT = re.compile(r"\bPhase: init\b")
    INIT_START = re.compile(r"^INIT_START ")
    # Lambda's 10 s init limit plus slack for the line times: a longer INIT_START-to-START gap is a worker Lambda started
    # ahead of any request (a spare), whose init and idle time AWS doesn't count
    INIT_LIMIT = timedelta(seconds=12)

    def __init__(self, stream: str, rows: list[dict[str, str]]):
        self.stream = stream
        requests: dict[str, Request] = {}
        init_starts: list[datetime] = []
        failed: list[tuple[datetime, float]] = []
        for row in sorted(rows, key=lambda row: row["@timestamp"]):
            message, t = row.get("@message", ""), LogsInsights.parse_time(row["@timestamp"])
            if self.INIT_START.match(message):
                init_starts.append(t)
            elif (match := self.INIT_REPORT.match(message)) is not None:
                if self.PHASE_INIT.search(message):  # a Phase: invoke re-run init is already inside the request's Duration
                    failed.append((t, float(match[1])))
            elif (match := self.REPORT.match(message)) is not None:
                request = requests.setdefault(match[1], Request(match[1]))
                init = self.INIT.search(message)
                request.reported, request.busy_ms = t, float(match[2]) + (float(init[1]) if init else 0)
            elif (match := self.LINE.match(message)) is not None:  # else an app line that happens to hold the words
                kind, request_id = match.groups()
                request = requests.setdefault(request_id, Request(request_id))
                if kind == "START":
                    request.started = min(request.started or t, t)
                else:
                    request.ended = max(request.ended or t, t)
        # shortcut: requests are keyed by id, so an async retry reusing its id on the same stream merges into one; our
        # tiers are API Gateway (sync) and SQS (a new id each time), key by occurrence if an async tier is added
        self.requests = sorted(requests.values(), key=lambda request: request.seen)
        # only the stream's first boot: an init line after its first request line is an init run again inside a request
        first = self.requests[0].seen if self.requests else None
        boot_starts = [t for t in init_starts if first is None or t <= first]
        self.init_start = boot_starts[0] if boot_starts else None
        self.failed_inits = [(t, ms) for t, ms in failed if first is None or t <= first]

    def spans(self, start: datetime, end: datetime, timeout: timedelta) -> tuple[list[Span], list[str]]:
        """The busy spans (None = open from the step start / to the step end) and the lost-line errors of this worker."""
        if not self.requests:
            return self._booting(end, timeout)
        spans: list[Span] = []
        errors: list[str] = []
        for i, request in enumerate(self.requests):
            first, closed = i == 0, request.closed
            if request.started is None and not first:  # the first on its stream started before the step: not an error
                line = "an END" if request.ended else "a REPORT"
                errors.append(f"invocation {request.request_id} has {line} line at {KeyedCsv.cell(closed)} but no START line")
                if request.busy_ms is None:  # no telling when it began: not counted
                    continue
            if request.busy_ms is not None:
                # REPORT holds the request's whole wait (its init too) and leaves out a spare worker's idle time; an init
                # that failed before it is in its own INIT_REPORT line
                waited = request.busy_ms + (sum(ms for _, ms in self.failed_inits) if first else 0)
                since = closed - timedelta(milliseconds=waited)
                spans.append((min(request.started or since, since), closed))
                continue
            opened = self._boot_start(request.started) if first else request.started
            if closed is not None:  # REPORT just after the step end, or lost
                spans.append((opened, closed))
            elif i + 1 < len(self.requests):  # the worker runs one request at a time: the next one shows its END was lost
                errors.append(f"invocation {request.request_id} has a START line at {KeyedCsv.cell(request.started)} but no END line")
                spans.append((opened, self.requests[i + 1].seen))
            else:  # still running at the step end
                spans.append((opened, None))
        return spans, errors

    def _boot_start(self, started: datetime | None) -> datetime | None:
        """When the first request's worker began booting, else its START; only used when its REPORT isn't read."""
        if started is None:
            return None
        # Lambda runs the request right after a failed init, so there's no idle gap to leave out
        booted = [t - timedelta(milliseconds=ms) for t, ms in self.failed_inits]
        # shortcut: image functions log no INIT_START, so an image cold start unfinished at the step end opens at its START
        # (up to ~10 s of init not counted); only REPORT's Init Duration shows it, which comes after the step end
        if self.init_start is not None and started - self.init_start <= self.INIT_LIMIT:
            booted.append(self.init_start)
        return min([started, *booted])

    def _booting(self, end: datetime, timeout: timedelta) -> tuple[list[Span], list[str]]:
        """A worker with no request line read: booting at the step end, a spare, or a failed init that got no request."""
        booted: list[datetime] = []
        if self.init_start is not None and end - self.init_start <= self.INIT_LIMIT:  # older: a spare, not counted
            booted.append(self.init_start)
        errors: list[str] = []
        if self.failed_inits:
            # the init run again inside the request can take up to the timeout before its START
            last = self.failed_inits[-1][0]
            if end - last <= timeout:
                booted.append(self.failed_inits[0][0] - timedelta(milliseconds=self.failed_inits[0][1]))
            else:  # a lost START, or a spare whose init failed
                errors.append(f"log stream {self.stream} has an INIT_REPORT line at {KeyedCsv.cell(last)} but no REPORT line after it")
        return ([(min(booted), None)] if booted else []), errors
