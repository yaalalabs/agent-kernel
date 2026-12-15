---
name: ak-dev-bench-new-fetcher
description: >
  Step-by-step guide for adding a new fetcher to the ak-bench benchmark harness (benchmark/ak_bench/fetchers/):
  a new way to read worker counts, CPU / memory, queue depth, TRACE lines or cost from a platform (AWS, GCP, Azure,
  Kubernetes, a broker). Use this skill when a host needs data the existing fetchers don't read, e.g. a Cloud Run
  scaling fetcher, a Pub/Sub queue depth fetcher or a Kubernetes replica fetcher. Covers picking the family,
  writing fetch() only, timestamps and tiers, thread safety, naming, config, binding it to a host's lists, and
  cloud-free tests.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Adding a New Fetcher to ak-bench

A fetcher reads one kind of data from one platform source and returns its family's result type. Everything else
(storing, the cool-down check, CSV columns, graphs, when it runs) is already written. Read
`ak-dev-bench-architecture` first if you haven't.

Before writing a new class, check whether an existing **generic** fetcher covers it with new constructor
parameters: `CloudWatchMetricScalingInfoFetcher(namespace, metric, dimension)` serves any CloudWatch metric that counts
workers, and `CloudWatchMetricResourceFetcher(name, namespace, metrics, dimensions)` any CloudWatch CPU / memory metric
(e.g. `aws.ecs_service_metrics` on `AWS/ECS`, written in the `hosts/aws.py` comment). A new parameterisation is a
host-file line, not a new file.

## Step 0: Research the source (before any code)

Follow the workflow in `ak-dev-bench-architecture` (baseline, research rules, recording, when to ask). For a
fetcher, find out and compare, from the platform's official docs:

- **Every way the platform exposes this data**: control-plane API (describe / list calls), metrics service, logs
  (platform logs, structured performance events), events or activity history, an agent or sidecar, the billing
  export. List them all before choosing.
- **What each gives**, mapped to what the #786 design measures for this family: desired vs running counts, exact
  worker start / stop times (and extras such as image pull time), autoscaler decision times, per-worker vs per-tier
  values, CPU and memory as a % or absolute, which stats (max, avg, per worker), queue waiting vs in-flight.
  Prefer the source that gives the design's columns most exactly; a second source is worth binding when it adds
  something the first can't (e.g. ECS: live counts from the API plus exact decision times from scaling activities).
- **Time behaviour**: resolution (1 s, 60 s, ...), publish delay (how long until a period is complete), history and
  retention (can it be read after the step, or only live?), whether idle periods are missing or zero, whether
  values are approximate (SQS counts are).
  This decides the list (`during_step`, `after_all_steps`, `after_step` or `after_teardown`; see Step 5),
  `settle_window_s`, and the late-data clipping.
- **Limits and cost**: rate limits / quotas per call, page size and max ids per call, cost per call or per query
  (Logs Insights bills per GB scanned, metrics APIs per metric), so a 5 s poll over a long run stays affordable and
  under the quota.
- **Setup and permissions**: what must be enabled on the deployment (Container Insights, Lambda Insights layer,
  a metrics agent, log format) and the exact IAM / RBAC permissions the harness's caller needs. These go into the
  host's deployment folder and the README prerequisites.
- **Accuracy caveats** a reader of the graphs needs (sampling, aggregation, clock source); record them in the #786
  notes, never as checks in code.

Record the comparison, the choice and the rejected options with source links in
`docs/specs/786-benchmark-system/research/`, and the delays to measure on the first runs in the #786 design.

## Step 1: Pick the family

| The source gives | Subclass | `fetch()` returns |
|---|---|---|
| Worker counts (desired / running) and worker start / stop times | `ScalingInfoFetcher` (`fetchers/core/scaling.py`) | `ScalingInfo` |
| CPU / memory per worker or per tier | `ResourceUsageFetcher` (`fetchers/core/resources.py`) | `ResourceUsage` |
| AK `TRACE` lines (request-path stage timestamps) | `TraceFetcher` (`fetchers/core/trace.py`) | `TraceInfo` |
| Pipeline queue depth | `QueueDepthFetcher` (`fetchers/core/queue_depth.py`) | `QueueInfo` |
| Billed or estimated cost | `CostFetcher` (`fetchers/core/cost.py`) | `CostInfo` |

If the data fits none of them, stop: a new family changes `fetchers/core/`, `results/` and the #786 design. Raise
it as a design change, not a fetcher.

## Step 2: Put the file in the right folder

`benchmark/ak_bench/fetchers/<platform>/<family>/<source>.py`

- `<platform>` is the system the code **calls**, not where AK runs: SQS is `aws/queue_depth/sqs.py`; a Kubernetes
  replica fetcher is `kubernetes/scaling/deployment_replicas.py` and serves EKS, GKE and AKS; a Kafka lag reader is
  `kafka/queue_depth/...`.
