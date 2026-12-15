# Research: Measuring Scaling and Cost

How the [Scaling](../design.md) and [Cost](../design.md) requirements are measured. Both follow the
"record and report only" principle: the runner records timestamps, counts and dollars, and the graphs show them. The
derived numbers below (scale-up time, scale-down time) are fixed calculations over the recorded data, not
pass/fail checks.

## Pluggable per-platform collectors

Every cloud has its own APIs for worker counts and cost (ECS `DescribeServices` vs. GCP Cloud Monitoring /
Azure Monitor; AWS Cost Explorer vs. GCP BigQuery billing export vs. Azure Cost Management). GCP and Azure
are coming later, so the platform-specific parts are kept behind interfaces and everything else is shared:

Deploying isn't part of the host: each host × mode has a deployment folder
(`benchmark/app/deploy/<platform>/<host>/<mode>/`, Terraform + `deploy.sh` / `destroy.sh`; no `Deployer` class,
decided 2026-11-23, #912). `deploy.sh` writes `deployment.json`, read into the `Deployment` the fetchers get:
`endpoint` (URL only), `resources: {tier: resource id}`, `queues: {"input": ids, "output": ids}`,
`logs: {component: log source}`, `settings` (autoscaling settings + worker size, saved in run metadata).

```
Host (registered by built-in name, e.g. "ecs", "lambda", later "cloud_run", "aca")
├── ScalingInfoFetchers one or more per host; each reads worker counts one way (see Scaling info fetchers below)
├── ResourceUsageFetchers one or more per host; each reads worker CPU / memory one way (see resource-usage.md)
├── TraceFetcher      fetch(run, deployment, start, end) -> TraceInfo  (stage timestamps per request, from the AK trace logs)
├── CostFetcher         fetch(run, deployment, start, end) -> CostInfo  (billed cost rows; one per cloud; empty if no bill)
└── QueueDepthFetcher  fetch(run, deployment, start, end) -> QueueInfo  (queue depth: waiting, in flight, per queue;
                        picked by transport: sqs, later pubsub, servicebus)
```

- **One base class for everything read from the platform:** `ScalingInfoFetcher`, `ResourceUsageFetcher`,
  `TraceFetcher`, `QueueDepthFetcher` and `CostFetcher` all extend the generic `BaseFetcher[T]`, so they have the
  same methods and parameters:
  - constructor parameters `poll_interval_s` (used when the fetcher is in `during_step`) and `settle_window_s` (used
    in `cooldown_checks`, default 0);
  - `fetch(run, deployment, start, end) -> T`: the only method a platform subclass writes;
  - `store(result: T, results)`: written once in each family base, since each stores a different type;
  - `is_settled(now: T, start: T) -> bool`: written once in the family bases that can answer it (scaling,
    transport), for the cool-down check;
  - `fetch_and_store(...)`: written once in `BaseFetcher`; calls `fetch()`, then `store()`.
  - Each family base fixes `T`: `ScalingInfo`, `ResourceUsage`, `TraceInfo`, `QueueInfo`, `CostInfo` (dataclasses). A
    type checker flags a subclass whose `fetch()` returns another type, and `fetch_and_store` raises a clear error if
    it does at runtime.
  - So the runner calls all of them the same way and never reads a result type itself (see
    [Scaling info fetchers](#scaling-info-fetchers-pluggable)). Deploying isn't a fetcher's job: the deployment
    folders do it.
- **Where each fetcher runs is set by the host, not the fetcher** (decided 2026-11-06, replaces the `live_track`
  parameter): the host's `FetcherSchedule` holds five lists. A fetcher never knows which list it's in; the list picks the
  time window passed to `fetch()`, and one fetcher can be in several lists.

  | List | When it runs | Window passed to `fetch()` |
  |---|---|---|
  | `during_step` | in the background, every `poll_interval_s`, from the start of "before" to the end of the cool-down | (last poll, now) |
  | `cooldown_checks` | every cool-down poll, in list order, after the built-in "all requests settled" check; `fetch()` + `is_settled()`, nothing stored | the latest values |
  | `after_step` | once per step, after the cool-down and the wait | (step start, step end) |
  | `after_all_steps` | once, after the last step, by the `after-all-steps` command (before `plot`) | (deploy start, now) |
  | `after_teardown` | by the optional `post-run` command | (deploy start, teardown end) |

  - Start-up check, before anything is deployed: every fetcher in `cooldown_checks` has `is_settled()`, and a scaling
    fetcher there gives `running`.
- **Shared, platform-independent code:** run orchestration, the step runner (live tracking, cool-down check, after-step fetch) and timestamps,
  turning scaling
  source output into per-window worker counts, the derived numbers (scale-up/down times; later, with the summary CSV),
  CSV writing and graphs. It only sees the common return types above.
- **Per-platform code:** only the API calls that fill those types. A field with no source on a platform (e.g. `desired`
  on Lambda) is returned as empty and the column stays blank.
- **Reuse within a platform family:** e.g. the Cost Explorer cost fetcher, the CloudWatch Logs trace fetcher and the SQS
  queue depth fetcher are shared by Lambda and ECS.
- **Adding GCP or Azure** = implement these for the new host and register it. No changes to the harness, CSVs
  or plots.
- Worker counts come only from the platform side (APIs, metrics, logs). Nothing in AK or the mock agent
  reports a worker id.

File and class layout for these interfaces: to be specified in the implementation spec (written after this design is
approved).

## Scaling

### Terminology

- **Horizontal scaling:** changing the **number** of workers (tasks, Lambda execution environments). Each
  worker stays the same size. The usual names are **scale out** (add workers) and **scale in** (remove workers).
- **Vertical scaling:** changing the **size** of each worker (more or less CPU/memory per task, a bigger Lambda
  memory setting). The number of workers stays the same. This is usually called **scale up / scale down**.
- **The benchmark tracks horizontal scaling only.** Worker size is a fixed deployment setting for each run, and it's
  saved in the run metadata next to the autoscaling settings.
- **Naming in these docs:** "scale up" / "scale down" (scale-up time, scale-down time, etc.) mean **adding / removing
  workers**, i.e. horizontal scale out / scale in. They don't mean vertical scaling.

### Scale-down delay per platform

There's no separate scaling test. Scaling is measured inside every load step, over its
[timeline](#load-step-tests-scaling-per-step): the load starts (scale up), the load stops (scale down). A step's
cool-down has to outlast the platform's scale-down delay, otherwise scale-down never completes inside the step. What
sets that delay:

- **ECS:** target tracking only scales down after **15 consecutive one-minute datapoints** below target (so ~15 min after
  the load drops), then each scale-down step is followed by `scale_in_cooldown` (`scaling_config`; the AK module's default is 120 s and the ECS bench sets 60 s, the
  Application Auto Scaling default for ECS is 300 s).
- **Lambda:** concurrency falls as soon as invocations stop; the SQS pollers scale back down on their
  own.

### Load-step tests: scaling per step

The [load steps](../design.md) of both test types (burst and steady traffic) also record scaling, over each
step's [timeline](../design.md): before → load → cool-down → wait + fetch. The
data covers the first three parts; the fourth waits for log ingestion (default 1 min) and then fetches the step's data
with history. Live tracking runs from the start of "before" to the end of the cool-down.

- The derived numbers below (later, with the summary CSV) are computed per step, with `t_load_up` = first send of the step and `t_load_down` = end
  of the load part (steady traffic: the configured time is up; burst: the last response arrived or timed out).
- **When the cool-down ends:** on every cool-down poll the step runner runs the built-in client check, then each
  fetcher in the host's `cooldown_checks` list, in list order, through its `fetch()` and its family's `is_settled()`.
  The step ends when all hold in the same poll. On ECS that gives three checks, on Lambda the first two (decided
  2026-11-03, PR #877 review; list-based since 2026-11-06; Lambda without the third since 2026-12-02), in this order,
  and a later check only runs once the earlier ones hold:
  1. **All requests settled (client; built in, always first):** every request sent in the step has a response or has timed out. This alone
     covers requests that completed normally.
  2. **Pipeline empty (`SqsQueueDepthFetcher` in `cooldown_checks`):** both queues hold nothing, counting messages still being processed.
     The queue ids come from `deployment.queues` (`{"input": ids, "output": ids}`, written by `deploy.sh` into `deployment.json`).
     This covers requests the client gave up on (timed out) that are still inside AK, so they don't finish during
     the next step.
     - `QueueDepthFetcher.is_settled()`: both queues read 0 waiting and 0 in flight. It must hold **in every poll of
       the last `settle_window_s`**, a constructor parameter of every fetcher that the harness applies the same way
       for any fetcher, so it has no transport-specific code (decided 2026-11-05). A transport with exact counts sets
       0 (one poll is enough).
     - SQS (`settle_window_s = 60`): `ApproximateNumberOfMessages` and `ApproximateNumberOfMessagesDelayed` (waiting:
       a message held back by a delay queue isn't picked up yet either; added 2026-11-29, #914) **and**
       `ApproximateNumberOfMessagesNotVisible` (received by a worker, not yet deleted) are 0, on the input and output
       queues, in every poll of the last 60 s (decided 2026-11-03, PR #877 review). All three counts are approximate (SQS has no exact count) and AWS says they may not be
       consistent until at least 1 minute after producers stop sending, so one poll reading 0 isn't enough: a message
       still being worked on (e.g. a timed-out request in a step that never scaled) can read 0 once. The rule assumes
       a message still waiting or being worked on reads non-zero in at least one poll within 60 s, so 60 s of zeros is
       taken as empty. It's not a hard guarantee, since the counts are approximate.
  3. **Workers back (the scaling fetcher in `cooldown_checks`; `ScalingInfoFetcher.is_settled()`; ECS only, see
     Lambda below):** the running count
     of every tier is back at its count at the end of the "before" part, read with the same fetcher's `fetch()` then.
  - A check a host has no fetcher for is simply not in its list (e.g. a host with no queue has no queue check). A
    scaling fetcher in `cooldown_checks` must give `running`, and every fetcher there must have `is_settled()`; the
    runner refuses the host at start-up otherwise (see [Scaling info fetchers](#scaling-info-fetchers-pluggable)).
  - **A read that fails or returns no value** (API error, missing permission, no datapoint) counts as **not met** for
    that poll and writes a run-log entry; the next poll checks again. If it never succeeds, the maximum cool-down
    ends the step. Such a poll also breaks the `settle_window_s` run (SQS: 60 s), so it starts again. (Decided 2026-11-04, PR
    #893 review: before, a failed read could be mistaken for "no source" and end the step too early.)
  - Why the queue check is needed too (ECS): in a steady-traffic step that didn't scale, condition 3 is already true
    when the load stops, and the input queue is empty as soon as the last requests are picked up, while those
    requests are still being processed. Checking only 3 (or 3 + waiting messages) would end the step too early and
    mix its last responses into the next step.
  - The check calls each listed fetcher's plain `fetch()` (reads, stores nothing), whatever other lists it's in.
  - ECS: `aws.ecs_api` (in `during_step` and `cooldown_checks`) reads the current state, so the end is seen within
    one poll.
  - Lambda: **no worker check; the cool-down ends on the first two checks** (decided 2026-12-02, after the review of
    the 2026-12-02 run). `aws.lambda_invocations` is only in `after_all_steps` (per step), so the (approximate) worker counts are
    still recorded. Why the first two are enough:
    - `ConcurrentExecutions` is "the number of active concurrent invocations at a given point in time", so it's 0 as
      soon as the last invocation returns. Warm, idle environments aren't counted.
    - The agent runner and the response handler are fed by SQS. Lambda hides a batch's messages while the function
      runs ("the messages stay in the queue but are hidden for the length of the queue's visibility timeout") and
      deletes them only when it returns successfully. The invoke phase ends only once the runtime and every extension
      are done. So whatever an invocation does after sending the reply (trace line, a store write, the Lambda
      Insights extension) happens while its message still counts as in flight. A failed batch stays in flight until
      it expires (visibility timeout 360 s / 300 s, retention 300 s), so it never shows as empty early. After the invoke phase, Lambda freezes the environment.
    - The request handler is invoked by API Gateway, not SQS, so the queues don't see it. Its 45 s timeout is shorter
      than the SQS 60 s settle window, so any invocation that started before the queues went empty has ended by the
      end of that window. Raising its timeout above 60 s needs a longer `settle_window_s` too.
    - So 0 waiting and 0 in flight on both queues for 60 s, after every request settled, means no invocation is running.
    - The 60 s settle window also puts the step end at least 60 s after the last message left the queues. So the minute
      holding the last activity has ended before the step end, and the after-all-steps read includes it as long as
      `after_all_steps_wait_s ≥ metric_delay_s` (counted from the last step's end; the read stops at
      `now − metric_delay_s`; Lambda runs use 300 s).
    - Why the worker check was dropped: CloudWatch sends no datapoint for an idle minute, and a minute it hasn't
      published yet has none either, so the check read both as 0. With `settle_window_s = 0`, one such read ended the
      cool-down. It also held every step about 2 min longer, waiting for CloudWatch (2026-12-02 run, steady step:
      queues empty for 60 s at 05:26:03, step end 05:28:01).
    - It holds only while every Lambda tier does all its work before it returns (see design.md, [Step timeline](../design.md#step-timeline)).
  - Lambda's `ConcurrentExecutions`, missing minutes: Lambda sends no datapoint in a minute with no invocations
    (verified, see [Open points](#open-points)), so the fetcher reads a minute with no datapoint as 0 once it's older
    than its `metric_delay_s` constructor parameter (decided 2026-11-04, PR #893 review; starts at 120 s, decided
    2026-11-27 in #914, replaced by the value the first Lambda runs measure). Newer minutes without a datapoint aren't
    returned yet (their data may still be on its way). A lookback with no datapoints at all (an idle tier) gives 0 for
    every minute older than `metric_delay_s`; the fetcher returns no value only when the read fails (API error,
    missing permission) or no minute is old enough yet. A CloudWatch delivery gap can't be told apart from an idle
    minute, so it's read as 0 too: accepted (decided 2026-11-05, PR #893 review). The parameter belongs to this AWS
    fetcher only, not to `ak-bench.yaml`. If the 1-minute counts turn out not to be enough, a person can put
    `aws.lambda_log_streams` in the Lambda host's `after_all_steps` list in `hosts/aws.py` instead (a manual choice, not
    automatic).
- **Maximum cool-down time:** configurable (`step_run.max_cooldown_s`, per-host override in `host_settings`), **default 30 min** (was 45 min, lowered 2026-12-13), counted from `t_load_down`. If it's reached, the step
  ends, records `cooldown_max_reached = true`, "scale-down done" stays empty and `workers_after_down` shows where it
  stopped. The next step assumes the system is settled (30 min is expected to be enough to scale in): no steps are skipped
  and the next step isn't marked (decided 2026-11-05, PR #893 review). Why 30 min:
  - It's a safety net for a step whose checks never all hold, so it's set from the slowest host.
  - ECS is the slowest: target tracking starts scaling in only after 15 one-minute datapoints below target (~15 min),
    then waits `scale_in_cooldown` (60 s in the ECS bench, AK's default 120 s) between scale-in activities, and target tracking
    removes capacity more conservatively than it adds it. So a normal ECS scale-in is expected to take ~15–25 min.
  - Lambda (concurrency drops when invocations stop) is expected to finish well within it.
  - 30 min covers the expected ECS scale-in with room to spare and saves 15 min per step against the old 45 min.
    Even if target tracking removes one task per activity, 10 → 1 tasks takes about 15 + 9 × 1 = 24 min with the
    bench's 60 s `scale_in_cooldown`; the first ECS run checks this, and `host_settings.ecs.max_cooldown_s` is raised
    if a step hits the maximum.
  - Can be set per host (e.g. lower for Lambda) once real scale-in times are known.
- The steps are run one after another (steady N, then burst N, then the next N; the next starts only after the
  previous step's wait + fetch), so each step starts from the minimum workers.

### What to record (per time window, e.g. 1 s or 5 s)

Added to the per-time-window CSV, next to Tx/Rx/errors:

- **Desired workers:** what the autoscaler asked for.
- **Running workers:** what the platform says is running. On serverless hosts this is the number of instances that
  were handling work in the window (that's what their metrics and logs count).
- **Queue depth:** input and output queue backlog, each queue in its own column (SQS
  `ApproximateNumberOfMessages` + `ApproximateNumberOfMessagesDelayed` waiting and `ApproximateNumberOfMessagesNotVisible`
  in flight).
- **Latency percentiles** (p0 / p25 / p50 / p75 / p99 / p100) of requests completed in that window.

Worker counts are recorded **per tier** and **per scaling info fetcher** (below). Which tiers scale depends on the host
(checked against our Terraform):

- **ECS:** both tiers autoscale. The agent runner on `BacklogPerTask` (target tracking, 1 to 10 tasks). The REST/IO
  service starts at `desired_count` 1 and scales 1 to 10 tasks on `ECSServiceAverageCPUUtilization` and on
  `ECSServiceAverageMemoryUtilization` (75%, scale-in cooldown 300 s, scale-out 60 s): `terraform-aws-modules/ecs`'s
  service module (6.10.0) has `enable_autoscaling = true` by default, and AK's module has no input to change it.
  The benchmark keeps it, as AK deploys it, and tracks it like the runner: `aws.ecs_api` reads its desired and
  running counts, the cool-down waits for it to scale back in, and `deployment.json` records its autoscaling
  (decided 2026-12-13, #915).
- **Lambda:** every function scales on its own: request handler, agent runner, response handler. Each is recorded as
  its own tier. The WebSocket connection handler is not tracked (decided 2026-11-27, #914): every client connects just
  before `before`, so its starting count can be the connect burst, which never comes back in the cool-down.

### Scaling info fetchers (pluggable)

Every host has more than one way to read its worker counts (a management API, a monitoring metric, the logs), with
different resolution and delay. Each way is a separate plugin, a **scaling info fetcher**: a subclass of one abstract
class, `ScalingInfoFetcher`, so a new way can be added for any host without touching the harness.

- **One fetcher = one way to read worker counts on one platform**, with a registry name (e.g. `aws.ecs_api`,
  `aws.cloudwatch_metric.ConcurrentExecutions`). A host puts one or more of them in its lists in `hosts.py`, and every bound fetcher runs. A
  fetcher can be written without being bound (e.g. `aws.lambda_log_streams`): it exists as a class but no step run
  uses it. There's no config switch for fetchers.
- **Same methods and parameters for every fetcher:**
  - `fetch(run, deployment, start, end) -> ScalingInfo`: the only method a subclass writes. It reads and stores
    nothing.
  - `store(...)`: written once in `ScalingInfoFetcher`; adds the result to the step's CSV files.
  - **No duplicate rows** (decided 2026-11-03, PR #877 review): before writing a row, `store()` checks whether a row
    with the same timestamp and key is already stored (resource usage: `ts, tier, worker, metric, stat, fetcher`;
    worker counts: `ts, tier, count type, fetcher`; spans: `tier, worker, fetcher`). If so, the new row replaces it
    instead of being added again. So a row written twice (e.g. a fetcher in more than one storing list, such as
    `after_step` and `after_all_steps`) is stored once, and the later read (e.g. a Logs Insights window that got more
    events) updates that window's value.
  - `fetch_and_store(...)`: written once in `BaseFetcher`, the base class of every fetcher (see
    [Pluggable per-platform collectors](#pluggable-per-platform-collectors)); calls `fetch()`, then `store()`.
  - Constructor parameters: `poll_interval_s` (how often the fetcher is polled when it's in `during_step`; default
    from `ak-bench.yaml` (`fetchers.default.poll_interval_s`), settable per fetcher (`fetchers.<name>.poll_interval_s`), since sources differ: e.g. the ECS API has request rate limits) and
    `settle_window_s` (see the cool-down rule above).
    - A `fetchers.<name>` key that no fetcher of any registered host has is refused before deploying, naming the key
      and the known fetcher names (decided 2026-11-23, #912).
  - `is_settled(now, start)`: written once in `ScalingInfoFetcher`: every tier's running count equals its starting
    count.
  - `count_types`: the counts it gives, e.g. `{"desired", "running"}` for `aws.ecs_api`, `{"desired"}` for
    `aws.ecs_scaling_activities`.
- **Which of the host's lists a fetcher is in decides when it runs.** The runner reads the lists before each step;
  nothing inside a fetcher depends on them. Data is available at different times, but the calls are the same:
  - **`during_step`:** management APIs (ECS, Azure Container Apps) only show the current state, so a
    background task calls `fetch_and_store` every `poll_interval_s` with (last poll, now), from the start of the
    step's "before" part until the cool-down ends. Each poll covers only the new time, so nothing is stored twice.
  - **`after_step`:** monitoring metrics and logs keep history but arrive late, so `fetch_and_store` is
    called once per step with (step start, step end), after the cool-down and a configured wait for log ingestion
    (default 1 min, `step_run.after_step_wait_s`). The wait is configurable, so it's raised if the logs turn out to arrive later (R3).
- **Not split by serverless / containerized:** the harness never checks what kind of host it is. A host is only ever
  one kind, the line between them is blurry (Fargate, Cloud Run, Azure Container Apps), and the fetching code depends
  on where the data comes from, not on the deployment type.
- **Common return type (`ScalingInfo`):** every fetcher returns the same data, so the shared code never knows where it
  came from:
  - **Count samples:** `(ts, tier, count type, value)`, count type = desired / running.
  - **Worker spans** (optional, from fetchers that see individual workers): `(tier, worker, started, stopped)`, plus
    extra fields where useful (e.g. ECS `pullStartedAt`). The shared code turns spans into a
    running count at any window size, so these give exact times, not just poll-interval resolution.
- **Which resources to watch:** a fetcher gets the per-tier resource ids from the `Deployment.resources` in `deployment.json`
  (ECS cluster and service names, Lambda function names, ...), so it needs no extra config.
- **One `fetch()` covers every tier:** the fetcher loops over `Deployment.resources` and runs the same code for each
  tier, tagging each count with its tier name. No per-tier code.
  - ECS: one `aws.ecs_api` call reads the agent runner service and the IO service.
  - Lambda: one `aws.cloudwatch_metric.ConcurrentExecutions` call reads every function (request handler, agent
    runner, response handler; the WebSocket connection handler isn't a tier, #914).
  - Adding or removing a tier is a change to the deployment folder's `resources` only. Fetchers, CSV columns, the end-of-step
    check and the graphs pick it up as is.
  - Autoscaling on a tier that's already listed needs no benchmark change: its line just stops being flat (the ECS
    IO service, found autoscaling on 2026-12-13, needed none).
- **All fetchers are recorded side by side:** the per-time-window CSV has one column per tier × count type × fetcher
  (e.g. `runner.running.aws.ecs_api`), and the derived numbers below (later) are computed for every fetcher. Fetchers can
  disagree (different resolution and lag); that's shown, not reconciled.
- **One fetcher per family per host:** where a host lists two fetchers below, one is bound and the other is written
  but not bound. ECS binds `aws.ecs_api` alone; `aws.ecs_scaling_activities` is written and tested but not bound, like
  Lambda's spares (decided 2026-12-13, #915).
- **The fetcher that ends the cool-down** is the scaling fetcher in the host's `cooldown_checks` list (replaces the
  "first in the list is the primary" rule, 2026-11-06). The (later) summary CSV records which fetcher each number came from.
  - **It must give a `running` count** (decided 2026-11-05). At start-up, before anything is deployed, the runner
    refuses a host whose `cooldown_checks` scaling fetcher doesn't list `running` in its `count_types`, with an error
    naming the host and the fetcher. Without this, a `desired`-only fetcher would give the "workers back" check
    nothing to compare and every step would run to the maximum cool-down.
- **Reuse across platforms:** generic fetchers take constructor parameters instead of being rewritten, e.g. one cloud
  metric fetcher per monitoring backend (CloudWatch, Cloud Monitoring, Azure Monitor) given the metric name, and one
  "distinct instance ids in the logs" fetcher per log backend given the id field. The log-based ones share the log
  fetching code with the TraceFetcher for the same backend.
- **A count with no fetcher** on a platform (e.g. `desired` on Lambda) stays empty.

Class sketch and a worked example: to be specified in the implementation spec (written after this design is approved).

Fetchers per host (✓ = available now, later = when the platform is added):

| Host | Fetcher | Lists (AWS hosts) | Gives | Resolution |
|------|---------|-------------------|-------|------------|
| ECS ✓ | `aws.ecs_api`: `DescribeServices` (`desiredCount`, `runningCount`) + `DescribeTasks` (task `createdAt` / `pullStartedAt` / `startedAt` / `stoppedAt`) | `during_step`, `cooldown_checks` | desired, running, spans | poll interval; spans exact |
| ECS ✓ | `aws.ecs_scaling_activities`: Application Auto Scaling `DescribeScalingActivities` (`StartTime`, "Setting desired count to N"; a `Failed` activity is skipped and logged) none (written, not bound; decided 2026-12-13, #915) | desired | exact |
| Lambda ✓ | `aws.lambda_invocations`: invocations from their cold-start INIT (or `START`) to their `END` log line, per function, read inside the step only and paired per log stream (decided 2026-12-09, INIT added 2026-12-12, rewritten 2026-12-14) | `after_all_steps` (per step) | running | approximate; one sample per change, ms |
| Lambda (written, not bound to the host since 2026-12-09) | `aws.cloudwatch_metric.ConcurrentExecutions`: CloudWatch `AWS/Lambda` metric per function (`FunctionName` dimension), `Maximum` statistic | none (added by hand if needed) | running | 1 min |
| Lambda (written, not bound to the host) | `aws.lambda_log_streams`: number of execution environments (log streams) with a `REPORT` line in each period | none (added by hand if needed) | running | `period_s` (default 1 min) |
| Azure Container Apps (later) | `azure.aca_replicas_api`: List Replicas (`createdTime`, `runningState`) | – | running, spans | poll interval |
| Azure Container Apps (later) | `azure.monitor_metric.Replicas` (split by revision only) | – | running | 1 min |
| Cloud Run (later) | `gcp.logging_instance_ids`: distinct `labels.instanceId` in Cloud Logging | – | running | any window size |
| Cloud Run (later) | `gcp.monitoring_metric.instance_count` (state active / idle) | – | running | not verified |
| Azure Functions Flex (later) | `azure.app_insights_instances`: `dcount(cloud_RoleInstance)` per window | – | running | any window size |
| Azure Functions Flex (later) | `azure.monitor_metric`: instance count (emitted every 30 s) | – | running | 30 s |

- Only ECS exposes a **desired** count. Lambda, Cloud Run and Azure Functions have none, and Azure Container Apps
  doesn't expose one.
- **Lambda: only `aws.lambda_invocations` (approximate worker counts from the log lines) is bound to the host** (decided 2026-12-09, replacing
  `aws.cloudwatch_metric.ConcurrentExecutions`, which gives one value per minute, so the worker graph couldn't show
  the count change second by second). `aws.cloudwatch_metric.ConcurrentExecutions` and `aws.lambda_log_streams` are
  written too but not bound; see [Lambda: `ConcurrentExecutions` bound, log streams written but not bound](#lambda-concurrentexecutions-bound-log-streams-written-but-not-bound) below.
  - Every invocation writes `START RequestId: <id> ...` when it starts and `END RequestId: <id>` when it ends; an
    invocation that times out or crashes still writes END. Plain text is the default Lambda log format, and our
    functions don't change it. The lines are matched by their text, not by `@type` (AWS lists `@type` as a discovered
    field but doesn't say it takes the values START and END).
  - One Logs Insights query per function: `fields @timestamp, @message, @logStream | filter @message like "START
    RequestId: " or @message like "END RequestId: " or @message like "REPORT RequestId: " or @message like
    "INIT_REPORT" or @message like "INIT_START"`, over exactly the step (rewritten 2026-12-14: nothing outside the step
    is read). The lines are paired by request id inside each log stream (one stream is one worker) into (start, end)
    spans, and the busy workers at each moment are the spans open then: one `running` sample per change, at its own
    millisecond, plus one at the step start and one at its end. A START with no END stays open to the step end; an END
    first on its stream counts from the step start.
  - A lost line is judged from the worker's own lines: the run log gets one `ERROR` for an END with no START that is
    not the first on its stream, a START followed by another request's START on the same stream, and a failed-init
    `INIT_REPORT` with no request after it older than `timeout_s` before the step end. A pair cut by the step edge is
    not an error.
  - **Image functions log no `INIT_START`** (checked 2026-12-14 on us-east-2: 11 image functions, 1,227 cold starts,
    zero `INIT_START` lines). Our runner tier is an image, so there the init is seen only in the REPORT's `Init
    Duration`.
  - **Spare workers** (measured 2026-12-14 with a throwaway zip function, 8,604 calls and 5 async bursts):
    `ConcurrentExecutions` is sampled once per invocation, a spare's init and idle time aren't counted, 8 of 12 spares
    never got a request, and a spare used later has no `Init Duration` in its REPORT. So a span opens at `END −
    Duration − Init Duration` (a spare opens at its START), and an `INIT_START` with no START counts only within 12 s
    of the step end. The REPORT-based count matched AWS within 0 to 3 per minute. Known limit: when a step
    is cut off at `max_cooldown_s`, a request's REPORT line may not be logged before the step ends. Without it, a
    spare whose `INIT_START` is at most 12 s before its START or the step end looks like a cold start, so on a zip
    tier it is counted from its `INIT_START`. On an image tier, which logs no `INIT_START`, a booting worker isn't
    seen until its START.
  - **INIT is counted** (decided 2026-12-12, as `ConcurrentExecutions` does: a worker is taken by its request from
    the moment its INIT begins). START is written after INIT, so each span opens at `END − Duration − Init Duration`
    from the request's `REPORT` line (warm: no `Init Duration`, so `END − Duration` is its START), minus the
    `Init Duration` of any `INIT_REPORT` line (an init that timed out, no request id) before it on the same log stream
    (one stream is one worker; its next request waited for that init), or at its START if that is earlier (a request
    id whose START is repeated keeps the earliest, as before). An `INIT_REPORT` with `Phase: invoke` is an
    init re-run inside the request, already in its `Duration`. A span with no `REPORT` line read opens at its worker's
    boot start (its `INIT_START` at most 12 s before it, or its failed init's start), else at its START; no error
    (2026-12-14). Without INIT the cold-start peak was 605 against `ConcurrentExecutions`' 956 (run
    `20261210T151802Z`, steady 500). Provisioned concurrency / SnapStart (init ahead of time, not for a request) are
    not used; a host adding them must not count those inits.
  - **What the number means** (checked 2026-12-12 on run `20261212T074712Z`):
    - It is how many workers are busy at the same moment. Busy means in INIT or running a request.
    - A worker that is up but waiting for a request is not counted. AWS's `ConcurrentExecutions` doesn't count it
      either.
    - It is not the number of workers created. On a zip function that is one `INIT_START` line per worker (image
      functions log none; count log streams there):
      `filter @message like /^INIT_START/ | stats count_distinct(@logStream)`.
    - How AWS counts: `ConcurrentExecutions` records one value each time an invocation starts (its `SampleCount`
      equals `Invocations` in every minute): the requests in flight at that moment, each counted from when it reached
      Lambda. The published value is the maximum of the minute.
    - Against AWS, per minute: the same when warm (35 vs 35, 499 vs 499); about 1% lower in a cold-start minute (934
      vs 942 request handler, 155 vs 156 runner, steady 500).
  - **Limitation: the count is approximate.**
    - On a cold start, AWS counts the request from when it reaches Lambda. Our span opens when INIT starts. In
      between, AWS sets up the new worker (about 190 ms typical, up to about 650 ms on that run), and AWS already
      counts the request. We miss that time.
    - Why we can't get it: Lambda doesn't log when a request reaches it. The first line a new worker writes is
      `INIT_START` (`START` on an image function), and `Init Duration` covers only INIT itself, so no log line holds the arrival time.
    - Checked on that run: counting each request handler request from its client send time + 100 ms (the normal
      network and API Gateway time of a warm request) gives a peak of 942 and an average of 113.4, against AWS's 942
      and 113.6. Our count gives 934 and 112.8.
    - Two smaller causes: a worker that ran INIT but never got a request (only an `INIT_START` line, no request id) is
      not counted (4 in the response handler at 08:22:00.55 take it from 26 to 30 of AWS's 32), and AWS holds each
      invocation about 5 ms longer than our span (fits AWS's per-minute averages in every tier).
    - To get the exact count: enable X-Ray active tracing on the functions, with a sampling rule that traces 100% of
      requests (the default traces only 1 per second plus 5%), and read the `AWS::Lambda` segment of each trace, which
      starts when the Lambda service receives the invoke. A new fetcher would build the spans from it. Not done: X-Ray
      costs per trace, and it is not yet checked that this segment starts before `INIT_START` on a cold start (one test
      run).
  - The span count is shared maths with no SDK (`fetchers/common/`): most other platforms give a start and end per
    request, or a start and a duration (Cloud Run request logs, Azure Functions Application Insights `requests`,
    Container Apps `ContainerAppHTTPLogs`, ALB access logs), so their fetchers only pair their own rows. Kubernetes
    gives nothing per request itself; AK's TRACE lines cover it.
  - Cost: three lines per invocation (`START`, `END`, `REPORT`), read through the same Logs Insights helper as the trace lines (a big step splits
    into many queries).
- `aws.cloudwatch_metric.ConcurrentExecutions` (bound until 2026-12-09):
  - `ConcurrentExecutions` is "the number of active concurrent invocations at a given point in time". Lambda emits it
    for all functions, versions and aliases (no reserved concurrency needed), at 1-minute granularity, and AWS says to
    read it with the `Maximum` statistic.
  - One `GetMetricData` call per step (after the cool-down and wait, over (step start, step end)), one query per
    function (tier), period 60 s.
  - It gives `running` only: no `desired` and no worker spans. So the Lambda scaling times (first new worker,
    scale-up done, scale-down start/done) have 1-minute resolution.
  - Lambda doesn't report when an environment is shut down; the metric counts invocations in progress. "Scale-down
    done" on Lambda means "concurrent invocations are back to the baseline level".
- `aws.lambda_log_streams` returns **counts only**, no worker spans (decided 2026-11-05). It runs one Logs Insights
  query per function, `filter @type = "REPORT" | stats count(*) by @logStream, bin(<period_s>)`: one row per execution
  environment per period it finished an invocation in. The fetcher counts the rows of each period and returns one
  `running` count per tier per period, with `ts` = the period's end. So the count is exact (no `count_distinct`, which
  is approximate for high counts). 100 environments over a 20-minute step at 1-minute periods is ~2,000 rows, below
  the 10,000-rows-per-page limit; if a step goes over, the fetcher splits the time range.
  - It counts environments that **finished** an invocation in the period. A `REPORT` line is written when an
    invocation ends, so an environment busy in one period whose invocation ends in the next is counted in the next.
    Invocations last up to the 60 s agent runner timeout, so `period_s` stays at 1 min or more.
  - Missing periods and delay: the same rule as `ConcurrentExecutions`. A period with no `REPORT` line counts as 0
    once it's older than the fetcher's `log_delay_s` constructor parameter (log ingestion delay; default set from the
    first Lambda runs); newer periods aren't returned yet. It returns no value only when the read fails or no period
    is old enough yet.
  - Lambda doesn't report when an environment is shut down, so with this fetcher "scale-down done" means "the extra
    environments stopped finishing invocations".
- `aws.ecs_api` keeps every task it has seen across polls (merged by task ARN), because stopped tasks only stay
  visible in `DescribeTasks` for at least 1 hour after they stop. Live tracking through every step catches all of them.
- `aws.ecs_scaling_activities` gives the exact time of each autoscaler decision (activity history is kept 6 weeks), so
  the decision delay isn't limited by the poll interval. The new desired count is parsed from the activity's
  description text; if a description can't be parsed, only the `aws.ecs_api` desired count is used.
- **ECS scale-down:** target tracking only starts scaling in ~15 min after the load drops, then waits
  `scale_in_cooldown` (60 s in the ECS bench) between steps. `aws.ecs_api` doesn't wait for or detect this; it keeps
  polling through the whole cool-down (see [Scale-down delay](#scale-down-delay-per-platform)), and the shared code
  reads "scale-down start" and "scale-down done" from the recorded counts afterwards. If the cool-down hits its maximum,
  "scale-down done" stays empty and `workers_after_down` shows where it stopped.

#### Lambda: `ConcurrentExecutions` bound, log streams written but not bound

- **Superseded 2026-12-09:** `aws.lambda_invocations` (approximate counts) replaced `ConcurrentExecutions` on the Lambda host (one sample
  per change instead of one value per minute). This section records why the metric was tried first and how the two
  written fetchers compare.
- **Both fetchers are written.** Only `aws.cloudwatch_metric.ConcurrentExecutions` is bound to the Lambda host (it's
  the only scaling fetcher in the Lambda host's lists in `hosts/aws.py`, in `after_all_steps`). `aws.lambda_log_streams` is implemented, but not listed in any
  host.
- **Try the metric first.** Why:
  - It's AWS's own concurrency number, the same one the Lambda console graphs and the concurrency quota is checked
    against.
  - Simplest to run: one `GetMetricData` call, no Logs Insights queries (billed per GB scanned), no dependence on log
    lines.
  - Reuses the generic `CloudWatchMetricScalingInfoFetcher`.
- **Switching is manual.** If the first Lambda runs show the metric's known limits get in the way, a person binds
  `aws.lambda_log_streams` to the Lambda host in `hosts.py` by hand. There's no automatic fallback and no config
  switch; the harness never picks a fetcher on its own. The limit to look for:
  - It reads low because it counts invocations in progress, not environments that are alive (e.g. with a short agent
    delay).
- If both end up bound, they're recorded side by side like any other pair of fetchers.

| | `aws.cloudwatch_metric.ConcurrentExecutions` | `aws.lambda_log_streams` |
|---|---|---|
| What it counts | Invocations running at the same moment | Execution environments (workers) that finished an invocation in the period |
| Resolution | 1 min | `period_s` (1 min or more) |
| Per-worker start/stop | No | No (counts only) |
| Exact time of each scale-up/down step | No: one aggregated value per minute, and Lambda publishes no scaling events to get the times from | No: one count per period |
| With a short agent delay (e.g. 0 ms) | Reads low: environments sit idle between short invocations | Counts every environment that ran an invocation in the period |
| Cost / effort | One `GetMetricData` call, simplest | One Logs Insights query per function (billed per GB scanned) |
| Depends on | The per-function metric (emitted for all functions) | `REPORT` lines in CloudWatch Logs |

- ECS tasks also get one log stream each (`awslogs` driver: `<awslogs-stream-prefix>/<container name>/<task id>`; our
  Terraform uses prefix `ecs`). A log-based ECS fetcher is possible but not needed: `aws.ecs_api` already gives each
  task's exact created / started / stopped times, including the image pull before the task writes any log.

### Derived numbers (written to the summary CSV, later)

Not built in the first stage: they go in the summary CSV, which comes later ([Later](../design.md#later-summary-csv-and-graphs-comparing-the-steps)).

Scale up, measured from `t_load_up` (the step's first send):

- **Decision delay:** `t_load_up` → first increase in desired workers (empty where no source gives `desired`).
- **First new worker:** `t_load_up` → first increase in running workers (or the first span started after
  `t_load_up`, for sources with spans).
- **Scale-up done:** `t_load_up` → running worker count reaches its peak in the step.
- **Backlog drained:** `t_load_up` → queue depth back to the baseline level.

Scale down, measured from `t_load_down` (the end of the step's load part):

- **Scale-down start:** `t_load_down` → first decrease in desired/running workers.
- **Scale-down done:** `t_load_down` → running workers back to the baseline count.

The times above and the worker counts below are computed per tier and per scaling info fetcher. On Lambda
(`aws.lambda_invocations`) the `workers_*` counts are approximate concurrent invocations, not execution
environments.

Worker counts (from → to), recorded per tier, count type (desired / running) and fetcher, next to the times:

| Number                 | Scale up                                                  | Scale down                                           |
|------------------------|-----------------------------------------------------------|------------------------------------------------------|
| **From**               | `workers_before_up`: count at `t_load_up` (end of baseline) | `workers_before_down`: count at `t_load_down`        |
| **To**                 | `workers_peak`: highest count in the step                 | `workers_after_down`: count at the end of the cool-down      |
| **Change**             | `peak − before_up` workers added                          | `before_down − after_down` workers removed           |
| **Rate**               | workers added ÷ (scale-up done − `t_load_up`), as workers/min | workers removed ÷ (scale-down done − `t_load_down`), as workers/min |

- So each scaling result reads like "ECS runner: 2 → 18 tasks in 7.5 min (first new task at 4 min, ~2.1 tasks/min);
  18 → 2 in 21 min (~0.8 tasks/min)".
- **The rate is an average from the load change to the end of the scaling** (decided 2026-11-03, PR #877 review):
  scale up from `t_load_up` (the step's first send) to scale-up done, scale down from `t_load_down` (end of the load)
  to scale-down done. It is **not** the 1 s / 5 s time windows of the per-time-window CSV.
  - It includes the time before the platform reacts; that part is also recorded on its own (decision delay, first
    new worker).
  - It can't divide by 0: scaling always finishes after the load change. (Measuring from the first new worker could:
    on Lambda both times can fall in the same minute.)
  - Example above: 16 tasks added, scale-up done 7.5 min after the first send, so 16 ÷ 7.5 min ≈ 2.1 tasks/min.
  - A step that didn't scale has no scale-up / scale-down done time, so its rate stays empty.
  - Platforms don't add workers evenly. They add them in steps, e.g. ECS goes 2 → 8 at minute 4, waits out the
    scale-out cooldown, then goes 8 → 18. The rate smooths these steps into one number, which hides the shape.
  - The step pattern itself is seen in the worker-count graph, not in this number. What sets the steps:
    - ECS target tracking: each scaling activity adds capacity in proportion to how far the metric is above target, then
      waits for the scale-out cooldown (300 s Application Auto Scaling default for ECS; our Terraform sets 30 s) before
      adding more, unless a larger scale-out is
      triggered.
    - Lambda: see the Lambda note under [Platform notes](#platform-notes-that-will-show-up-in-the-numbers).
- **A time read from a 1-minute value counts at the end of that minute** (Lambda's `ConcurrentExecutions`):
  CloudWatch labels each value with the start of its minute, but the count could have been reached at any moment in
  that minute. So "10:01 → 61 workers" means "61 reached by 10:02:00". The fetcher stores such a value with `ts` =
  the end of its period, so the per-time-window CSV and the derived times use the same time (decided 2026-11-05, PR #893 review). This
  applies to every time read from such a value (first new worker, scale-up done, scale-down start / done). Otherwise scale-up could look finished at the same
  moment as the first send. ECS counts come from live polls with exact times and need no such rule.
- A count that has no source on a platform stays empty (e.g. `desired` on Lambda, see
  [Scaling info fetchers](#scaling-info-fetchers-pluggable)).
- `workers_after_down` can be above the baseline count if scale-down didn't finish inside the cool-down; then
  "scale-down done" is empty and the "to" count shows where it stopped.

### Platform notes that will show up in the numbers

- **ECS:** the `BacklogPerTask` custom metric is published by a Lambda on `rate(1 minute)`, and target tracking
  scales out after **3 consecutive one-minute datapoints** above target. So the decision delay is at least ~3 min,
  plus Fargate task start (image pull + container start). AWS measured ~6 min on average to trigger scale-out with
  60 s metrics. The 20 s high-resolution metrics AWS launched in June 2026 (~86 s to trigger) only cover the built-in
  CPU/memory metrics, not custom metrics like ours.
- **Lambda:** no explicit workers. With the SQS event source mapping in default mode, Lambda starts with 5 concurrent
  invokes and adds up to **300 per minute**, up to **1,250** per mapping (and within the account concurrency quota,
  1,000 by default). An optional *provisioned mode* (min/max event pollers) scales faster. Scale-down is effectively
  immediate. The worker count is approximate, counted from the functions' `START` / `END` log lines
  (`aws.lambda_invocations`; the `ConcurrentExecutions` metric, `aws.cloudwatch_metric.ConcurrentExecutions`, is
  written but not bound). Each execution environment also writes to its own CloudWatch log
  stream (`YYYY/MM/DD/[version]<env GUID>`), so counting distinct log streams per window gives the environment count
  (`aws.lambda_log_streams`, written but not bound to the host).
  - **How AK uses it (checked in the code):** the agent runner's SQS event source mapping has `batch_size = 10` and
    AK's `SQSConsumer` handles the records of a batch **one after another**, so one invocation with 10 messages and a
    2 s agent delay runs ~20 s. The agent runner timeout is 45 s by default (`ak-aws/serverless/variables.tf`, `agent_runner`),
    and `batch_size × maximum agent delay` has to stay under it: 10 × a 5 s maximum delay (e.g. `max_delay: 5`) is 50 s. So the
    benchmark's `aws/lambda/*` deployment folders set the agent runner timeout to **60 s** (decided 2026-11-04, PR #893 review). It also sets the
    input queue visibility timeout to **360 s** and the output queue visibility timeout to **300 s**: AWS recommends
    at least 6× the function timeout (plus the batching window, 0 s here) for an SQS event source, so Lambda can retry
    a throttled batch; 6 × 60 s = 360 s for the agent runner, 6 × 45 s = 270 s for the response handler (AK's default
    45 s timeout, unchanged). Lambda also rejects a function timeout above the visibility timeout, and AK's Terraform
    checks both queues' visibility ≥ their function's timeout (`ak-aws/serverless/state.tf`); AK's default visibility
    is 60 s on both. Message retention is **5 min** (300 s, AK's serverless default, set explicitly) on both queues
    (decided 2026-11-05, PR #893 review). On both queues the visibility timeout is ≥ retention, so a message that was picked up and not
    deleted expires before it would become visible again; that's not an exactly-once guarantee (SQS can still
    deliver a message twice). On the input queue, a message still waiting after 5 min is dropped (the client has
    timed out on it by then); the output queue's 5 min starts when the response is sent to it. Batch size, batching
    window, timeouts, visibility timeouts, retention and the minimum and maximum agent delay are saved in the run
    metadata.
  - So the number of concurrent executions is much lower than the number of requests: each
    environment handles a batch of messages, then the next batch. Example: 1000 requests at once, 2 s each, batch
    size 10, default mode: 5 invocations at first, +300 per minute (~5 per second), so all 100 batches are picked up
    after ~20 s by ~100 environments, and the last ones finish ~20 s later. That's a `ConcurrentExecutions` peak of
    roughly 100, not 1000 (rough estimate, not measured).

All autoscaling settings for the run (the `settings` that `deploy.sh` writes into `deployment.json`) are saved in the run metadata so the times can be explained later: min/max,
target, cooldowns, Lambda ESM mode / max concurrency, and the worker size (task vCPU/memory, Lambda memory).

### Graphs

- Worker count over time (desired / running, one line per scaling info fetcher) with the start and end of the step's
  load marked.
- Latency percentiles per window and queue depth over time on the same time axis.
- Tx/Rx over time across the whole step.

## Cost

What a run **actually cost**, read from the cloud's bill (on AWS, for the whole run).

### How the cost code is split

- **Cost fetcher** (`CostFetcher`, decided 2026-11-06; replaces the separate billing reader): an
  `BaseFetcher[CostInfo]` like every other fetcher, one per cloud (AWS: `CostExplorerCostFetcher`). `CostInfo` = rows
  of `CostItem(period_start, period_end, service, usd, metric)`; empty where a platform has no bill, and the cost
  columns stay blank.
- **Where it runs is the host's choice:** `CostFetcher.per_step = False` (the bill belongs to the whole run), so the
  step lists refuse it; a platform whose bill can be read per step sets `per_step = True` on its fetcher and puts it in
  `after_all_steps` (each step folder then gets its own `cost.<fetcher>.csv`); AWS puts it in `after_teardown`, which
  the optional `post-run` command runs, for (deploy start, teardown end).
- **Shared code:** the family's `store()` writes the cost CSV; the shared report code draws the cost graph. Neither
  calls a cloud API.
- Adding a cloud = its cost fetcher.

### Billed cost of each run

**Tag everything.** Every resource the runner deploys gets a `ak-bench-run-id` tag (Terraform `default_tags`).
The billed cost is AWS Cost Explorer `GetCostAndUsage` filtered by the run tag, grouped by service.

- **One tag value per host × mode** (decided 2026-11-04, PR #893 review; message type added 2026-11-05, dropped
  2026-12-12 when the mode became one `execution.mode` name, #1081): `<run-id>-<host>-<mode>`, e.g.
  `<run-id>-lambda-websocket`. Each host × mode has its own deployment, so its `cost.<fetcher>.csv` holds only that
  deployment's bill, never another host's or mode's.

- **Metric: `UnblendedCost`** (decided 2026-11-02): the usage at the rate AWS charged, **without discounts and
  credits** (Cost Explorer shows those as their own line items; the after-discount view is `NetUnblendedCost`, not
  used). The metric name is recorded with the run's billed cost.
- **AWS's own billing rules are already in it** (e.g. Fargate's per-second billing with a 1-minute minimum, SQS
  billing per API request including empty receives), so the benchmark doesn't model them.
- **The whole run only, never per step.** The tag is set once, at deploy time, and one deployment serves every step of
  both test types (1 → 10 → 100 → 1000), so every charge of that host × mode carries the same tag value
  and Cost Explorer can't tell the steps apart. Its time grain (daily, or hourly) can't separate them either: steps are
  minutes long and run back to back. The total covers set-up, every step, the waits after the steps and the time until
  tear-down, including any idle time between separate commands (`deploy`, `step`, `finish`): anything billed by the
  hour keeps running while the deployment is up.
- The tag must be activated as a cost allocation tag (management account). Tagged costs show from activation on; the
  management account can **backfill** up to 12 months (one backfill request per 24 h). Costs only appear for periods
  when the tag was actually on the resource.
- Cost Explorer refreshes at least once every 24 h (some data can arrive later), so the AWS cost fetcher is in the
  host's `after_teardown` list, run by the optional **`post-run --deployment …`** command after the run. It fits the
  existing "re-plot from existing CSVs" option. Each Cost Explorer API request costs $0.01.
- Reading after teardown: AWS's backfill docs show tag values stay with the cost data for the periods the tag was on
  the resource, so the charges of torn-down resources still carry the run tag. Not stated for deleted resources in so
  many words; confirmed on the first run (R7).
- **Daily granularity** (decided 2026-10-29): every host × mode of every run has its own tag value, so
  its billed cost is the sum of the daily rows for that value over the days the run covered (two days if it crosses
  midnight). Hourly isn't used.
- Shared or long-lived resources (e.g. a NAT gateway) can be tagged, but if they're shared across runs or used by
  other things, their cost must be listed as a fixed allocation instead.
- **Output:** `cost.<fetcher>.csv` per host × mode: the billed cost per service and in total, the metric name and
  the dates covered.
- With the mock agent, the cost covers **AK infrastructure only**; LLM token costs are excluded.

### Graphs

- Billed cost per run, by service (drawn when the cost is written: on AWS by `post-run`, once the bill is available).

## Open points

- Lambda `ConcurrentExecutions`, missing minutes: **verified 2026-11-04 (PR #893 review), `ConcurrentExecutions` has no
  datapoint in a minute with no invocations**, never a 0. AWS's docs don't say this for `ConcurrentExecutions`; it was
  checked on the deployed `aws-serverless/openai` example's agent runner (us-east-2): over 15 days of 1-minute data
  (`Maximum`, 60 s), there were 29 datapoints, all in minutes that also had `Invocations`, and no 0 values. So a
  missing minute is read as 0, but only for minutes older than the fetcher's `metric_delay_s` (decided 2026-11-04,
  see [Load-step tests](#load-step-tests-scaling-per-step)). The delay's default is still to be measured on the first
  Lambda runs.
- Not verified: whether the fixed 3 / 15 datapoint rule still applies to custom metrics (like `BacklogPerTask`) after
  AWS's June 2026 faster-scaling launch. AWS only describes the change for the built-in CPU/memory metrics. Check the
  CloudWatch alarms that the ECS policy creates once deployed.
- Not verified: the sampling interval of Cloud Run's `container/instance_count` metric (the Cloud Functions
  `instance_count` metric is sampled every 60 s). Check when Cloud Run is added.
- Not verified: whether the "Setting desired count to N" wording of ECS scaling activity descriptions is stable enough
  to parse.
- Not verified: the exact API name of the Azure Functions Flex instance count metric (the docs show both
  "Automatic Scaling Instance Count" and `InstanceCount`). Check with `az monitor metrics list-definitions`.
- ~~Which one fetcher to keep for ECS~~: decided 2026-12-13, #915, `aws.ecs_api` alone. On the first run,
  `aws.ecs_scaling_activities`' `fetch()` is called once by hand to check the wording above parses, and each
  activity's `StatusCode` and `StatusMessage` are read to confirm that a `Successful` or `Unfulfilled` activity's N is
  a desired count that was set and a `Failed` one's was not (AWS documents neither).
- ~~Whether Lambda stays on `ConcurrentExecutions` or switches to `aws.lambda_log_streams`~~: decided 2026-12-09,
  `aws.lambda_invocations` is bound (see [Lambda: `ConcurrentExecutions` bound, log streams written but not bound](#lambda-concurrentexecutions-bound-log-streams-written-but-not-bound)). Checked on run `20261212T074712Z` (2026-12-12): the per-minute maximum of its count
  against `ConcurrentExecutions` (Maximum) is equal when warm and ~1% lower in the cold-start minute (see "What the
  count means" above), so its counts are approximate; no lost lines, and `@timestamp` of the START / END lines has milliseconds.
- Whether the 1-min default wait before the after-cool-down fetch (the `after_step` list) is enough for each
  log backend (log ingestion delay differs per backend). Checked on the first runs.

## Sources (checked 2026-10-20; GCP / Azure scaling fetchers checked 2026-10-22; Lambda metrics checked 2026-10-23)

- Horizontal vs. vertical scaling terms: https://wa.aws.amazon.com/wellarchitected/2020-07-02T19-33-23/wat.concept.horizontal-scaling.en.html
- Application Auto Scaling target tracking (cooldown defaults; scale-in more conservative than scale-out): https://docs.aws.amazon.com/autoscaling/application/userguide/target-tracking-scaling-policy-overview.html
- Lambda sends metric data to CloudWatch in 1-minute intervals, when a function finishes processing an event: https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics.html
- Target tracking 3 / 15 datapoints and the June 2026 faster scaling: https://github.com/aws/containers-roadmap/issues/2113
- ECS high-resolution metrics: https://docs.aws.amazon.com/AmazonECS/latest/developerguide/target-tracking-faster-auto-scaling.html
- Lambda SQS scaling: https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html
- Lambda concurrency metrics (1-minute granularity, "active concurrent invocations", emitted for all functions, versions and aliases, view with MAX): https://docs.aws.amazon.com/lambda/latest/dg/monitoring-concurrency.html
- Lambda metric types (`ConcurrentExecutions` per function, `Max` statistic): https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics-types.html
- Lambda with SQS (batch hidden for the visibility timeout while the function runs, deleted only after it returns successfully; checked 2026-12-02): https://docs.aws.amazon.com/lambda/latest/dg/with-sqs.html
- Lambda execution environment lifecycle (the invoke phase ends once the runtime and every extension are done, then the environment is frozen; checked 2026-12-02): https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtime-environment.html
- `ConcurrentExecutions` definition ("the number of active concurrent invocations at a given point in time"; checked 2026-12-02): https://docs.aws.amazon.com/lambda/latest/dg/monitoring-concurrency.html
- Lambda log format, plain text is the default (checked 2026-12-09): https://docs.aws.amazon.com/lambda/latest/dg/monitoring-cloudwatchlogs-logformat.html
- `START` / `END` / `REPORT` line text, timeout and crash examples, INIT before Invoke (checked 2026-12-09): https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtime-environment.html
- Logs Insights discovered Lambda fields (`@type`, `@requestId`; values of `@type` not stated): https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_AnalyzeLogData-discoverable-fields.html
- Lambda log streams: https://docs.aws.amazon.com/lambda/latest/dg/monitoring-cloudwatchlogs-view.md
- ECS `awslogs` stream name format: https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_LogConfiguration.html
- ECS stopped tasks visible ≥ 1 hour: https://docs.aws.amazon.com/AmazonECS/latest/developerguide/stopped-task-errors.html
- Application Auto Scaling scaling activities (6 weeks): https://docs.aws.amazon.com/autoscaling/application/userguide/application-auto-scaling-scaling-activities.html
- Logs Insights discovered fields for Lambda (`@logStream`, `@duration`, `@type`): https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_AnalyzeLogData-discoverable-fields.html
- Logs Insights `count_distinct` is approximate: https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax-Stats.html
- Logs Insights result paging (10,000 per page): https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_GetQueryResults.html
- Cloud Run logging (`labels.instanceId`): https://docs.cloud.google.com/run/docs/logging
- Cloud Run monitoring (instance count metric): https://docs.cloud.google.com/run/docs/monitoring
- Cloud Functions `instance_count` sampling: https://docs.cloud.google.com/monitoring/api/metrics_gcp_c
- Azure Container Apps List Replicas API: https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps-revision-replicas?view=rest-resource-manager-containerapps-2026-01-01
- Azure Container Apps metrics (`Replicas`, PT1M): https://learn.microsoft.com/en-us/azure/azure-monitor/reference/supported-metrics/microsoft-app-containerapps-metrics
- Azure Functions monitoring reference (instance count metric, 30 s): https://learn.microsoft.com/en-us/azure/azure-functions/monitor-functions-reference
- Azure Functions telemetry (`cloud_RoleInstance` queries): https://learn.microsoft.com/en-us/azure/azure-functions/analyze-telemetry-data
- Cost allocation tag backfill: https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/cost-allocation-backfill.html
- Cost Explorer pricing: https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/
- Cost Explorer `UnblendedCost` vs `NetUnblendedCost` (discounts as separate line items; net = after discounts), checked 2026-11-02: https://docs.aws.amazon.com/cost-management/latest/userguide/ce-advanced.html, https://docs.aws.amazon.com/cost-management/latest/userguide/ce-exploring-data.html
- SQS `GetQueueAttributes` (`ApproximateNumberOfMessages`, `ApproximateNumberOfMessagesDelayed` = held by a delay queue, `ApproximateNumberOfMessagesNotVisible` = in flight, consistent only ≥ 1 min after producers stop): https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_GetQueueAttributes.html
- Fargate pricing: https://aws.amazon.com/fargate/pricing/
