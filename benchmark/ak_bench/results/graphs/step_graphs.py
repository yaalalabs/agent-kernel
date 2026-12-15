import json
from bisect import bisect_right
from pathlib import Path

import matplotlib.pyplot as plt
import numpy
from matplotlib.figure import Figure

from ak_bench.config import TestType
from ak_bench.fetchers.core.queue_depth import QueueDepthFetcher
from ak_bench.fetchers.core.scaling import ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, Host
from ak_bench.results.common.keyed_csv import KeyedCsv
from ak_bench.results.common.percentiles import percentiles
from ak_bench.results.csv.per_request import DURATION_STAGES
from ak_bench.results.graphs.plots import AXIS, BOX_NOTE, DOT, INK2, MUTED, PCTS, SERIES, Plots

# Tier panels top to bottom in the request's path; a tier not listed goes after these
TIER_ORDER = ["rest_service", "request_handler", "runner", "response_handler"]


class Timeline:
    """per-time-window.csv on one time axis, in seconds from the step start (the first window row)."""

    def __init__(self, rows: list[dict[str, str]], host: Host, ended: str | None = None):
        # a folder `plot` can't rebuild keeps its old file: one row per window, no ts column
        self.rows = [r if r.get("ts") else r | {"ts": r["window_start"]} for r in rows]
        self.windows = [r for r in self.rows if r.get("window_start")]
        self.t0 = KeyedCsv.parse_ts(self.windows[0]["ts"]) if self.windows else None
        self.x = numpy.array([(KeyedCsv.parse_ts(r["ts"]) - self.t0).total_seconds() for r in self.rows]) if self.t0 else numpy.array([])
        self.wx = self.x[[bool(r.get("window_start")) for r in self.rows]] if self.t0 else numpy.array([])
        # the step's real end from step-metadata.json; without it, the last row's time
        self.end = (KeyedCsv.parse_ts(ended) - self.t0).total_seconds() if ended and self.t0 else float(self.x.max()) if len(self.x) else 0.0
        self.periods = {f.name: f.period_s for f in host.fetchers.all() if f.period_s}

    def series(self, column: str, fetcher: str) -> tuple[numpy.ndarray, numpy.ndarray]:
        """The rows where the column has a value, as (x, y): a point reading at its time, a span value flat across its period.

        A failed poll has no row, so the line joins the readings on either side of it (the failure is in the run log).
        """
        y = Plots.values(self.rows, column)
        x, y = self.x[numpy.isfinite(y)], y[numpy.isfinite(y)]
        if (period := self.periods.get(fetcher)) is not None:
            return self.spans(x, y, self.t0.timestamp() if self.t0 else 0.0, period, self.end)
        return x, y

    @staticmethod
    def spans(x: numpy.ndarray, y: numpy.ndarray, t0: float, period_s: float, end: float) -> tuple[numpy.ndarray, numpy.ndarray]:
        """Each value from its row to its period's end (the next edge of the epoch grid, clipped to `end`), a gap where periods don't touch."""
        ends = numpy.minimum((numpy.floor((t0 + x) / period_s + 1e-9) + 1) * period_s - t0, end)
        xs, ys = [], []
        for k, (a, b, v) in enumerate(zip(x, ends, y, strict=True)):
            xs += [a, b]
            ys += [v, v]
            if k + 1 < len(x) and x[k + 1] > b + 1e-9:
                xs.append(numpy.nan)
                ys.append(numpy.nan)
        return numpy.array(xs, dtype=float), numpy.array(ys, dtype=float)