- `<family>` is named like the `fetchers/core/` file: `scaling`, `resources`, `trace`, `queue_depth`, `cost`.
- The file name names the source (`ecs_api.py`, `cloudwatch_metric.py`), no `_scaling` suffix. The class name is full:
  `<Source><Family base>` (e.g. `EcsApiScalingInfoFetcher`, `SqsQueueDepthFetcher`, `CostExplorerCostFetcher`).
- Create a folder (with an empty `__init__.py`) only when you add its first file. Helpers shared by several fetchers
  of one platform (SDK session, a log-query helper) go in `<platform>/common/`, not in `core/`. Maths with no SDK and no
  I/O that any platform can use goes in `fetchers/common/`: a count of open spans (requests started, not yet ended,
  from any platform's request logs) uses `OpenSpans.counts` in `fetchers/common/open_spans.py`; the fetcher only pairs
  its own (start, end) spans.

## Step 3: Write the class

```python
from datetime import datetime, timedelta

from ak_bench.fetchers.core.scaling import CountSample, ScalingInfo, ScalingInfoFetcher
from ak_bench.hosts.host import Deployment, RunInfo


class AcaReplicasScalingInfoFetcher(ScalingInfoFetcher):
    """Running replica count of each Container App, from the Azure Monitor `Replicas` metric."""

    name = "azure.aca_replicas"                 # registry name: CSV columns and the fetchers.<name> config key
    count_types = frozenset({"running"})        # what samples it gives; must include "running" for cooldown_checks

    def __init__(self, client, period_s: int = 60, **kwargs):
        super().__init__(**kwargs)              # poll_interval_s, settle_window_s: set by the host, not here
        self._client = client
        self._period_s = period_s

    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo:
        info = ScalingInfo()
        for tier, res in deployment.resources.items():   # same calls for every tier; tag each row with the tier
            for ts, value in self._read(res["app"], start, end):
                info.samples.append(CountSample(ts + timedelta(seconds=self._period_s), tier, "running", int(value)))
        return info
```

Contract (`fetchers/core/base.py`):

- **Write `fetch()` only.** It reads and returns; it never writes files. Fetchers don't log: a problem found in the
  source data (e.g. a log line without its pair) goes in the result (`ScalingInfo.errors`, read by the family's
  `errors()`), and `FetcherInvoker` logs each as an `ERROR` line; the data is still stored. `store()`, `is_settled()`, `has_value()` and
  `fetch_and_store()` come from the family base. Returning another type is refused with `FetcherTypeError`.
- **`name`** is required and must be unique across the host: rows are keyed by it, so two fetchers with one name
  overwrite each other. `FetcherSchedule.validate` refuses a missing name and a duplicate one. Convention: `<platform>.<source>`, plus a suffix for a parameterised generic one
  (`aws.cloudwatch_metric.ConcurrentExecutions`). Set it as a class attribute, or in `__init__` when it depends on the
  parameters.
- **Window:** `fetch()` gets `(start, end)` from the list it is in (see the architecture skill). Read exactly that
  window when the source has history. A source with only a current value (SQS depth, a describe call) returns one
  sample at `end` and belongs in `during_step`.
- **Timestamps:** timezone-aware UTC `datetime`, with the precision the source has. Every value is stored and drawn at the time it describes, with the precision its source has. Never squeeze a value into wider time slots than its own: a sub-second reading stays sub-second, a per-minute value is drawn across its minute. Pick one of two kinds:
  - **Point reading** (`period_s = None`, the default): true at one moment (SQS queue depth). `per-time-window.csv`
    keeps it on its own row at its exact `ts`, never grouped into a window.
  - **Span value**: a value the source gives per period (a metric datapoint, a `bin()` row) gets `ts` = the **end**
    of the period, because it is only known once the period is over, and the fetcher sets `self.period_s` (a
    `BaseFetcher` attribute). `per-time-window.csv` puts it on the row at its period start (`ts - period_s`, clipped to
    the step start) and the graphs draw it flat across the whole period.
  - A fetcher that reads several workers in one read stamps them all with **one** `ts`, so they combine on one row
    (p0..p100, min / avg / max are taken over the values of one moment or period only).
  - **`holds_value = True`** (a `BaseFetcher` class flag, point readings only): each reading is true until the next
    one (a count of open spans, `aws.lambda_invocations`' approximate worker count), so the graphs draw it as steps, not slopes, and without dots.
- **Late data:** a source that publishes with a delay must not report a recent period as 0. Clip the read to
  `now - <delay>` (a constructor parameter with a measured default) so a missing recent period is left out, not zero
  (`DelayedPeriods` in `fetchers/aws/common/periods.py` does this on an epoch `TimeGrid`; use `TimeGrid`, never
  hand-written floor maths, for any period grid);
  a missing older period may be a real 0 if the source sends nothing when idle. When the clipped window is empty
  (the cool-down reads only the last `cooldown_lookback_s`), move `start` back so the latest known period is still
  returned; otherwise the check never gets a value. In `cooldown_checks`, the family's `has_data_after(result, t_load_down)`
  (scaling: every tier's newest sample is at or after the load end) keeps a delayed read from passing before the
  source has published the load; a new family with delayed data overrides `has_data_after()` the same way.
- **One sample per period, zeros included** for a fetcher that isn't polled (`after_step` etc.). Leaving idle periods
  out leaves a gap in a span-value line, and a point-reading line joins straight over it, hiding the idle time.
  Nothing is carried forward: a value fills only its own row. A failed poll stores nothing, so the point-reading line
  joins the readings on either side of it; the failure is an `ERROR` line in the run log.
- **Outside the steps the deployment can be empty.** `after-all-steps` or `post-run` on a deployment whose
  `deploy.sh` never finished passes `Deployment("", {}, {}, {}, {})`. A fetcher meant for `after_all_steps` / `after_teardown` (cost) should work from
  `run.deployment_id` alone, and every fetcher must cope with empty `resources` / `queues` / `logs` (return an empty
  result). See the
  `CloudWatchMetricScalingInfoFetcher` sketch in `docs/specs/786-benchmark-system/design.md` and
  `CloudWatchMetricResourceFetcher` (`fetchers/aws/resources/cloudwatch_metric.py`).
- **Tiers:** loop over `deployment.resources` (scaling, resources), `deployment.queues` (queue depth) or
  `deployment.logs` (trace / log-based). Read the ids from there, never build names from tier names. If you need a
  new id, it is a new key in the host's `deployment.json` (see `ak-dev-bench-new-host`).
- **Stateless and thread-safe.** The same object can be in a storing list plus `cooldown_checks` and in several hosts, and `fetch()` can run
  in two threads at once (a `during_step` poll and the cool-down check). No per-call state on `self`; share only
  thread-safe clients (boto3 clients are, boto3 `Session` objects are not).
- **No cloud call at construction.** Host bundles are built at import time of `hosts/<platform>.py`, which every
  command and test imports (CI has no credentials and no region). Constructing a fetcher must work offline. Note that
  `boto3.Session().client("ecs")` already fails without a region (`NoRegionError`), so the #786 sketches that create
  the client in `__init__` won't import in CI as written: create clients on first use (thread-safely, e.g. a
  lock-guarded cache in `<platform>/common/`) or pass the region in explicitly.
- **Errors:** let them raise. `FetcherInvoker` logs the failure to the run log and the run carries on with empty
  columns. Don't catch-and-return-empty: that hides a broken fetcher as "no data". Do handle pagination and API
  limits (e.g. `describe_tasks` takes 100 ARNs) inside `fetch()`.
- **Record and report only:** no thresholds, warnings about values, or retries that change the run.

Family-specific fields:

- `ScalingInfoFetcher`: `count_types` lists the `count_type`s it emits (`"running"`, `"desired"`). For
  `cooldown_checks` it must return a `running` sample for **every** tier on every read: `is_settled()` compares each
  tier's latest `running` with its starting value, so a tier missing from a read means "not settled". Declared types lay
  out empty columns when nothing was stored.
- `ResourceUsageFetcher`: `metrics = frozenset({(metric, stat), ...})`, e.g. `("cpu_pct", "max")`. `stat` is
  `value` (one value per worker → p0..p100 columns), or `min` / `avg` / `max` (one column). Another stat is
  averaged; give `results/csv/resource_columns.py` a rule for it if that's wrong. `worker=None` for tier-level values.
- `TraceFetcher`: parse lines with AK's `TraceLine.parse(line)` (`agentkernel.core`; `None` for a non-trace line),
  never your own regex; return
  `{request_id: {TraceStage: ts}}`. One trace fetcher per log backend, not per host.
- `QueueDepthFetcher`: `QueueDepth(ts, queue, waiting, in_flight)`, `queue` = the `deployment.queues` key
  (`input` / `output`). Return a sample for **every** queue on every read: a queue of the starting read missing from
  a later one means "not settled". Approximate broker counts need a `settle_window_s` in the host (SQS uses 60).
- `CostFetcher`: `CostItem(period_start, period_end, service, usd, metric)`. Filter by the tag
  `ak-bench-run-id = run.deployment_id`, which the deployment folder puts on every resource it creates.

## Step 4: Dependencies and config

- A new SDK goes into `benchmark/pyproject.toml` `dependencies` with a bounded range, then `uv lock`. Don't add a
  dependency for a few lines of HTTP.
- No new `ak-bench.yaml` keys for a fetcher. Its poll interval is `fetchers.<name>.poll_interval_s` when set, else
  the constructor `poll_interval_s` the host passes, else `fetchers.default`; other constructor parameters are set in
  the host file. A constructor `poll_interval_s` is only the host's default: `ak-bench.yaml` can still override it. If a value really must be
  configurable per run, raise it as a design change.

## Step 5: Bind it to a host

Add the object to **one** storing list of the host's `FetcherSchedule` in `hosts/<platform>.py` (see
`ak-dev-bench-new-host`), plus `cooldown_checks` if it decides when the cool-down ends. Place it where its data exists:

- current value only, no history (queue depth, running count) → `during_step` (and `cooldown_checks` if it can say "settled");
- history kept longer than the run, arriving within minutes (logs, most metrics) → `after_all_steps`: one wait at the end
  of the run instead of one per step; the fetcher's `per_step` flag says whether it is read per step or once;
- arrives in hours (cost, billing) → `after_teardown`, run by `post-run`;
- arrives late and is deleted quickly (sub-minute CloudWatch metrics, kept 3 h) → `after_step`;
- scaling or queue depth fetcher that should end the cool-down → `cooldown_checks` (scaling needs `"running"`).

Results need no change: columns and graphs are laid out from the host's lists by family.

**One fetcher per family per host.** A host binds at most one fetcher of each family: plot merges a family's CSVs
per request and stage, so a second one would overwrite the first. Keep alternatives written but unbound;
`FetcherSchedule.validate()` refuses two of one family.

**One CSV per fetcher, never shared.** Each fetcher writes only its own `<family>.<fetcher>.csv`; two fetchers must
never write the same CSV, or data is lost (a re-read deletes the fetcher's file). A fetcher is in **at most one
storing list** (`during_step`, `after_step`, `after_all_steps`, `after_teardown`): in two, the later list's re-read
deletes what the earlier one stored (a live-only source such as SQS loses the whole step's history).
`cooldown_checks` stores nothing, so a fetcher can also sit there. A source can't be stored from two lists: a second
fetcher of the same family is refused (one fetcher per family). `FetcherSchedule.validate()` refuses a fetcher in two storing lists before anything is deployed.

`per_step` (a `BaseFetcher` class flag) says whether the data belongs to one step (`True`, the default) or the whole
run (`False`). The family sets it (only `CostFetcher` is `False`); override it in the subclass only if this fetcher's
data differs from its family's. A whole-run fetcher can't sit in `during_step`, `cooldown_checks` or `after_step`
(`validate()` refuses it). In `after_all_steps` a per-step fetcher is called once per step over that step's range,
long after the step ended, so its late-data clipping must count everything that old as known.

## Step 6: Tests (cloud-free)

Put tests in `benchmark/tests/fetchers/<platform>/<family>/test_<platform>_<family>_<source>.py`. The file name
must be unique across `tests/` (the test folders have no `__init__.py`; `aws/scaling/` and `aws/resources/` both have
a `cloudwatch_metric.py`).

- Stub the SDK, never call it: `botocore.stub.Stubber` for boto3, or a fake client passed to the constructor. A
  recorded API response can live under `tests/fixtures/`.
- Cover: the request built from `deployment` (ids per tier, the window), the mapping to the result type (tier tags,
  period-end timestamps, late-data clipping, a missing period), pagination, and `fetch_and_store()` writing the
  family CSV into `tmp_path`.
- For a fetcher meant for `cooldown_checks`, add an `is_settled()` case through the family base with your result.
- Validation: a host with the fetcher passes `FetcherSchedule.validate()` (no `HostRefused`).
- Run `(cd benchmark && uv run pytest -q)` and `make lint-benchmark-check`.

## Step 7: Docs

- Add the fetcher to the host's row in the #786 Hosts table (`docs/specs/786-benchmark-system/design.md`) and, if
  you researched the source (delays, resolution, quotas), to its `research/` notes, verified against the official
  docs.
- If the fetcher needs a new id in `deployment.json`, document it in `benchmark/app/deploy/README.md`.

## Checklist

- [ ] Right family; file at `fetchers/<called platform>/<family>/<source>.py`
- [ ] Only `fetch()` written; returns the family type; `name` set and unique; `count_types` / `metrics` declared
- [ ] Loops over the deployment's tiers / queues / logs; timestamps UTC, period values at period end; late data clipped
- [ ] Stateless, thread-safe, no cloud call in `__init__`; errors raise
- [ ] Bound in one storing list where its data exists (plus `cooldown_checks` if needed); writes only its own CSV
- [ ] Cloud-free tests pass; ruff clean; #786 design updated