class StepPlots(Plots):
    """The graphs of one step (`step-<N>/graphs/`), from its per-request.csv, per-time-window.csv and step-metadata.json."""

    def draw(self, step_dir: Path, test_type: str, host: Host, deployment: Deployment) -> None:
        requests = self.read(step_dir / "per-request.csv")
        meta = json.loads((step_dir / "step-metadata.json").read_text()) if (step_dir / "step-metadata.json").exists() else {}
        windows = Timeline(self.read(step_dir / "per-time-window.csv"), host, meta.get("ended"))
        graphs, name = step_dir / "graphs", f"{test_type}, {step_dir.name}"
        self.save(graphs / "01-stage-times.png", lambda: self._stage_times(requests, name), BOX_NOTE)
        self.save(
            graphs / "02-stage-breakdown.png",
            lambda: self._stage_breakdown(requests, name),
            "Fastest / slowest: the completed request with the lowest / highest latency; average: each stage's mean over the requests with every stage.",
        )
        timeline = self._steady_timeline if test_type == TestType.STEADY else self._burst_timeline
        self.save(
            graphs / "03-timeline.png",
            lambda: timeline(requests, windows, host, deployment, name),
            "Read top to bottom at the same moment. In flight = received, not yet deleted: a batch consumer deletes"
            " its messages only when the whole batch is done, so finished ones can still count.",
        )
        if test_type == TestType.STEADY:
            self.save(
                graphs / "04-every-request.png",
                lambda: self._every_request(meta, requests, windows, name),
                "Bands and line: percentiles of the requests sent in each window. Timed-out requests are drawn on the timeout line.",
            )
        self.save(
            graphs / "05-resource-usage.png", lambda: self._resource_usage(windows, host, deployment, name), "Same time axis as 03-timeline.png."
        )

    @staticmethod
    def stages(requests: list[dict[str, str]]) -> list[str]:
        """The duration stages with at least one value: the driver's chain, without the stages it never passes."""
        return [s for s in DURATION_STAGES if any(r.get(f"{s}_s") for r in requests)]

    def _stage_times(self, requests: list[dict[str, str]], name: str) -> Figure:
        fig, ax = plt.subplots(figsize=(9, 5))
        stages = self.stages(requests)
        self.boxes(ax, stages, [percentiles([float(r[f"{s}_s"]) for r in requests if r[f"{s}_s"]]) for s in stages])
        self.seconds_axis(ax)
        ax.set_ylabel("time from the previous point")
        ax.set_title(f"Stage times ({name}, {len(requests)} request{'s' * (len(requests) != 1)})")
        return fig

    def _stage_breakdown(self, requests: list[dict[str, str]], name: str) -> Figure:
        fig, ax = plt.subplots(figsize=(10, 4.2))
        stages = self.stages(requests)
        done = [r for r in requests if r["status"] == "ok" and r["latency_s"]]
        ax.set_title(f"Where the time goes, by TraceStage ({name})")
        self.no_data(ax, bool(done and stages))
        if done and stages:
            durations = numpy.array([[float(r[f"{s}_s"]) if r[f"{s}_s"] else numpy.nan for s in stages] for r in done])
            latency = [float(r["latency_s"]) for r in done]
            # Average only the requests that have every stage, so each stage averages the same requests and the bar adds up
            complete = durations[numpy.isfinite(durations).all(axis=1)]
            per_stage = numpy.nansum(durations, axis=0) / numpy.maximum(numpy.isfinite(durations).sum(axis=0), 1)
            average = complete.mean(axis=0) if len(complete) else per_stage
            rows = numpy.nan_to_num(numpy.vstack([durations[numpy.argmin(latency)], average, durations[numpy.argmax(latency)]]))
            left = numpy.zeros(3)
            for j, stage in enumerate(stages):
                color = AXIS if stage == stages[-1] else SERIES[j % len(SERIES)]
                ax.barh([2, 1, 0], rows[:, j], left=left, color=color, height=0.6, label=stage)
                left += rows[:, j]
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.15), ncol=4)
        ax.set_yticks([2, 1, 0], ["fastest request", "average request", "slowest request"])
        ax.set_xlabel("seconds")
        return fig

    def _count_panels(self, axes, tl: Timeline, host: Host, deployment: Deployment) -> None:
        """One worker panel per tier: each count type of each scaling fetcher as its own line."""
        scaling = [(ct, f) for f in host.fetchers.in_step_lists(ScalingInfoFetcher) for ct in sorted(f.count_types)]
        periods = sorted({f.period_s for _, f in scaling if f.period_s})
        for ax, tier in zip(axes, self._tiers(deployment), strict=True):
            lines = [tl.series(f"{tier}.{ct}.{f.name}", f.name) for ct, f in scaling]
            drawn = [y for _, y in lines]
            for i, ((ct, f), (xs, values)) in enumerate(zip(scaling, lines, strict=True)):
                color = SERIES[i % len(SERIES)]
                if f.period_s:  # flat across each period, no dots: one value per period, not per reading
                    ax.plot(xs, values, color=color, label=f"{ct} ({f.name}, one value per {f.period_s:g} s)")
                elif f.holds_value:  # held until the next change, no dots: one dot per change would smear
                    ax.plot(xs, values, color=color, label=f"{ct} ({f.name})", drawstyle="steps-post")
                else:
                    ax.plot(xs, values, color=color, label=f"{ct} ({f.name})", **DOT)
            if self.has_data(*drawn):
                for period_s in periods:
                    self._period_edges(ax, tl, period_s)
            ax.set_title(f"tier: {tier}" if tier else "no tiers", color=INK2)
            ax.set_ylabel("workers")
            self.no_data(ax, self.has_data(*drawn))
            if self.has_data(*drawn):
                self.zero_based(ax, drawn, integer=True)
                ax.legend(loc="upper right", ncol=2)

    @staticmethod
    def _tiers(deployment: Deployment) -> list[str]:
        """The deployment's tiers in TIER_ORDER, or [""] when it has none."""
        return sorted(deployment.resources, key=lambda t: TIER_ORDER.index(t) if t in TIER_ORDER else len(TIER_ORDER)) or [""]

    @staticmethod
    def _period_edges(ax, tl: Timeline, period_s: float) -> None:
        """A dotted line at each period edge (the epoch grid the fetchers bin on), so a period's value reads as one number for all of it."""
        if tl.t0 is None:
            return
        for edge in numpy.arange(-tl.t0.timestamp() % period_s, tl.end, period_s):
            ax.axvline(edge, color=MUTED, lw=0.8, ls=":", zorder=1)

    def _queue_panels(self, axes, tl: Timeline, host: Host, deployment: Deployment) -> None:
        """One panel per queue: waiting and in flight of each queue depth fetcher."""
        transports = host.fetchers.in_step_lists(QueueDepthFetcher)
        for ax, queue in zip(axes, deployment.queues, strict=True):
            drawn = []
            for i, (f, kind) in enumerate((f, k) for f in transports for k in ("waiting", "in_flight")):
                xs, values = tl.series(f"{queue}.{kind}.{f.name}", f.name)
                style = {"drawstyle": "steps-post"} if f.holds_value else DOT
                ax.plot(xs, values, color=SERIES[i % len(SERIES)], label=f"{kind} ({f.name})", **style)
                drawn.append(values)
            ax.set_ylabel(f"{queue} queue\n(messages)")
            self.no_data(ax, self.has_data(*drawn))
            if self.has_data(*drawn):
                self.zero_based(ax, drawn, integer=True)
                ax.legend(loc="upper right", ncol=2)

    def _steady_timeline(self, requests, windows, host: Host, deployment: Deployment, name: str) -> Figure:
        queues, tiers = list(deployment.queues), self._tiers(deployment)
        fig, axes = plt.subplots(2 + len(queues) + len(tiers), 1, figsize=(9, 2 * (2 + len(queues) + len(tiers))), sharex=True, squeeze=False)
        axes = axes[:, 0]
        x = windows.wx
        tx, rx = self.values(windows.windows, "tx_per_s"), self.values(windows.windows, "rx_per_s")
        axes[0].plot(x, tx, color=SERIES[0], label="Tx (sent/s)", **DOT)
        axes[0].plot(x, rx, color=SERIES[1], label="Rx (received/s)", **DOT)
        axes[0].set_ylabel("requests / s")
        self.no_data(axes[0], self.has_data(tx, rx))
        if self.has_data(tx, rx):
            self.zero_based(axes[0], [tx, rx])
            axes[0].legend(loc="upper right", ncol=2)
        latency = {p: self.values(windows.windows, f"latency_{p}") for p in PCTS}
        self.bands(axes[1], x, latency)
        self.seconds_axis(axes[1], headroom=4)  # about half a decade on top, so the legend stays off the bands
        axes[1].set_ylabel("latency per window")
        self.no_data(axes[1], self.has_data(*latency.values()))
        if self.has_data(*latency.values()):
            axes[1].legend(loc="upper right", ncol=4)
        self._queue_panels(axes[2 : 2 + len(queues)], windows, host, deployment)
        self._count_panels(axes[2 + len(queues) :], windows, host, deployment)
        self.shade_parts(axes, x, [w["step_part"] for w in windows.windows])
        axes[-1].set_xlabel("time (s from step start)")
        fig.suptitle(f"One step from start to end ({name})", x=0.01, ha="left", fontweight="bold")
        return fig

    def _burst_timeline(self, requests, windows, host: Host, deployment: Deployment, name: str) -> Figure:
        queues, tiers = list(deployment.queues), self._tiers(deployment)
        n = 1 + len(queues) + len(tiers)
        fig, axes = plt.subplots(n, 1, figsize=(9, 2.2 * n), sharex=True, squeeze=False)
        axes = axes[:, 0]
        start = windows.t0
        done = sorted((KeyedCsv.parse_ts(r["complete"]) - start).total_seconds() for r in requests if start and r["status"] == "ok" and r["complete"])
        axes[0].step([0.0, *done], range(len(done) + 1), where="post", color=SERIES[0])
        axes[0].axhline(len(requests), color=MUTED, lw=1, ls=":")
        timeouts = sum(r["status"] == "timeout" for r in requests)
        axes[0].set_title(f"N = {len(requests)} sent; {len(done)} answered, {timeouts} timed out", color=INK2, pad=14)  # room for the step-part names
        axes[0].set_ylabel("responses\nreceived so far")
        self.no_data(axes[0], bool(requests))
        self._queue_panels(axes[1 : 1 + len(queues)], windows, host, deployment)  # queues are read in burst too, so drawn too
        self._count_panels(axes[1 + len(queues) :], windows, host, deployment)
        self.shade_parts(axes, windows.wx, [w["step_part"] for w in windows.windows])
        axes[-1].set_xlabel("time (s from step start)")
        fig.suptitle(f"One burst step ({name})", x=0.01, ha="left", fontweight="bold")
        return fig

    def _every_request(self, meta: dict, requests, windows: Timeline, name: str) -> Figure:
        timeout = meta.get("client_timeout_s")
        fig, ax = plt.subplots(figsize=(9, 4.8))
        x, start = windows.wx, windows.t0
        ok = [r for r in requests if start and r["sent"] and r["latency_s"]]
        timed_out = [r for r in requests if start and r["sent"] and r["status"] == "timeout"]
        sent = lambda rows: [(KeyedCsv.parse_ts(r["sent"]) - start).total_seconds() for r in rows]
        ax.scatter(sent(ok), [float(r["latency_s"]) for r in ok], s=8, color=SERIES[0], alpha=0.6, linewidths=0, label="one request")
        if timeout is not None:
            ax.scatter(sent(timed_out), [timeout] * len(timed_out), s=28, marker="x", color=SERIES[7], label=f"timed out ({len(timed_out)})")
            if timed_out:  # drawn only when used: it would stretch the axis far above every answered request
                ax.axhline(timeout, color=MUTED, lw=1, ls=":")
        width = x[1] - x[0] if len(x) > 1 else 0.0
        self.bands(ax, x + width / 2, self.by_send_window(windows.windows, requests))
        self.seconds_axis(ax)
        ax.set_xlabel("send time (s from step start)")
        ax.set_ylabel("end-to-end latency")
        ax.set_title(f"Every request in one step ({name})")
        self.no_data(ax, bool(ok or timed_out))
        ax.legend(loc="upper right", ncol=3, markerscale=2)
        return fig

    @staticmethod
    def by_send_window(windows: list[dict[str, str]], requests: list[dict[str, str]]) -> dict[str, numpy.ndarray]:
        """Latency percentiles of the ok requests *sent* in each window (per-time-window.csv groups them by completion)."""
        starts = [KeyedCsv.parse_ts(w["ts"]) for w in windows]
        sent: list[list[float]] = [[] for _ in starts]
        for r in requests:
            if r["status"] == "ok" and r["sent"] and (k := bisect_right(starts, KeyedCsv.parse_ts(r["sent"])) - 1) >= 0:
                sent[k].append(float(r["latency_s"]))
        pcts = [percentiles(v) for v in sent]
        return {p: numpy.array([numpy.nan if q[p] is None else q[p] for q in pcts], dtype=float) for p in PCTS}

    def _resource_usage(self, windows: Timeline, host: Host, deployment: Deployment, name: str) -> Figure:
        fig, axes = self.resource_grid(self._tiers(deployment), host, windows.series)
        self.shade_parts(list(axes.flat), windows.wx, [w["step_part"] for w in windows.windows])
        for ax in axes[-1]:
            ax.set_xlabel("time (s from step start)")
        fig.suptitle(f"Resource usage over one step ({name})", x=0.01, ha="left", fontweight="bold")
        return fig
