# #786: Benchmark system for throughput, latency, scaling, resource usage and cost

A benchmark runner that deploys Agent Kernel in queue mode on each host, drives it with many concurrent clients under
open load, and records **throughput, latency (with per-stage traces), scaling, worker CPU / memory and cost** to CSVs
and graphs. Phase 1 only records and reports; phase 2 adds SLA thresholds and an after-run pass/fail check. The runner
is pluggable in two directions: one **client driver** per execution mode, and per platform a **host**
composed from small reusable implementations (fetchers placed in lists that say where in the run each one runs),
deployed by a deployment folder (Terraform + `deploy.sh` / `destroy.sh`) per host × mode. The only
change to AK itself is a `TRACE` log level with per-stage trace points on the request path.

## Terminology

- **Load:** what the benchmark controls: the number of concurrent clients. Each client is one simulated user with its
  own WebSocket connection, user identity and session; not a process (one load-generator process runs all N).
  Throughput, latency, scaling, resource usage and cost are the outputs.
- **Load step N:** N clients (N users) start at the same moment. Steps are set in config before a run (`load_steps`); default
  `1, 10, 100, 1000`. N is never requests per second.
- **Open load:** a client never waits for a response before sending its next request.
- **Test type:**
  - **burst:** each client sends one request (N requests at once).
  - **steady:** each client sends with a random interval between requests (uniform between a configured min and
    max, default 1 s and 5 s) for a configured time (default 5 min; `steady_traffic.*`), without waiting for responses.
- **Step timeline:** `before` (no load) → `load` → `cool-down` (no load, ends by the step-end rule), then the
  after-step wait and fetch of the data with history.
- **Throughput and latency window:** the span the throughput and latency columns are calculated over (e.g. 1 s;
  `step_run.throughput_latency_window_s`, renamed from `time_window_s` 2026-12-07). Fetcher readings don't use it.
- **Tx / Rx:** requests sent / responses received per second, both counted on the client.
- **Client timeout:** how long the client waits for a response before recording the request as `timeout` (default
  5 min; `step_run.client_timeout_s`). Separate from the steady load time.
- **Tier:** one separately deployed and scaled part of a deployment (an ECS service, a Lambda function).
- **Scale up / scale down:** adding / removing workers (horizontal only). Worker size is fixed per run.
- **Host:** a named bundle of per-platform implementations (`ecs`, `lambda`). Each host names its
  platform (`aws`).
- **Percentiles:** p0 / p25 / p50 / p75 / p99 / p100 only, linear interpolation (numpy `method='linear'`).
- **Billed cost:** the cloud bill for a run, for the whole run only.

## Motivation

- AK has no performance numbers for its queue pipeline. Nothing in the repo measures throughput, latency, scaling,
  resource usage or cost, so there is no baseline to set SLAs from (phase 2, #468).
- Stage timings inside AK are only visible as ad-hoc INFO lines, worded differently per path and placed inconsistently:
  - `[REQUEST START]`, `[ENQUEUED]`, `[WAITING]`, `[RESPONSE FOUND]`, `[STREAM REQUEST]`
    (`ak-py/src/agentkernel/pipeline/request_handler.py:244,250,255,269,440`); `[ENQUEUED]` also in
    `pipeline/ws/handler.py:246` and `integration/adapter/producer.py:90`.
  - `[AGENT START]` / `[AGENT DONE]` (`pipeline/agent_runner.py:74,85`) and their stream twins (`:330,348`).
  - ECS logs `[AGENT START]` at dequeue and `[AGENT DONE]` after the output send
    (`deployment/aws/containerized/akagentrunner.py:135,154`).
  - `[OUTPUT DONE]` sometimes carries only `user_id` (`pipeline/response_handler.py:290`) or the SQS message id
    (`deployment/aws/containerized/akoutputconsumer.py:69`).
  - The Lambda handlers (`deployment/aws/serverless/`) have no stage lines at all.
  - All share the `ak` logger level, and the formatter prints local time with no zone
    (`core/logger.py:42`), so lines from different hosts can't be compared on one clock.
- `logging.ak.level` rejects anything below `DEBUG`: `_LogLevelConfig.level` pattern is
  `^(INFO|DEBUG|ERROR|WARNING|CRITICAL)$` (`core/config.py:656-661`).
- An LLM call takes 1-10 s and varies a lot, which would hide what AK itself does. A mock agent with a controlled delay is needed.
  - Every agent runs through a `Runner` (`core/base.py:250`), called by `Runtime.run` between the pre-hooks and the
    post-hooks (`core/runtime.py:418`). A benchmark-side runner whose `run()` waits in place of the LLM call needs no
    AK code change.
- Hosts scale and bill in very different ways (ECS target tracking, Lambda + SQS event source mapping),
  so worker counts, resource usage and cost need per-platform code. GCP and Azure come later. See
  `research/platform-scaling-and-cost.md` and `research/resource-usage.md`.
- The benchmarked deployments need non-default settings:
  - ECS agent-runner autoscaling is off by default with `min_count = 0`
    (`ak-deployment/ak-aws/containerized/variables.tf:404-420`); the REST/IO service (`rest_service`) starts at
    `desired_count = 1` (`:158`) and autoscales 1 to 10 tasks on CPU and on memory (75%, scale-in cooldown 300 s,
    scale-out 60 s): `terraform-aws-modules/ecs`'s service module (6.10.0) has it on by default and AK's module has no
    input for it. The benchmark keeps it and tracks it like the runner (decided 2026-12-13, #915).
  - The Lambda agent runner gets SQS batches of 10 (`ak-aws/serverless/variables.tf:503`), handles the records one
    after another (`deployment/aws/serverless/core/sqs_consumer.py:42`), under a 45 s timeout (`variables.tf:391`).

## Requirements

### Principle: record and report only

- The benchmark **records** results (CSVs) and **reports** them (graphs). People read the graphs and decide.
- Phase 1 doesn't flag or judge results: no warnings like "Rx below Tx", no thresholds, alerts or pass/fail.
- It doesn't act on results: no early stop, no load, deployment or scaling changes mid-run.
- The only actions are the planned steps of a run: deploy → run the steps → after-all-steps → plot → tear down, then the optional `post-run` for
  data that's only ready later (AWS: the bill, about a day later).
- The run flow may read recorded data to know where it is (e.g. the [step-end rule](#step-timeline)). That's flow
  control, not judging.
- Errors and timeouts are a `status` on the request row. A timeout never fails the run.
- **Only exception (phase 1):** at the end of each step, if any request got no response within the client timeout,
  the run log gets a `WARNING`: "responses for `<count>` requests were not received within the timeout of
  `<client timeout>`". Log only; the run carries on.
- **Progress logging:** every command writes its progress to the run log and prints the same lines to the console:
  deploy / destroy scripts, each step's stages, the sent / ok / error / timeout / awaiting-a-reply counts every 10 s
  during the load, each cool-down poll (what each check saw, how long it has held), each fetcher read, graphs drawn,
  the deployment lock and a failed step. `INFO` lines (failures `ERROR`); they change nothing in the run.
- A collector or fetcher that fails (API error, missing permission, source switched off) leaves its columns empty and
  writes a run-log entry. The run carries on.
- Phase 2 adds an after-run SLA pass/fail check (see [Phase 2](#phase-2-sla-numbers-and-tuning)).

### Scope (phase 1)

- Queue execution pipeline only (`Request Handler → Input Queue → Agent Runner → Output Queue → Response Handler`).
  Non-queue execution is out of scope.
- Delivery: **`execution.mode: websocket`** only (one WebSocket message per reply). Since #1045 one `execution.mode`
  name carries both the transport and the reply shape, and `execution.message_type` is gone; the harness labels a
  deployment by that one name (#1081, 2026-12-12; it was `async` + `complete` before).
  - `rest` and `rest_streaming` (SSE) are never benchmarked: their blocking call breaks open load.
- Hosts:

  | Host | Platform | Deploy source | Transport | Log backend |
  |---|---|---|---|---|
  | `ecs` | `aws` | deployment folder `aws/ecs/websocket/` (Terraform `ak-aws/containerized`) | SQS | CloudWatch Logs |
  | `lambda` | `aws` | deployment folder `aws/lambda/websocket/` (Terraform `ak-aws/serverless`) | SQS | CloudWatch Logs |

- Kubernetes, GCP, Azure and NATS are out of scope, but the interfaces must allow them.
- Build order: AWS with WebSocket complete comes first.
  1. `lambda`, WebSocket complete.
  2. `ecs`, WebSocket complete.
  3. Right after the AWS hosts: Kubernetes (EKS, then bare metal), designed when it's built.

### Step timeline

- **Every step of both test types has four parts:** `before` → `load` → `cool-down` → `wait + fetch`. The first three
  are recorded (a step's graphs span the start of `before` to the end of `cool-down`); the fourth collects the data
  with history for the step. The next step starts only after it, so it starts from the minimum workers.
- In the stage list under [Run flow](#run-flow), connect + these four parts are stages 2.1–2.6; stage 2.7 writes the
  step times, `client-requests.csv` and `step-metadata.json`. The step's CSVs are built by `plot` (stage 4.1).
- **Clients connect before `before`** (decided 2026-11-23, #912): the load generator opens all N client connections
  first; `before` starts once every connect has finished or failed. So connect time is never in the latency, and
  `before` records the idle values with the sockets open. Connections close when the cool-down ends. Connect times
  aren't recorded (later, with the front door).

  ```text
  One step (not to scale; ┄ = a wait):
  |==== before ====|=========== load ===========|============= cool-down =============|┄ wait ┄|= fetch =|
  ^ step start     ^ first send (t_load_up)     ^ end of load (t_load_down)  step end ^        next step ^
  |<---------- live tracking: `during_step` list (background, every poll stored) ---------->|
  ```

  1. **before** (`step_run.before_window_s`, default 1 min): no requests. Live tracking starts here: the fetchers in the host's
     `during_step` list (worker counts, queue depth) record idle values. At the end of `before` the runner calls a
     plain `fetch()` on each fetcher in `cooldown_checks` and keeps the result as that fetcher's starting value
     (stores nothing, works on any host); the cool-down waits to get back to it. Those reads come before the first
     send, so in `per-time-window.csv` `before` runs to the first send (`t_load_up`) and `load` starts there (decided
     2026-12-01, run review 20261201T104947Z, H7). The window that contains the first send is `load` even when most of
     it is before it, so a burst's sends are never labelled `before` (decided 2026-12-03).
  2. **load:** burst: send N → last response or timeout (≤ client timeout, default 5 min). Steady: first send →
     configured time is up (default 5 min; a random 1-5 s gap between a client's sends, never waiting). The client records sent /
     received per request → Tx, Rx, end-to-end latency, errors, timeouts; request ids are stored as they're sent. AK
     writes trace lines, read after the step. Live tracking keeps polling; workers scale up.
  3. **cool-down:** no new requests; late replies are still recorded; workers scale down. Every poll runs the step-end
     check (below). When it passes (or the maximum is reached) the step ends and live tracking stops.
  4. **wait + fetch:** only when the host has `after_step` fetchers: wait for log ingestion (`step_run.after_step_wait_s`,
     default 1 min), then run the host's `after_step` list for (step start, step end): trace lines → stage durations,
     the other scaling and CPU / memory fetchers. With no `after_step` fetchers the step ends right after the cool-down.
- **What the runner does in one step:**
  1. Takes the host's step lists (see [Hosts](#hosts)): `during_step`, `cooldown_checks`, `after_step`.
  2. Starts one background task per fetcher in `during_step` at the start of `before`. Each calls `fetch_and_store` every
     `poll_interval_s` with (last poll, now), so every poll is stored straight away and nothing is stored twice.
  3. Runs `before` (at its end, reads each `cooldown_checks` fetcher's starting value with a plain `fetch()`), then
     `load`.
  4. During the cool-down, runs the step-end check every poll (see below).
  5. When the step ends, stops live tracking: a stop flag, then one last `fetch_and_store` per task so the end of the
     cool-down is recorded; a task that hasn't finished within a fixed stop timeout (30 s, internal) is cancelled. Tracking always stops before
     the next step.
  6. Only when `after_step` has fetchers: waits the configured time for log ingestion.
  7. Calls `fetch_and_store` once on each fetcher in `after_step`, for (step start, step end).
  8. Writes `client-requests.csv` and its `step-metadata.json` (`plot` builds the step's CSVs), releases the
     deployment lock; the `step` command ends (`run` then starts the next step).
- **The step ends when every check holds in the same cool-down poll,** in this order (decided 2026-11-03, PR #877
  review; checks come from the host's `cooldown_checks` list since 2026-11-06). A later check only runs once the
  earlier ones hold:
  1. **Built in, always first:** every request of the step has a response or timed out (client side). Same on every
     host, so it isn't a list entry.
  2. **Then each fetcher in the host's `cooldown_checks` list, in list order:** the runner calls its plain `fetch()`
     (reads, stores nothing) and passes the result and the starting value from the end of `before` to the fetcher's
     `is_settled(now, start) -> bool`. `is_settled()` is written once in each family base (like `store()`), so the
     harness never reads a fetcher's result type:
     - `QueueDepthFetcher.is_settled`: both queues hold nothing, counting in-flight messages (0 waiting and 0 in
       flight); a queue of the starting read missing from this read counts as not settled (a queue depth fetcher
       returns a sample for every queue on every read).
     - `ScalingInfoFetcher.is_settled`: every tier's running count is back at its starting count. `aws.ecs_api`
       overrides it to also require every tier's desired count to equal its running count (decided 2026-12-13, #915):
       the runner's backlog alarm reads late CloudWatch data, so it can raise desired after the queues are empty, and
       running stays at its starting count while the new tasks start.
     - **A read must have data from after the load ended** (decided 2026-12-01, run review 20261201T104947Z, H2): before
       `is_settled()`, the runner asks the fetcher's `has_data_after(result, t_load_down)`. `ScalingInfoFetcher.has_data_after`: every
       tier's newest `running` sample is at or after `t_load_down` (a per-minute sample is stamped at the minute's
       end). Otherwise the poll is not met. A late source (CloudWatch, about 2 min) can otherwise compare two minutes
       from before the load and pass without seeing it. Other families always return true (their reads are live).
     - `ecs` lists the queue fetcher, then the worker fetcher, so the order is requests → queues → workers.
     - `lambda` lists only the queue fetcher: **no worker check** (decided 2026-12-02). An invocation fed by SQS keeps
       its message in flight until it returns (Lambda deletes a batch only after the function returns, and the
       invoke phase ends only once every extension is done); the request handler's 45 s timeout is shorter than
       the 60 s SQS settle window, so any of its invocations started before the queues went empty has ended by then
       (raising that timeout above 60 s needs a longer `settle_window_s`). So every request settled plus both queues empty
       for 60 s means no invocation is running (`ConcurrentExecutions` counts only invocations in progress). The
       dropped `ConcurrentExecutions` check read a minute CloudWatch hadn't published yet as 0 and could end the
       cool-down on it, and held every step about 2 min longer. It holds only while every Lambda tier does all its
       work before it returns. Why in detail: `research/platform-scaling-and-cost.md`.
  - **`settle_window_s`** (constructor parameter of every fetcher, default 0): `is_settled()` must hold in every poll
    of the last `settle_window_s`, not just one. The harness applies it the same way for every fetcher, so it has no
    transport-specific code (decided 2026-11-05). SQS sets 60 s: `ApproximateNumberOfMessages`,
    `ApproximateNumberOfMessagesDelayed` and `ApproximateNumberOfMessagesNotVisible` are all approximate, so one poll
    reading 0 isn't enough (decided 2026-11-03). SQS `waiting` = visible + delayed (a message held back by a delay
    queue isn't picked up yet), so a message on hold keeps the queue from reading empty (decided 2026-11-29, #914).
  - **Start-up checks** (before anything is deployed): every fetcher in `cooldown_checks` has `is_settled()` (the
    scaling and queue depth families do; resource usage, trace and cost don't), and a scaling fetcher there must give a
    `running` count (its `count_types`, decided 2026-11-05). The runner refuses the host otherwise, naming the host and
    the fetcher. A `desired`-only fetcher (e.g. `aws.ecs_scaling_activities`) would leave the check nothing to compare.
  - A host with an empty `cooldown_checks` list ends the step once every request is settled.
  - A read that fails or returns no value counts as not met for that poll (and writes a run-log entry); the next poll
    checks again. If it never succeeds, the maximum cool-down ends the step. Such a poll also breaks the
    `settle_window_s` run, so it starts again (decided 2026-11-04, PR #893 review).
  - **Maximum cool-down** (`step_run.max_cooldown_s`, default 30 min from the end of `load` (was 45, decided 2026-12-13); a host can override it in `host_settings`): the step ends anyway and
    records `cooldown_max_reached = true`. 30 min is expected to be enough for every host to scale in, so the next step
    assumes the system is settled: no steps are skipped and the next step isn't marked (decided 2026-11-05, PR #893 review).
  - A fetcher in `cooldown_checks` doesn't have to be in `during_step`; its recorded values then come from an
    after-step `fetch_and_store()`.
- **What is captured when:**
  1. **Live, from the start of `before` until the cool-down ends** (background tasks, every poll stored):
     - client: scheduled send, sent, first chunk, complete and status per request → end-to-end latency, Tx / Rx,
       errors, timeouts;
     - the `during_step` list, each fetcher polled at its own `poll_interval_s`, start to start (the read's own time
       counts towards the interval; decided 2026-12-01, H3; 0 = read again as soon as the last read returns, 2026-12-07):
       worker counts from `aws.ecs_api`
       (`ecs`; none on `lambda`) and queue depth from `SqsQueueDepthFetcher` (both hosts). No CPU / memory fetcher:
       every AWS CPU / memory source has history, so it's in `after_all_steps` (both hosts; `ecs` decided 2026-12-13, #915).
  2. **Cool-down only:** the built-in client check, then the `cooldown_checks` list through `fetch()` and
     `is_settled()`; it only decides when the step ends.
  3. **After each step's cool-down,** after the wait, the `after_step` list for (step start, step end): empty on both
     hosts (`lambda` decided 2026-12-06; `ecs` decided 2026-12-13, #915), so steps run back to back. A fetcher there
     would read history once per step, e.g. `TraceFetcher` → stage timestamps per request, joined to the client rows
     by `request_id` → stage durations.
  4. **Outside the steps:** the `after_all_steps` list after the last step, by the `after-all-steps` command, before
     `plot`: each per-step fetcher once per step over that step's own time range (`lambda`: `TraceFetcher`,
     `aws.lambda_invocations` (approximate worker counts), `aws.lambda_insights`; `ecs`: `TraceFetcher`, `aws.ecs_container_insights`), each
     whole-run fetcher once (none on AWS); the `after_teardown` list by the optional `post-run` command (AWS: billed cost, ~1 day after).
- **Run timeline (one host × mode):**

  ```text
  |= 1 deploy =|======== 2 step, step, ... ========⏸|= 3 after-all-steps =|= 4 plot =|= 5 finish =|┄ ~1 day ┄|= 6 post-run =|
  ```

  Each part is its own command (see [Selecting what to run](#selecting-what-to-run-cli)); `ak-bench run` chains 1–5 (⏸ is its wait).
  1. **`deploy`** (minutes): deploy with every resource tagged
     `ak-bench-run-id=<run-id>-<host>-<mode>`, record the run metadata, print the deployment id.
  2. **`step`, once per step run:** one test type at one step number. `run` uses the default order: step numbers
     1 → 10 → 100 → 1000; for each, a steady step run, then a burst step run. Every step run is the four-part step
     above, with its own live tracking and its own after-step fetch (when the host has `after_step` fetchers), and writes its own raw files (the client's
     `client-requests.csv` and each fetcher's file) and `step-metadata.json`.
  3. **`after-all-steps`:** wait what's left of `after_all_steps_wait_s` (default 300, 5 min) since the last step ended (the
     deploy start if no step ran; skipped when the list is empty; the same from `run` and by hand), then run each
     per-step fetcher of the `after_all_steps` list over every step's own range into its step folder, and each
     whole-run fetcher once over (deploy start, now) into the deployment folder.
  4. **`plot`:** build each step's CSVs from its raw files, then draw the graphs (any time, as often as needed; each
     time rebuilds the CSVs with whatever data is in by then).
  5. **`finish`:** tear the deployment down; it reads no data and draws no graphs.
  6. **`post-run`** (optional, only for a host with an `after_teardown` list), once the data is ready: AWS runs Cost
     Explorer for each host × mode's tag value (~1 day after teardown); writes its `cost.<fetcher>.csv` and draws
     only the billed cost graph.

### Throughput and latency

- Throughput: per window, Tx, Rx, errors and timeouts, counted on the client. Needs nothing from the backend.
- Latency: per request, end-to-end (`complete − sent`) and status. Per window: percentiles of the requests completed in
  it.
- **Latency traces:** per request, the AK stage timestamps from the trace logs, joined to the client times by
  `request_id`.
  - A `TraceFetcher` per log backend (not per host) fetches the step's trace lines after its cool-down and returns
    a `TraceInfo` (`{request_id: {stage: ts}}`). Parsing is shared and lives in AK. It extends
    `BaseFetcher[TraceInfo]` and sits in the host's `after_all_steps` list (both hosts, read per step at the end
    of the run) (logs have history; see [Hosts](#hosts)).
  - Per request, one duration per request-path `TraceStage` value (previous stage → this stage), plus `CLIENT_RECEIVED`
    (`RESPONSE_DELIVERED` → client received). Empty when either point is missing. `AGENT_DONE` follows
    `AGENT_FIRST_CHUNK` in a streaming mode and `AGENT_START` in a whole-reply mode (`AGENT_FIRST_CHUNK` is streaming
    only), so a stage that doesn't run in a mode is simply empty (PR #893 review).
  - **Not traced: work before the handler.** The first stage, `REQUEST_HANDLER_START`, is written when AK's handler
    starts. Authentication (the identity dependency, an API Gateway authorizer) and request parsing run before it, so
    their time is in the client's `sent → REQUEST_HANDLER_START` duration, not in any AK stage (PR #1002 review).
  - A stage logged twice for one request (a redelivered message) keeps its earliest time (decided 2026-11-27, #914).
  - Percentiles are computed over requests, never per worker first.

### Scaling

- Horizontal scaling only, recorded for every step of both test types, per tier.
- `ScalingInfoFetcher` ABC: one class per **way** of reading worker counts on one platform (not one per cloud, not one
  per deployment type).
  - `name` (registry name, used in CSV columns) and `count_types` (the counts it gives, e.g. `{"desired",
    "running"}`), plus the `BaseFetcher` constructor parameters `poll_interval_s` and `settle_window_s` (see
    [Hosts](#hosts)).
  - Extends `BaseFetcher[ScalingInfo]` (see [Hosts](#hosts)): `fetch(run, deployment, start, end) -> ScalingInfo` is
    the only method a subclass writes (reads, stores nothing). `store()` and `is_settled()` are written once in
    `ScalingInfoFetcher` (`aws.ecs_api` overrides `is_settled()`, see the cool-down check); `fetch_and_store()` (calls `fetch()`, then `store()`) once in `BaseFetcher`.
  - Where it runs is set by which of the host's lists it's in, not by the fetcher: `during_step` = a background task
    calls `fetch_and_store` every `poll_interval_s` with (last poll, now), from the start of `before` until the
    cool-down ends; `after_step` = `fetch_and_store` once per step for (step start, step end), after the cool-down
    and the configured wait; `cooldown_checks` = `fetch()` + `is_settled()`.
  - `ScalingInfo` = count samples `(ts, tier, count_type, value)`.
  - Loops over the `Deployment.resources` (tier → resource ids) from `deployment.json`, so adding a tier changes
    only the deployment folders.
  - Generic fetchers take constructor parameters (e.g. one CloudWatch metric fetcher given namespace, metric,
    dimension).
- A host can bind several scaling fetchers. Every bound fetcher runs; there is no config switch for fetchers. All
  are recorded side by side, never reconciled. The harness never branches on host kind.
- The one that ends the cool-down is the one the host puts in `cooldown_checks` (replaces the "first in the list is
  the primary" rule, 2026-11-06). It must give a `running` count (decided 2026-11-05; checked at start-up, see
  [Step timeline](#step-timeline)).
- A fetcher can be written but not bound (`aws.lambda_log_streams`, `aws.ecs_scaling_activities`): the class exists,
  no step run uses it. Binding it is a manual edit of the host registry.
- **`ecs`: one fetcher per family** (decided 2026-12-13, #915): `aws.ecs_api` (scaling; the cool-down check needs its
  `running` count) and `aws.ecs_container_insights` (per-task CPU / memory) are bound. `aws.ecs_scaling_activities`
  and `aws.ecs_service_metrics` are written and tested but not bound, like Lambda's spares; a comment in the host
  registry says how to swap them in.
- Phase 1 fetchers:

  | Fetcher | Gives | Host and lists |
  |---|---|---|
  | `aws.ecs_api` (`DescribeServices`) | desired, running | `ecs`: `during_step`, `cooldown_checks` |
  | `aws.ecs_scaling_activities` | desired (exact decision times) | written, not bound (decided 2026-12-13, #915; one fetcher per family) |
  | `aws.lambda_invocations` (approximate: invocations from their cold-start INIT, or `START`, to their `END` log line, one sample per change) | running | `lambda`: `after_all_steps` (per step, decided 2026-12-09) |
  | `aws.cloudwatch_metric.ConcurrentExecutions` (`Maximum`, 60 s) | running | written, not bound since 2026-12-09 (one value per minute) |
  | `aws.lambda_log_streams` (environments with a `REPORT` line per period, counts only) | running | written, not bound; added to a list by hand if needed |

- **`aws.lambda_invocations`: approximate busy workers from the `START` / `END` lines** (decided 2026-12-09, #914). Every
  invocation writes `START RequestId: <id>` when it starts and `END RequestId: <id>` when it ends (an invocation that
  times out or crashes too). Per tier, the fetcher reads both lines from the tier's log group, pairs them by request
  id into (start, end) spans and counts the spans open at each moment: one `running` sample per change, at its own
  millisecond, plus one at the step start and one at its end. The read covers exactly the step (rewritten
  2026-12-14 to the step-edge rules: nothing outside the step is read), and the lines are paired inside each log
  stream (one stream is one worker, one request at a time). A pair cut by the step edge is normal: a START with no END
  stays open to the step end, an END first on its stream counts from the step start. A lost line is judged from the
  worker's own lines: an END with no START that is not the first on its stream, or a START followed by another
  request's START on the same stream; the run log gets one `ERROR` each, and an `INIT_REPORT` (failed init) with no
  request after it, older than `timeout_s` before the step end, gets one too. **INIT is counted** (decided
  2026-12-12, as `ConcurrentExecutions` does): each span opens at `END − Duration − Init Duration` of the request's
  `REPORT` line (a REPORT also closes the span when END is lost), minus the `Init Duration` of any `Phase: init`
  `INIT_REPORT` line (an init that failed, no request id) before the stream's first request (`Phase: invoke` ones are
  inside `Duration`), or at its START if earlier. Warm, that is its START. With no REPORT read, the stream's first
  request opens at its `INIT_START` when that is at most 12 s before its START (else a spare worker, whose idle time
  AWS doesn't count), or at its failed init's start; an `INIT_START` with no START counts only within 12 s of the step
  end. Image functions log no `INIT_START`, so there the init is seen only in REPORT's `Init Duration`. Known limit:
  when a step is cut off at `max_cooldown_s`, a request's REPORT line may not be logged before the step ends. Without
  it, a cold start can't be told from a spare worker. So on a zip tier a spare whose `INIT_START` is at most 12 s
  before its START is counted from its `INIT_START` (up to 12 s of idle time counted as busy, kept on purpose: it
  shows the step was cut off with workers busy). On an image tier, which logs no `INIT_START`, a booting worker isn't
  seen until its START, and one with no START by the step end isn't counted. Without INIT,
  the cold-start peak was 605 against `ConcurrentExecutions`' 956 (run `20261210T151802Z`). Provisioned concurrency /
  SnapStart inits (not for a request) must not be counted if a host adds them.
  **What the number means:** how many workers are busy (in INIT or running a request) at the same moment, the same
  thing `ConcurrentExecutions` counts. A worker that is up but waiting for a request is not counted. Workers created is
  a different number: one `INIT_START` line per worker (zip functions only; image functions log none). **Limitation: the count is approximate.** AWS counts a
  cold-start request from when it reaches Lambda; our span opens when INIT starts, so the worker setup in between
  (about 190 ms, up to about 650 ms) is missed. Lambda doesn't log when a request reaches it (a new worker's first line
  is `INIT_START`, or `START` on an image function), so the logs can't give that time. On run `20261212T074712Z`: the same as AWS when warm, about 1%
  lower in the cold-start minute (934 vs 942). The exact count needs X-Ray active tracing with a 100% sampling rule
  (the `AWS::Lambda` segment starts when Lambda receives the invoke) and a fetcher reading it; not done (cost, and
  unchecked that the segment starts before `INIT_START`). See `research/platform-scaling-and-cost.md`. The
  span count is shared maths (`fetchers/common/open_spans.py`, no SDK): any platform whose request logs give a start
  and end, or a start and a duration (Cloud Run, Azure Functions, Container Apps, ALB access logs), uses it too.

- **`aws.cloudwatch_metric.ConcurrentExecutions`: missing minutes** (decided 2026-11-04, PR #893 review). Lambda sends
  no datapoint in a minute with no invocations (verified, see `research/platform-scaling-and-cost.md`), so the fetcher
  reads a minute with no datapoint as 0 once it's older than its `metric_delay_s` constructor parameter (starts at
  120 s, decided 2026-11-27, #914; replaced by the value the first Lambda runs measure, R2). Newer minutes without a datapoint aren't returned yet (their data may still be on
  its way). A lookback with no datapoints at all (an idle tier)
  gives 0 for every minute older than `metric_delay_s`; the fetcher returns no value (poll not met) only when the read
  fails (API error, missing permission) or no minute is old enough yet. A CloudWatch delivery gap can't be told
  apart from an idle minute, so it's read as 0 too: accepted (decided 2026-11-05, PR #893 review). The `lambda` host
  read it only in `after_all_steps` (per step, at the end of the run, decided 2026-12-06), never to end the cool-down
  (decided 2026-12-02); since 2026-12-09 it is written but not bound (see the table above). Only this AWS fetcher has the parameter; it isn't in `ak-bench.yaml`.
  - The read also stops at `now − metric_delay_s`, so with `after_all_steps_wait_s` (counted from the last step's end)
    shorter than `metric_delay_s` the last minute or so of the last step's cool-down is never stored; earlier steps
    are read long after they ended, so all their minutes are known. Lambda runs set the wait `≥ metric_delay_s`
    (decided 2026-11-27, #914, for `after_step_wait_s`; moved to `after_all_steps_wait_s` 2026-12-06); 300 s, since
    Logs Insights also missed trace lines ingested 2 min earlier in the 2026-12-01 run (R3; decided 2026-12-02).
- **`aws.lambda_log_streams`: counts only** (decided 2026-11-05). One Logs Insights query per function over the
  `REPORT` lines (`stats count(*) by @logStream, bin(<period_s>)`); the fetcher counts the rows of each period and
  returns one `running` count per tier per period (`ts` = the period's end), no worker spans. It counts environments
  that finished an invocation in the period, so `period_s` stays at 1 min or more (invocations last up to the 60 s
  agent runner timeout). Same missing-period rule as above, with its own `log_delay_s` (log ingestion delay).

- Queue depth at each reading's time (input and output separately) from a `QueueDepthFetcher`, chosen by transport (`sqs`). It
  extends `BaseFetcher[QueueInfo]`; `QueueInfo` = samples `(ts, queue, waiting, in_flight)`. SQS only gives the
  current depth, so `SqsQueueDepthFetcher` is in `during_step` and in `cooldown_checks` with
  `settle_window_s = 60`.
- **Later** (with the summary CSV, see [Later: summary CSV and graphs comparing the steps](#later-summary-csv-and-graphs-comparing-the-steps)):
  derived per step, per tier and per fetcher, from `t_load_up` (first send) and `t_load_down` (end of load):
  - scale up: decision delay, first new worker, scale-up done, backlog drained;
  - scale down: scale-down start, scale-down done;
  - counts: `workers_before_up`, `workers_peak`, `workers_before_down`, `workers_after_down`;
  - rate in workers / min: workers added ÷ (scale-up done − `t_load_up`), workers removed ÷ (scale-down done −
    `t_load_down`); never divides by 0, empty for a step that didn't scale (decided 2026-11-03);
  - a 1-minute value (Lambda's metric) is already stored at the end of its minute (see `BaseFetcher` under Hosts):
    "10:01 → 61" = reached by 10:02:00;
  - a count with no source stays empty; a step that didn't scale records e.g. 1 → 1.

### Resource usage (CPU and memory)

- CPU and memory of every tier's workers over the whole step timeline, every step of both test types. Per worker where
  the platform gives it, otherwise per tier.
- `ResourceUsageFetcher` ABC, separate from `ScalingInfoFetcher` (different sources and delays; scaling must work with
  no resource usage fetcher).
  - Extends `BaseFetcher[ResourceUsage]`, so the same methods and parameters as `ScalingInfoFetcher`: `name`,
    `poll_interval_s`, `fetch(run, deployment, start, end) -> ResourceUsage` (the only one a subclass writes),
    `store()` (once in `ResourceUsageFetcher`), `fetch_and_store()`. It has no `is_settled()`, so it can't be in
    `cooldown_checks`.
  - **`ResourceSample`: one reading** of one metric for one worker (or whole tier) at one time:
    - `ts`: when the reading was taken.
    - `tier`: which tier it belongs to (a key of `Deployment.resources`, e.g. `runner`).
    - `worker`: task id or Lambda log stream; `None` when the source only gives a whole-tier value.
    - `metric`: what was read: `cpu_pct`, `mem_pct` or `mem_mb`.
    - `stat`: `value` for a single raw reading; `min` / `avg` / `max` when the source already aggregated it (ECS
      service metrics across tasks; Lambda readings reduced per log stream × window in the query).
    - `value`: the number.
    - Examples: `(10:04:00, runner, task-1a2b, cpu_pct, value, 37.5)` from Container Insights;
      `(10:04:00, runner, None, cpu_pct, max, 81.0)` from the ECS service metrics.
  - **`ResourceUsage`: everything one `fetch()` call returns**: a list of `ResourceSample`s across every tier, worker,
    metric and time in `[start, end]`. A wrapper rather than a bare list so per-fetch details (e.g. what the source
    was missing) can be added later without changing the signature, same as `ScalingInfo`.
  - The shared resource collector turns the samples into the per-window percentile columns and
    `resource-usage.<fetcher>.csv`. Fetchers never compute percentiles; the only reduction inside a fetcher is the Lambda
    query's per log stream × window step, to stay under the Logs Insights row limit.
  - Units: CPU as % of one worker's allocation; memory in MiB and as %.
  - **No CPU on Lambda:** AWS gives no Lambda CPU utilization (Lambda Insights only has CPU time), so Lambda records
    memory only and its CPU columns stay empty.
  - Shares the CloudWatch metric / Logs Insights helpers with the scaling fetchers and TraceFetcher.
- Phase 1 fetchers:

  | Fetcher | Gives | Host and list |
  |---|---|---|
  | `aws.ecs_service_metrics` (`AWS/ECS` CPU / memory, per service; the generic `CloudWatchMetricResourceFetcher`) | min / avg / max per tier | written, not bound (decided 2026-12-13, #915; one fetcher per family) |
  | `aws.ecs_container_insights` (performance log events, `Type = "Task"`) | per task | `ecs`: `after_all_steps` (per step, decided 2026-12-13, #915) |
  | `aws.lambda_report_memory` (`REPORT` `Max Memory Used`) | memory per environment | written, not bound since 2026-12-07 (one fetcher per family) |
  | `aws.lambda_insights` (Lambda Insights extension) | memory per environment | `lambda`: `after_all_steps` (per step), on by default |

- Lambda Insights: the `aws/lambda/*` deployment folders add the layer to the zip functions when on (the `layers`
  variable exists on every function, `ak-aws/serverless/variables.tf:309,328,349`, ...) and install the extension in
  the agent runner's image (its Dockerfile); `host_settings.lambda.lambda_insights: false` switches it off on all of
  them (applied at `deploy`).
- Lambda Logs Insights queries reduce in the query (per log stream × window), not by fetching raw invocations.
  - The window is a `bin()` of `bin_s` (constructor parameter, default 60 s, like `aws.lambda_log_streams`' period);
    each sample's `ts` is the bin's end; both Lambda fetchers record `mem_mb` and `mem_pct` with `stat` `max` and
    `avg` (decided 2026-11-27, #914).
  - `aws.lambda_insights` has a `per_log_stream` constructor parameter (default `true`): `worker` = log stream, or
    per-tier values grouped by `function_name` when R4 shows the stream isn't one per environment. Set in the host,
    never guessed. Events without `function_name`, and `/aws/lambda-insights` not existing yet, give no samples
    (empty columns), not a failure.
  - `aws.lambda_insights` picks and bins events by their invocation start `_aws.Timestamp`, not `@timestamp`: the
    extension writes an event only when its environment is next invoked or shut down (AWS: up to 20 min), so
    `@timestamp` is minutes late. It searches `@timestamp` from the window start to the time of the read; environments
    still idle then have no event yet: they shut down 10.8-11.9 min after their last invocation in the 2026-12-01
    run, after the 300 s wait, so the last step's environments usually miss their last invocation (a burst step: few
    or no rows; `aws.lambda_report_memory`, written but not bound, is complete) (decided 2026-12-02); earlier steps are read at the end of the
    run (decided 2026-12-06). See research/resource-usage.md.
  - **Known limitation (AWS):** [Lambda Insights known issues](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Lambda-Insights-Troubleshooting.html): "if the function stops being invoked for an
    extended period and there is still event data in the buffer, this data can be delayed until Lambda shuts down the
    idle sandbox. When Lambda shuts down the sandbox, we flush the buffered data." In the 2026-12-06 run every step,
    not only the last, still missed some environments' last invocation 65 min later (more than AWS's "as high as 20
    minutes"), so a longer wait doesn't fix it. Full quote and numbers in the Scratches notes.
- **Logs Insights time-range splitting** (shared helper, every log-based AWS fetcher; decided 2026-11-27, #914): a
  query cut off at the 10,000-row limit is re-run as `ceil(recordsMatched / 10,000)` sub-ranges, recursively. Each
  sub-query filters `@timestamp` to a half-open range (both `StartQuery` ends are inclusive) and, for a `stats ...
  bin()` query, splits on bin boundaries, so no event or bin is counted twice. A `bin()` is written in minutes
  (`bin(<size / 60>m)`, sizes of whole minutes from 1 to 60): Logs Insights caps a `bin()` value at 60 for `s`, so
  `bin(300s)` would run as 60 s (AWS query functions docs, checked 2026-11-29, #914).

### Cost

- **Read by a `CostFetcher`** (decided 2026-11-06, replaces the separate `BillingReader`): it extends
  `BaseFetcher[CostInfo]` like every other fetcher (`fetch(run, deployment, start, end) -> CostInfo`, `store()`
  writes `cost.<fetcher>.csv`). `CostInfo` = rows of `CostItem(period_start, period_end, service, usd, metric)`; empty where a
  platform has no bill.
  - Where it runs is the host's choice. A platform whose bill can be read per step can set `per_step = True` on its
    cost fetcher and put it in `after_all_steps` (each step folder then gets its own `cost.<fetcher>.csv`). AWS puts it
    in `after_teardown`, run by `post-run`, for (deploy start, teardown end).
  - Cost Explorer still has the charges of resources that were torn down, with the tags they had while running (the
    tag is recorded with the usage), so reading after teardown works; confirmed on the first run (R7).
- **AWS: `CostExplorerCostFetcher`, one number per run:**
  - **billed:** AWS Cost Explorer `GetCostAndUsage` filtered by the run tag (one value per host × mode,
    built from `deployment`), grouped by service. Whole run only.
    - Metric: **`UnblendedCost`**, the usage at the rate AWS charged, **without discounts and credits** (those are
      separate line items; `NetUnblendedCost` is the after-discount view, not used). Recorded with the billed cost.
    - The tag is set **at deploy time**: the deployment folder's Terraform puts
      `ak-bench-run-id=<run-id>-<host>-<mode>` on every resource it creates (Terraform `default_tags`). The value is unique per host × mode (decided
      2026-11-04, PR #893 review; message type added 2026-11-05, folded into the one mode name by #1081), so each host × mode's `cost.<fetcher>.csv` holds
      only its own deployment's bill. A new run gets new values.
    - **All the steps together, never per step:** one deployment, tagged once, serves every step of both test types,
      so the bill can't tell the steps apart. It's read once, after all the steps have run.
    - Cost Explorer records every charge with the tags of the resource it came from, and the query returns **only
      charges from resources carrying this host × mode's tag value**. Nothing from other hosts, modes,
      runs or other workloads on the account is included.
    - Daily granularity is enough: the run's billed cost is the sum of the daily rows for that tag value over the
      run's days (two days if it crosses midnight). Hourly granularity is not used.
    - Account prerequisite: `ak-bench-run-id` is activated once as a cost allocation tag (management account);
      otherwise the tag filter returns nothing. Costs only show for periods when the tag was on the resource.
    - AWS's own billing rules (e.g. Fargate's 1-minute minimum, SQS billing per API request) are already in the
      bill, so the benchmark doesn't model them.
    - Covers set-up, every step, the waits after the steps and the time until tear-down, including any idle time
      between separate commands (anything billed by the hour keeps running while the deployment is up). LLM token
      cost excluded (mock agent).
    - CloudWatch Logs Insights query charges from the benchmark's own fetchers are excluded: they're the cost of
      measuring, not of running AK (decided 2026-11-05, PR #893 review).

### Benchmark project

- A standalone project in a new top-level `benchmark/` directory with its own `pyproject.toml` (uv), like `e2e/`.
  Not part of the `agentkernel` package.
  - Depends on `agentkernel` for `TraceStage` and the trace-line parser, and for the benchmarked app.
  - The harness and the app use only AK's public API (`agentkernel.core`, `agentkernel.identity`,
    `agentkernel.secret`, `agentkernel.<framework>`), never AK internals such as `core/util/` or private config
    classes (decided 2026-11-24, #912).
  - The benchmarked app (mock agent) is `benchmark/app/`, its own uv project like `e2e/app/`, since it is deployed
    and the harness isn't (decided 2026-11-23, #912).
  - The cloud-free tests of the harness (decided 2026-11-23, #912) and of the app in `benchmark/app/` (decided
    2026-11-25, #912) run in the repo's test workflow.
  - Cloud SDKs (`boto3`), data and plotting libraries are dependencies of this project only.
  - Code split by role, not by topic (decided 2026-11-24, #912):
    - `fetchers/`: the only code that calls a cloud or platform SDK. `fetchers/core/` holds the `BaseFetcher`
      contracts; then one folder per platform called (`aws/`, later `gcp/`, `kubernetes/`, ...), each with one
      subfolder per fetcher family (`scaling/`, `resources/`, `trace/`, `queue_depth/`, `cost/`).
    - `hosts/`: the host bundles and the registry; `load/`: talks to the deployed app; `run/`: the commands and the
      step; `results/`: the CSVs, metadata and graphs, from the stored files only.
    - A `core/` folder only where there are contracts, a `common/` folder for shared helpers that aren't contracts
      (e.g. `fetchers/aws/common/`); neither is created empty.
- Components are classes with one responsibility each.
- **Its own config file**, `ak-bench.yaml`, not `AKConfig`. Departure from the "reuse existing configuration" house
  pattern, because these are benchmark settings, not AK runtime config. Example with every key (decided 2026-11-06;
  values are the defaults, `# no default` marks a made-up value):

```yaml
  hosts: [ecs, lambda]             # default: all registered hosts
  modes: [websocket]               # default: all with a client driver (phase 1: websocket)
  test_types: [steady, burst]      # default: both
  load_steps: [1, 10, 100, 1000]   # saved by deploy (state.json)

  step_run:
    before_window_s: 60
    max_cooldown_s: 1800           # 30 min
    after_step_wait_s: 60          # wait before the after-step fetch
    after_all_steps_wait_s: 300    # 5 min; after-all-steps waits this long after the last step ended; at least the slowest fetcher's data delay
    client_timeout_s: 300
    throughput_latency_window_s: 1 # no default
    cooldown_poll_interval_s: 10   # time between two cool-down polls (step-end check)
    cooldown_lookback_s: 180       # how far back each cooldown_checks fetch() reads

  steady_traffic:
    min_send_interval_s: 1
    max_send_interval_s: 5
    load_time_s: 300

  fetchers:                        # settings per fetcher, by its registered name
    default:
      poll_interval_s: 5           # no default; 0 = read again as soon as the last read returns; for a during_step fetcher not listed here
    aws.ecs_api:
      poll_interval_s: 5           # no default
    sqs:
      poll_interval_s: 0           # read again as soon as the last read returns: short in-flight peaks are missed otherwise

  host_settings:                   # per-host settings
    lambda:
      lambda_insights: true        # applied by deploy
      max_cooldown_s: 1800         # optional, overrides step_run.max_cooldown_s

  mock_agent:                      # left out = the real agent; read by deploy
    min_delay: 2                   # seconds
    max_delay: 4                   # seconds
  ```

  - Loaded with pydantic-settings' own YAML source, not AK's internal config loader (decided 2026-11-24, #912).
  - The other fetcher settings (`settle_window_s`, `metric_delay_s`, `period_s`) stay in the host code: they follow how
    that host's source behaves.
  - **Per-minute, late data (CloudWatch), two fetcher settings** (written down 2026-12-01, run review 20261201T104947Z):
    - `period_s` (default 60): **how long one number covers.** CloudWatch gives one number per minute, e.g. "11:01 to
      11:02: 5 workers", saved with the minute's end time (11:02); the graphs draw it across 11:01 to 11:02. A fetcher
      that reads a value at one moment (SQS) leaves it unset. The Lambda memory fetchers call it `bin_s`.
    - `metric_delay_s` (default 120, CloudWatch metric fetcher only; the Lambda log-stream counter's is `log_delay_s`):
      **how late CloudWatch publishes a minute.** The 11:01-11:02 number can be read from about 11:04; the fetcher
      never reads the newest 2 minutes, so it never gets a half-finished minute.
    - Together: a load ending at 11:31:20 is in the 11:31-11:32 number, readable from about 11:34. So a cool-down
      check on such a fetcher waits for a minute from after the load (`has_data_after()`; the `lambda` host has
      none, see [Step timeline](#step-timeline)), and `after_all_steps_wait_s` must be at least
      `metric_delay_s` on Lambda, or the last step's last minutes are blank in the graphs (Lambda runs use 300 s, see R3).
  - See [Mock agent](#mock-agent) for the `mock_agent` rules.
  - `hosts`, `modes`, `test_types` and `load_steps` are also CLI arguments; see L3.
- The host registry and the driver factory have built-in short names only, no dotted-path bring-your-own: only the AK
  team runs the benchmark, so a new host or driver is a new built-in (decided 2026-11-23, #912). An unknown name →
  error naming the built-ins.
- A `fetchers.<name>` key that no fetcher of any registered host has (e.g. a typo) is refused before anything is
  deployed, naming the key and the known fetcher names (decided 2026-11-23, #912; checked against every host so one
  `ak-bench.yaml` serves them all).

```mermaid
graph LR
    CLI["CLI"] --> ORCH["Run orchestrator<br/>(per host × mode)"]
    ORCH --> HOST["Host bundle<br/>(host registry)"]
    ORCH --> DEP["Deployment folder<br/>(deploy.sh / destroy.sh)"]
    HOST --> IF["Fetchers (one base class, BaseFetcher)<br/>scaling, resource usage, trace,<br/>queue depth, cost"]
    ORCH --> SR["Step runner (per step)"]
    SR -->|"during_step: background,<br/>before → end of cool-down"| IF
    SR -->|"cooldown_checks: fetch() + is_settled()"| IF
    SR -->|"after_step: once,<br/>after cool-down + wait"| IF
    ORCH -->|"after_all_steps; after_teardown (post-run)"| IF
    SR --> LG["Load generator"]
    LG --> DRV["ClientDriver"]
    DRV -->|WebSocket| AK["AK app<br/>(mock runner, in_memory sessions, TRACE on)"]
    ORCH --> SHARED["Shared: collectors, step-end check,<br/>CSVs, plots"]
```

### Selecting what to run (CLI)

- One CLI, `ak-bench`. **The run is split into commands that can be run one at a time** (decided 2026-11-06), so a
  person can deploy once, run single steps when they choose, read the after-all-steps data, plot, and tear down.
  `ak-bench run` chains them.

  | Command | What it does |
  |---|---|
  | `deploy --host <h> --mode <m> [--run-id <id>] [--build-ak-local]` | Deploys one host × mode (runs its deployment folder's `deploy.sh`), tags every resource, writes `run-metadata.json` and the deployment's `state.json` (the saved `Deployment`, the load steps from `ak-bench.yaml`, step windows, teardown time). Prints the **deployment id**: the tag value `<run-id>-<host>-<mode>`. Starts a new run id unless `--run-id` is given (to put several deployments in one run folder); refuses a host × mode that already has a deployment in that run, since the tag value and folder would clash. `--build-ak-local` deploys agentkernel built from the ak-py working tree instead of PyPI (see [Deployment folders](#deployment-folders)). |
  | `step --deployment <id> --test-type steady\|burst --step <N> [--replace]` | Runs **one** step run (the four parts of the [step timeline](#step-timeline)) with the host's `during_step`, `cooldown_checks` and `after_step` lists. `--step` is one number, not a list, and must be one of the load steps in the deployment's `state.json`. Writes `step-<N>/`: the raw files, `client-requests.csv` and `step-metadata.json` (the step CSVs are built by `plot`). |
  | `step --deployment <id> --force-unlock [--yes]` | Clears a deployment lock held from another machine and runs no step (see the lock rules below). `--yes` skips the confirmation. |
  | `plot --deployment <id>` or `--run-id <id>` | For each step run so far, builds `per-request.csv` and `per-time-window.csv` from the files in its folder, then draws its graphs into the same `graphs/` folders. Any time, as often as needed: each time rebuilds the CSVs with whatever data is in by then. Logs a `WARNING` naming the steps whose per-step after-all-steps data isn't read yet (only with per-step `after_all_steps` fetchers). |
  | `after-all-steps --deployment <id>` | Waits what's left of `after_all_steps_wait_s` since the last step ended (skipped with an empty `after_all_steps` list), then runs each per-step `after_all_steps` fetcher over every step's own (start, end) into its step folder (a step folder without `client-requests.csv` is skipped with a run-log line), then each whole-run fetcher once over (deploy start, now) into the deployment folder, and records `after_all_steps_at` in `state.json`. Refuses a deployment already torn down. Can be run again: it reads every range again and replaces what it stored. |
  | `finish --deployment <id>` | Logs the same `WARNING` as `plot` (teardown can delete what `after-all-steps` reads), then tears down (`destroy.sh`), records the teardown time; refuses a deployment already torn down. Says whether `post-run` is needed (an `after_teardown` list that isn't empty). |
  | `post-run --deployment <id>` or `--run-id <id>` (optional) | Runs the `after_teardown` list (AWS: the billed cost); fills its CSVs, draws only those fetchers' graphs (cost → the cost-by-service graph). The person decides when to run it (AWS: about a day after teardown, once Cost Explorer has the bill). Can be run again. |
  | `run [--host] [--mode] [--steps] [--build-ak-local]` | For each selected host × mode: `deploy` (with `--build-ak-local` passed on) → `step` for every configured step in the default order → `after-all-steps` (with its wait) → `plot` → `finish`. A failed step, `after-all-steps` or `plot` stops it and leaves the deployment up; the error prints the `finish` command. |

- Every command also takes the global options `--config <file>` (default: `$AK_BENCH_CONFIG_PATH_OVERRIDE`, else
  `./ak-bench.yaml`), `--results-dir <dir>` (default: `benchmark/results/`, git-ignored) and `--deploy-root <dir>` (the folder holding the
  deployment folders, default: `benchmark/app/deploy/`), given before the command name.

- **Failures never leave a deployment running unnoticed** (decided 2026-11-23, #912):
  - a failed step, `after-all-steps` or `plot` stops `run` and leaves the deployment up, so someone can look at it;
    the error prints `ak-bench finish --deployment <id>` to tear it down;
  - a failed `deploy.sh` is followed by `destroy.sh` for what it may have created, and `deploy` exits with an error;
  - every command releases the deployment lock on every exit (done, error, Ctrl-C);
  - a failed `destroy.sh` is logged in the run log and `finish` exits with an error, so the person knows resources
    may be left running;
  - **Ctrl-C ends only the current command** (decided 2026-11-26, #912): it tears nothing down (`destroy.sh` is not
    started, the teardown time stays unset), releases the deployment lock, leaves `state.json` whole, writes a run-log
    `WARNING` naming the deployment id, saying its resources may still be running and that
    `ak-bench finish --deployment <id>` tears them down (not for a deployment already torn down), and exits with 130. `run` stops at once and runs
    `finish` for no deployment. Ctrl-C during `deploy.sh` still leaves the deployment in `state.json` (id, auth secret,
    deploy inputs), so a later `finish` runs `destroy.sh` for it.

- `run`'s `--host <name>` and `--mode <name>` are each repeatable (default: the `hosts` and `modes` lists in
  `ak-bench.yaml`, else all). Covers all × all, one host, one mode on one host, one mode on all hosts. `--steps` picks a subset of the load steps in `ak-bench.yaml`;
  every value is checked before anything is deployed and a value not in that list is refused (PR #893 review). Test types from config (default both).
- `--mode` takes an AK `execution.mode` name (e.g. `--mode websocket`), the same name used in the results folders;
  any other name is refused before anything is deployed (#1081). `--test-type` takes `steady` or `burst`.
- **One command at a time per deployment** (decided 2026-11-25, #912): `deploy`, `step`, `after-all-steps`, `plot`,
  `finish` and `post-run` each hold a lock in `state.json` while they work, and another command on the same deployment is refused
  until it ends. So two loads never mix, `finish` can't tear down under a running step, and a step can't start on a
  deployment being torn down. `run` takes no lock of its own; each command it calls takes and releases it.
  - The lock records the process id and machine; a lock whose process is no longer running (a command that was
    killed) counts as stale and is taken over, with a run-log entry.
  - A lock held from another machine can't be checked, so `step --deployment <id> --force-unlock` clears it after a
    confirmation, with a run-log entry; it's documented in `--help` and the testing checklist (decided 2026-11-23,
    #912).
- **`step` rules:**
  - Refuses a step whose folder already exists, unless `--replace` is given.
  - `--step` must be one of the deployment's load steps, the list `deploy` stored in `state.json` (the list the step
    folders are padded to). Changing the load steps in `ak-bench.yaml` takes a new `deploy` (PR #893 review).
  - Order is the person's choice; the default order (steady N, then burst N, then the next N) is what `run` uses and
    what the testing checklist recommends.
  - **No warm-up step** (decided 2026-11-23): `step` has no warm-up option and `run` runs none,
    since every step starts from the minimum workers on purpose and a one-request warm-up warms only one worker.
    If a run needs one, it's added by hand to the run script.
  - Records the benchmark settings it ran with in `step-<N>/step-metadata.json`, since `ak-bench.yaml` can change
    between commands.
  - Starts from wherever the deployment is. Normally that's the minimum workers, because the previous step's
    cool-down waited for them. A step that was stopped part-way or hit the maximum cool-down leaves more workers
    behind; that shows in the next step's `before` counts (recorded, not judged).
- Each `deploy` writes to its own run folder, `results/<run-id>/`, unless given an existing run id, so runs never
  overwrite each other.

### Run flow

- For each selected host × mode: **`deploy` (+ run metadata) → `step` per step run → wait →
  `after-all-steps` → `plot` → `finish` (tear down)**; later, the optional `post-run` runs the `after_teardown` list. `plot`
  builds each step's CSVs from its folder, so there's no separate "write run-level CSVs" stage (the summary CSV, when
  it's added, is one: see [Later](#later-summary-csv-and-graphs-comparing-the-steps)).
  - **Run test types:** every step stores its own data: live tracking from the start of `before` to the end of the
    cool-down, then the data with history after the cool-down and the configured wait (see
    [Step timeline](#step-timeline)).
  - Every resource the deployment folder creates carries the tag
    `ak-bench-run-id=<run-id>-<host>-<mode>` (one value per host × mode).

**Stages, and the command that runs each** (`run` chains 0–5; every stage is also its own command):

```text
━━ ak-bench run [--host …] [--mode …] [--steps …] ━━  covers 0 → 5, for each host × mode
                                                       (6 is never part of run)

0. Pre-checks
   ▶ run: all combinations, before the first deploy
   ▶ deploy: its own combination only, at its start
   └─ every combination checked: host's fetcher lists valid, driver exists for the mode,
      fetcher names in ak-bench.yaml known, deployment folder present → a bad one stops the run before anything is deployed

1. Deploy
   ▶ ak-bench deploy --host H --mode M [--run-id R] [--build-ak-local]   → prints the deployment id
   ├─ 1.1 create state.json (run_id, deployment_id, auth secret, load_steps, host_settings, deploy_started)
   ├─ 1.2 record git state
   ├─ 1.3 deploy.sh  → endpoint saved, deploy_finished
   ├─ 1.4 write run metadata
   └─ (on failure: destroy.sh runs for what was created)

2. Steps  (in run: once per load step × test type, in test_types order: steady N, burst N, steady M, …)
   ▶ ak-bench step --deployment D --test-type steady|burst --step N [--replace]   → one step, all of 2.1–2.7
   ├─ 2.1 Connect          open N client connections
   ├─ 2.2 Before window    before_window_s (60 s), no load; during_step fetchers start polling (lambda: sqs; ecs: aws.ecs_api, sqs)
   │                       cool-down checks read their starting value at the end
   ├─ 2.3 Load             burst or steady (load_time_s 300 s); t_load_up → t_load_down
   ├─ 2.4 Cool-down        every 10 s: all requests answered, then each cooldown_checks fetcher settled
   │                       for its settle_window_s (lambda: sqs, 60 s; ecs: sqs, 60 s, then aws.ecs_api, 0 s: every tier
   │                       back at its starting task count with desired = running; each read covers the last cooldown_lookback_s, 180 s),
   │                       capped by max_cooldown_s (1800 s); then last during_step read, polling stops,
   │                       connections close → `ended`
   ├─ 2.5 After-step wait  after_step_wait_s (60 s); only when the host has after_step fetchers (lambda, ecs: none, skipped)
   ├─ 2.6 After-step fetch after_step fetchers once over [started, ended]
   │                       → resource-usage.<fetcher>.csv, scaling CSVs, stage-timestamps.<fetcher>.csv
   └─ 2.7 Write            step timestamps into state.json; client-requests.csv (one row per request, as the
                           client saw it), step-metadata.json; the step CSVs are built by plot (4.1)
   (no after_step fetchers: the next step starts right after the cool-down; before_window_s is the only gap)

3. After all steps
   ▶ ak-bench after-all-steps --deployment D      (refused after teardown; can be run again: re-reads, replaces)
   ├─ 3.1 Wait       until after_all_steps_wait_s (300 s, the least Lambda and ECS need) since the latest step's `ended` (deploy start
   │                 if no step ran), only what's left (in run: the full wait; by hand: usually none);
   │                 skipped when the host has no after_all_steps fetchers
   ├─ 3.2 Per step   only with per-step after_all_steps fetchers; for each step in state.json: each per_step = True
   │                 fetcher once over its [started, ended] → stored in its step folder (plot builds the
   │                 step CSVs from it); a step without client-requests.csv (it stopped before its files)
   │                 is skipped with a run-log line (lambda: traces, invocations, lambda_insights;
   │                 ecs: traces, ecs_container_insights)
   ├─ 3.3 Whole run  each per_step = False fetcher once over [deploy_started, now] → the deployment folder
   └─ 3.4 after_all_steps_at → state.json
   (a failing fetcher is logged and the stage carries on)

4. Plot
   ▶ ak-bench plot --deployment D | --run-id R      (can be run any time; --run-id plots every deployment in the run)
   ├─ 4.0 WARNING naming steps whose per-step after-all-steps data isn't read yet (only with per-step after_all_steps fetchers)
   ├─ 4.1 each step: per-request.csv and per-time-window.csv built from client-requests.csv, step-metadata.json
   │      and the raw fetcher files in its folder (replaced on every plot, so late data fills in), then its graphs
   │      (a step folder from before plot built them is drawn from its CSVs; one without its files is skipped)
   └─ 4.2 cost graph (only if cost.<fetcher>.csv exists); no built-in graph reads the stage 3.3 data yet

5. Finish
   ▶ ak-bench finish --deployment D
   ├─ 5.0 WARNING naming steps whose per-step after-all-steps data isn't read yet (only with per-step after_all_steps fetchers)
   ├─ 5.1 teardown: destroy.sh → teardown_at
   └─ 5.2 prints whether post-run is needed
   (reads no data, draws no graphs)

━━ end of what ak-bench run does ━━
   (a failed step, after-all-steps or plot stops run and leaves the deployment up;
    the error prints `ak-bench finish --deployment D` to delete it)

6. Post-run  (about a day after finish; refused if not torn down)
   ▶ ak-bench post-run --deployment D | --run-id R      (by hand only, never run by run)
   ├─ 6.1 after_teardown fetchers over [deploy_started, teardown_at]   (lambda, ecs: cost)
   └─ 6.2 draws only those fetchers' graphs (cost → cost-by-service); a fetcher with no graph is logged, not drawn

Extra:
   ▶ ak-bench step --deployment D --force-unlock [--yes]   clears a stuck deployment lock, runs no step

By hand, the order is: deploy → step (once per load step × test type) → after-all-steps → plot → finish
→ (a day later) post-run.
```

**The whole flow** (one host × mode):

```mermaid
flowchart TD
    subgraph RUN["ak-bench run: stages 0 → 5, for each host × mode"]
        PRE["<b>0 · Pre-checks</b> (run: every combination, before the first deploy; deploy: its own)<br/>fetcher lists, driver for the mode, fetcher names, deployment folder"]
        DEP["<b>1 · Deploy</b> · ak-bench deploy (once per host × mode)<br/>state.json, deploy.sh → the Deployment: endpoint, resources, queues, logs<br/>+ record run metadata"]

        subgraph STEP["2 · One step · ak-bench step: one test type (steady or burst) at one step number N"]
            CON["<b>2.1 · Connect</b><br/>open the N client connections"]
            B["<b>2.2 · before</b> (no load, 1 min: default, configurable)<br/>idle baseline for the graphs<br/>at its end: read the starting worker counts (fetch only)"]
            L["<b>2.3 · Send requests</b> (this run's test type only)<br/>client stores per request: id, sent, received"]
            C["<b>2.4 · Check cool-down</b>: over when, in one poll, checked in order:<br/>1. all requests settled (built in, always first)<br/>2. each cooldown_checks fetcher in order: is_settled()<br/>(ECS: queues empty, then workers back; Lambda: queues empty)<br/>(max 30 min: default, configurable)"]
            W["<b>2.5 · Wait</b> (1 min: default, configurable)<br/>logs and metrics arrive late<br/>only when the host has after_step fetchers"]
            H["<b>2.6 · Fetch and store: data with history</b><br/>after_step list · once per step<br/>fetch_and_store(step start, step end)<br/>data deleted before the end of the run<br/>(ECS and Lambda: none)"]
            WR["<b>2.7 · Write</b><br/>step times into state.json;<br/>client-requests.csv, step-metadata.json"]
            LIVE[["<b>Live fetchers, in the background</b><br/>during_step list · no history: only 'what is it now',<br/>so it has to be polled while it happens<br/>one task per fetcher, every poll_interval_s:<br/>fetch_and_store(last poll, now)<br/>ECS API worker counts,<br/>queue depth"]]

            CON --> B --> L --> C
            C -- "no: poll again in 10 s<br/>(fetch only, no store)" --> C
            C -- "yes: step ends" --> W --> H --> WR
            B -. "starts at the start of before" .-> LIVE
            C -. "stops when the cool-down ends:<br/>one last fetch_and_store, cancel after 30 s" .-> LIVE
        end

        MORE{"More step runs?"}
        WAIT["<b>3.1 · Wait</b> · until after_all_steps_wait_s (default 300) since the last step ended, only what's left<br/>skipped when the host has no after_all_steps fetchers"]
        AAS["<b>3 · After all steps</b> · ak-bench after-all-steps<br/>per step: per-step fetchers over [step start, step end], into its step folder;<br/>(Lambda: traces, approximate START / END worker count, Lambda Insights;<br/>ECS: traces, Container Insights)<br/>whole run: per_step = False fetchers over [deploy start, now] (empty on AWS)"]
        PLOT["<b>4 · Plot</b> · ak-bench plot: each step's CSVs<br/>from its raw files, then graphs (PNG)"]
        FIN["<b>5 · Finish</b> · ak-bench finish: tear down (destroy.sh)<br/>prints whether post-run is needed; reads no data, draws nothing"]
    end

    BILL["<b>6 · Post-run</b> · ak-bench post-run (by hand, never part of run)<br/>after_teardown list · AWS: billed cost, ~1 day later,<br/>writes a cost CSV per fetcher, all steps together, draws only the cost graph"]

    PRE --> DEP --> CON
    WR --> MORE
    MORE -- "yes: next step run, from the minimum workers<br/>order: 1 steady → 1 burst → 10 steady → 10 burst → …" --> CON
    MORE -- "no" --> WAIT --> AAS --> PLOT --> FIN
    FIN -. "~1 day later" .-> BILL
```

- **`during_step`:** sources with no history (ECS API counts, queue depth) only say "what it is
  now", so they're polled in the background from the start of `before`. They stop when the cool-down ends, because
  that's the step's end: the system is back where it started and the next step's samples must not mix in.
- **`after_step`:** sources with history (logs, CloudWatch metrics) can be asked later for any window, so they could
  be read once per step, after the wait for ingestion. Both hosts read them in `after_all_steps` instead (per step, at
  the end of the run; `ecs` decided 2026-12-13, #915), so their `after_step` list is empty.
- **`cooldown_checks`** calls `fetch()` only: it needs the current values to decide, and storing is the other
  lists' job.
- **Cost:** on AWS the billed cost covers all the steps together and is read about a day later (`post-run`).

- **Run metadata** (`run-metadata.json`), recorded by `deploy`. Recorded only, never compared:
  - run: run id, start time, host, platform, execution mode, region, AK version and git commit;
    the AK version is the one deployed (the app's pinned release, or ak-py's version with `--build-ak-local`);
    `ak_source` (`local` with `--build-ak-local`, else `pypi`); `git_dirty` (the working tree had uncommitted or
    untracked changes when the deploy started, so the code may differ from the commit; `null` when git can't tell);
  - per tier: worker size, min / max workers, autoscaling settings (target, cooldowns, Lambda event source
    mapping mode / max concurrency);
  - transport type and settings (batch size); session store type and capacity;
  - resource usage sources: which fetchers ran, Container Insights (standard / enhanced), Lambda Insights on / off;
  - front door (API Gateway WebSocket);
  - agent: mock or real; for the mock agent, min / max agent delay (set at deploy, see [Mock agent](#mock-agent));
  - `after_all_steps_wait_s` as configured: counted from the latest step's end, waited by `after-all-steps` (from
    `run` and by hand) when the host has `after_all_steps` fetchers; it must be at least the slowest
    `after_all_steps` fetcher's data delay;
  - the benchmark settings are recorded **per step**, in `step-<N>/step-metadata.json`, since `ak-bench.yaml` can
    change between step commands: test type and step number, min / max send interval, steady
    load time, before window, maximum cool-down, wait before the after-step fetch (0 when the host has no `after_step` fetchers), poll intervals, client timeout,
    throughput and latency window, percentile method.
  - Host-side values come from the `settings` in `deployment.json`; a value a host doesn't have stays empty.

### Load generation

- One shared, mode-independent **load generator** (Python asyncio). It:
  - starts N clients at the same moment, each with its own user identity and session, and exactly one auth token per user (one user per token, decided
    2026-11-23, #912). The token is signed: `<user>.<HMAC-SHA256 of the user with a per-deployment secret>`,
    checked by the benchmarked app's own identity provider, so one secret covers any number of users (the secret is
    kept in the cloud's secret store, see [Deployment folders](#deployment-folders)). A client is one simulated user
    with its own WebSocket connection; one load-generator process runs all N clients; each client's user id is `bench-<N>`
    (decided 2026-11-23, #912). Clients never share a user:
    AK pushes a WebSocket reply to every connection of the reply's `user_id` (`pipeline/response_handler.py:279-287`);
  - sends on a schedule (burst: once; steady: a random gap between sends) and **never waits for a response before
    sending**;
    receiving runs separately and matches responses to requests by `request_id` (a reply without one by the id in
    its text; an id-less error reply, which carries neither, by the connection's only in-flight request; with several
    in flight, as in steady steps, it can't be attributed and those requests show as `timeout`);
  - sets the `request_id` itself (the WS handler accepts a client id, `pipeline/ws/handler.py:228`; the Lambda WS
    path requires one, `deployment/aws/serverless/core/router/ws_lambda.py:386-387`);
  - records scheduled send, sent (taken just before the send, like AK's trace lines; decided 2026-11-26), first chunk
    and complete times per request from the client clock: timestamps are
    UTC wall-clock time (to line up with AK's UTC trace lines); latency and other client-side durations come from a
    monotonic clock (decided 2026-11-23, #912);
  - stops waiting for a request after the client timeout and records `status = timeout`.
- **Later** (with the summary CSV): burst steps also record the **time to answer all N** (first send → last response
  or timeout).
- The load generator's own health (CPU, event-loop lag) is not recorded (decided).

### Client drivers (pluggable execution modes)

- `ClientDriver` ABC: connect → send → receive response events → close.
- Every driver reports the same timing events (sent, first chunk, complete), so every mode has the same columns. For a
  mode with no chunks, first chunk = complete.
- WebSocket frames carry `"route": "chat"` (AK's default chat route): API Gateway selects the route by
  `$request.body.route`, and a frame without it goes to `$default`, which doesn't enqueue it. The shared WebSocket
  handler reads a missing route and `chat` the same way, so one frame works on every host (decided 2026-11-27, #914).
- Driver factory: built-in short names only, WebSocket complete in phase 1. No bring-your-own: only the AK team runs
  the benchmark, so a new driver is a new built-in (decided 2026-11-23, #912). The mode is an AK
  `execution.mode` name (`websocket` in phase 1).
- Later drivers (`websocket_streaming` with time to first chunk, `rest_polling`) are new classes plus a factory branch, with
  no harness change.

### Test types and load steps

- `burst` and `steady` both run the configured steps (1 → 10 → 100 → 1000). Which types run is config (default
  both).
- **Order (decided 2026-11-01):** step number by step number, each test type as its own step run: steady N, then
  burst N, then the next N (1 steady → 1 burst → 10 steady → 10 burst → …). This is the order `ak-bench run` uses;
  single `step` commands can run in another order, one at a time per deployment (decided 2026-11-06).
  - Never both loads in one step run: one would start on workers the other already scaled up, and the step's scaling,
    resource usage and queue depth couldn't be split between them.
  - Both test types of a step number run close together in time, and a run stopped early still has both for every
    finished step number.
- Each step run starts only after the previous one has ended and its after-step fetch is done (one step at a time
  per deployment, see [the CLI](#selecting-what-to-run-cli)), so it starts from the minimum workers.
- Steady: each gap between two sends of a client is random, uniform between a min and max send interval (defaults
  1 s and 5 s, 3 s on average). Each client draws its own gaps. The first send waits a gap too (one drawn gap
  after the load starts, not at once), so the clients don't all send together at the start (a burst). The next send is the previous **scheduled** send time
  plus the gap, so the load stays open. Min / max interval and load time (default 5 min) are config values (`steady_traffic.min_send_interval_s`,
  `max_send_interval_s`, `load_time_s`) and
  recorded with the results; min = max gives a fixed interval.

### Hosts

- A `Host` is a bundle: platform name and `fetchers` (no deployer, see [Deployment folders](#deployment-folders)): a
  `FetcherSchedule` object with five lists that say where each fetcher runs (decided 2026-11-06, replaces the `live_track` parameter, the "first scaling fetcher is the
  primary" rule and the separate billing reader):

  | List | When it runs | Time window passed to `fetch()` |
  |---|---|---|
  | `during_step` | in the background, every `poll_interval_s`, from the start of `before` to the end of the cool-down | (last poll, now) |
  | `cooldown_checks` | every cool-down poll, in list order, after the built-in "all requests settled" check; `fetch()` + `is_settled()`, nothing stored | the latest values |
  | `after_step` | once per step, after the cool-down and the wait ("Fetch & Store") | (step start, step end) |
  | `after_all_steps` | after the last step, by the `after-all-steps` command (before `plot`) | per-step fetcher: each step's (start, end), once per step; whole-run fetcher: (deploy start, now), once |
  | `after_teardown` | by the optional `post-run` command | (deploy start, teardown end) |

  - A fetcher never knows which list it's in; the list picks the time window. One fetcher object can be in
    one storing list (`during_step`, `after_step`, `after_all_steps`, `after_teardown`) plus `cooldown_checks` (e.g.
    `aws.ecs_api` in `during_step` and `cooldown_checks`; fetchers are stateless, so that's safe), never two storing
    lists: it has one CSV, so the later list's re-read would delete what the earlier one stored (decided 2026-12-07).
    The same source in two storing lists is two fetchers with different names.
  - Moving a fetcher to another part of the run is a one-line move between lists.
  - CSVs and graphs aren't in the lists: they don't read the platform, and they're the same shared code for
    every host.
  - **Start-up check** (when the host is loaded, before anything is deployed): every fetcher in `cooldown_checks` has
    `is_settled()`, a scaling fetcher there gives `running`, and no whole-run fetcher (`per_step = False`) is in
    `during_step`, `cooldown_checks` or `after_step` (they only get one step's range), and no fetcher is in two storing
    lists (`during_step`, `after_step`, `after_all_steps`, `after_teardown`; decided 2026-12-07: it has one CSV, so the
    later list's re-read would delete what the earlier one stored).
  - **`per_step`** (decided 2026-12-06): a class flag on `BaseFetcher`, `True` (its data belongs to one step) by
    default. The fetcher family sets it (`CostFetcher.per_step = False`: the bill belongs to the whole run); a single
    fetcher can change it in its subclass. `fetch()` doesn't change. The step CSVs and graphs lay out the columns of
    every per-step fetcher in the step lists and in `after_all_steps`.
  - **Which list a fetcher goes in:**

    | The data… | List |
    |-----------|------|
    | is only a current value, no history (queue depth, running count) | `during_step` (and also `cooldown_checks` if it decides when the cool-down ends) |
    | has history kept longer than the run, and arrives within minutes | `after_all_steps` (per step or whole run, set by the fetcher's `per_step` flag) |
    | arrives late and is deleted quickly (e.g. sub-minute CloudWatch metrics, kept 3 hours) | `after_step` |
    | arrives hours later (cost, billing) | `after_teardown` (`post-run`) |

  - **Steps whose per-step after-all-steps data hasn't been read:** when the host has per-step `after_all_steps`
    fetchers, `plot` and `finish` log a `WARNING` naming them, and never refuse (`finish` warns, then tears down, since
    teardown can delete what `after-all-steps` reads, e.g. log groups). A step counts when `after-all-steps` never ran
    (no `after_all_steps_at` in `state.json`, also an older `state.json` without it), or when the step ended after
    `after_all_steps_at`. `run` never warns, since it always runs `after-all-steps` first.
- A host registry maps names to bundles; a new host or platform is a registration, not a harness change.
- Fetchers are grouped in folders by the platform they call (`fetchers/aws/`, later `fetchers/gcp/`, ...), one file
  per implementation. No per-cloud "benchmarker" classes (`AWSBenchmarker`, `GCPBenchmarker`), because cloud, compute
  type and transport vary independently:
  - `lambda` and `ecs` are both AWS but read worker counts from different places; one AWS class would fill up with
    `if variant == ...` branches.
  - A later Kubernetes host on EKS would read worker counts from Kubernetes but its bill from AWS, so it would belong
    in both classes.
  - Queue depth depends on the transport (SQS today), not the cloud.
  - Example: each host picks its parts; `lambda` and `ecs` share the AWS ones (trace fetcher, SQS, Cost Explorer):

    ```python
    sqs = SqsQueueDepthFetcher(settle_window_s=60)        # chosen by transport, not cloud; shared by both hosts
    traces = CloudWatchLogsTraceFetcher()
    cost = CostExplorerCostFetcher()
    invocations = LambdaInvocationsScalingInfoFetcher()  # approximate worker counts
    ecs_api = EcsApiScalingInfoFetcher()

    HOSTS = {
        "lambda": Host(
            platform="aws",
            fetchers=FetcherSchedule(
                during_step=[sqs],
                cooldown_checks=[sqs],                         # after the built-in "all requests settled"; no worker check
                after_step=[],
                after_all_steps=[traces, invocations, LambdaInsightsResourceFetcher()],   # per step, at the end
                after_teardown=[cost],
            ),
        ),
        "ecs": Host(
            platform="aws",
            fetchers=FetcherSchedule(
                during_step=[ecs_api, sqs],
                cooldown_checks=[sqs, ecs_api],
                after_step=[],
                after_all_steps=[traces, EcsContainerInsightsResourceFetcher()],   # per step, at the end
                after_teardown=[cost],
            ),
        ),
    }
    ```

- No per-host classes either (`LambdaBenchmarker`, `EcsBenchmarker`): a host is a registry entry that picks existing
  implementations, not a class with its own code. A class per host would copy the shared parts into every host:
  - `lambda` and `ecs` would each carry their own SQS queue depth and Cost Explorer code.
  - A new host would be a new class; as a bundle it's one registry entry built from existing parts.
- The harness (load generator, timing, CSVs, plots) never calls a cloud API; it only sees the ABCs
  and their common return types.
- `Deployment`: read from the `deployment.json` that `deploy.sh` writes (filled from the Terraform outputs; Q9,
  decided 2026-11-01; read from `deployment.json` decided 2026-11-23, #912):
  - `endpoint`: the URL the load generator sends to (URL only; tokens come from the load generator, see
    [Load generation](#load-generation)).
  - `resources: {tier: resource ids}`: what each tier runs on (scaling and resource usage fetchers).
  - `queues: {"input": ids, "output": ids}`: the two pipeline queues for the `QueueDepthFetcher` (e.g. an SQS queue
    URL).
  - `logs: {component: log source}`: where each component logs, for the `TraceFetcher` and log-based fetchers. Read
    from the deployment, not built from tier names (ECS log groups come from the task definitions).
  - `settings`: the host values for `run-metadata.json`.
  - Saved in the deployment's `state.json`, so `step`, `after-all-steps`, `plot` and `post-run` rebuild it
    without deploying.
- **`BaseFetcher[T]`: one generic base for everything read from the platform.** `ScalingInfoFetcher`,
  `ResourceUsageFetcher`, `TraceFetcher`, `QueueDepthFetcher` and `CostFetcher` all extend it:
  - constructor parameters `poll_interval_s` (used in `during_step`; `fetchers.<name>.poll_interval_s` in `ak-bench.yaml`
    wins when set, then the constructor value, then `fetchers.default.poll_interval_s`) and
    `settle_window_s` (used in `cooldown_checks`; default 0);
  - `fetch(run, deployment, start, end) -> T`: abstract, the only method a platform subclass writes. `run` and
    `deployment` are parameters, not instance variables: the fetchers are created in the host registry before anything
    is deployed, one bundle serves a separate deployment per execution mode, and the later
    commands (`step`, `after-all-steps`, `post-run`) deploy nothing. So a fetcher stays stateless and works for any deployment;
  - a value the source gives per period (CloudWatch metrics, Logs Insights `bin()` rows) gets `ts` = the **end** of
    that period, set in `fetch()` (CloudWatch's 10:01 datapoint is stored as 10:02:00: it's the maximum over that
    minute, known only once the minute is over). Window fill (and the later derived times) then use `ts` as stored
    (decided 2026-11-05, PR #893 review);
  - `store(result: T, results)`: abstract, written once in each family base for its type; `results` is the step's
    folder in the step lists and for a per-step fetcher in `after_all_steps`, the host × mode folder
    for a whole-run fetcher in `after_all_steps` and in `after_teardown`;
  - `is_settled(now: T, start: T) -> bool`: written once in the family bases that can answer it (`ScalingInfoFetcher`,
    `QueueDepthFetcher`); the others don't have it, so they can't be in `cooldown_checks`;
  - **One CSV per fetcher** (decided 2026-12-07, replaces the 2026-11-03 keyed rows): each fetcher writes its own
    `<family>.<fetcher>.csv` (e.g. `resource-usage.aws.lambda_report_memory.csv`), so no two fetchers share a file.
    `store()` appends its rows without reading the file, so a poll at `poll_interval_s: 0` doesn't rewrite a growing
    file. A read that can run again over the same span (`after_step`, `after_all_steps`, `after_teardown`, e.g.
    `after-all-steps` or `post-run` run again) first deletes that fetcher's file, and only once the read succeeded: a
    re-run replaces instead of adding, a failed re-read keeps the old file. `plot` reads every fetcher's file of a
    family, plus the rows a shared `<family>.csv` from before the split holds for fetchers without a file of their own;
  - `fetch_and_store(...)`: written once in `BaseFetcher`; calls `fetch()`, then `store()`, and raises a clear error
    if `fetch()` returned another type.
  - Each family base fixes `T` (a dataclass): `ScalingInfo`, `ResourceUsage`, `TraceInfo`, `QueueInfo`, `CostInfo`.
    A type checker flags a subclass whose `fetch()` returns anything else.
  - So the runner calls them all the same way, through `fetch_and_store()` (or `fetch()` + `is_settled()` in the
    cool-down), and never reads a result type itself. Deploying isn't a fetcher's job: the deployment folders do it.
- Built-in bundles:

  | Host | `during_step` | `cooldown_checks` (after "all requests settled") | `after_step` | `after_all_steps` | `after_teardown` |
  |---|---|---|---|---|---|
  | `ecs` | `aws.ecs_api`, `sqs` | `sqs`, `aws.ecs_api` | – | trace lines, `aws.ecs_container_insights` (both per step, decided 2026-12-13, #915) | Cost Explorer |
  | `lambda` | `sqs` | `sqs` | – | trace lines, `aws.lambda_invocations` (approximate worker counts, decided 2026-12-09), `aws.lambda_insights` (all per step, decided 2026-12-06) | Cost Explorer |

- Benchmark deployment settings, applied by the deployment folders and recorded in the metadata:
  - `ecs`: `scaling_config.enabled = true`, `min_count >= 1`. Also (decided 2026-12-13, #915):
    - `scale_in_cooldown = 60` (AK's default is 120 s), so even a one-task-at-a-time scale-in fits the 30 min maximum
      cool-down;
    - the Fargate tasks carry the run tag (#916, moved there from #915): the `ak-aws/containerized` module sets
      `propagate_tags = "SERVICE"` on both ECS services (the folder uses it at once through the local module path).
      Without it the Fargate compute is missing from the billed cost;
    - resource names use the prefix `akb-` + the first 12 hex characters of the SHA-256 of the deployment id (ALB and
      target group names allow at most 32 characters). The run tag, the Terraform state
      key and `deployment.json` keep the full id;
    - ECS creates the Container Insights log group on first write (untagged, so a fixed allocation under R7);
      `destroy.sh` deletes it after `terraform destroy`, waiting first and checking again, as ECS can recreate it;
    - the folder uses the in-repo module by local path and requires `--build-ak-local`, as the Lambda folder does
      (0.10.2 refuses `TRACE`, and module 0.10.2 knows only `execution_mode = "async"`); both folders move to the next
      registry releases by hand later;
    - the person running ak-bench also needs `ecs:DescribeServices` (`deploy.sh`, and `aws.ecs_api` in `step`),
      `ecs:DescribeTaskDefinition` (`deploy.sh`), `logs:StartQuery` and `logs:GetQueryResults` (Logs Insights,
      `after-all-steps`) on both services' log groups and `/aws/ecs/containerinsights/<prefix>/performance`,
      `sqs:GetQueueAttributes` (queue depth, `step`) on the two queues, and
      `application-autoscaling:DescribeScalingActivities` only for the unbound `aws.ecs_scaling_activities`. Without
      `sqs:GetQueueAttributes` or `ecs:DescribeServices` every step runs to the maximum cool-down (both feed
      cool-down checks).
  - `lambda`: the agent runner is a container image (`package_type = "Image"`, built from the deployment folder's
    Dockerfile and pushed to ECR, with the Lambda Insights extension installed in it); the request handler,
    response handler and connection handler are zips (`LocalZip`, Lambda Insights layer) (decided 2026-11-30,
    #914), each tier's packaging recorded in the run metadata; resource names use the deployment id in lowercase
    (ECR repository names allow no capitals; the run tag keeps the id as given); agent runner timeout **60 s** (AK default 45 s, but 10 messages ×
    the 5 s max agent delay = 50 s); `batch_size × max agent delay` stays under the agent runner timeout (decided
    2026-11-04, PR #893 review). Queue settings (decided 2026-11-05, PR #893 review):
    - input queue visibility timeout **360 s** (6 × the 60 s agent runner timeout, as AWS recommends for SQS event
      sources; AK default 60 s);
    - output queue visibility timeout **300 s** (≥ 6 × the 45 s response handler timeout = 270 s, and ≥ retention; AK
      default 60 s); response handler timeout stays at AK's 45 s;
    - message retention **5 min** (300 s, AK's serverless default, set explicitly) on both queues;
    - batch size 10 and batching window 0 s on both event source mappings (AK defaults), so the 6 × rule needs no
      extra time for the window.
    - On both queues the visibility timeout is ≥ retention, so a message that was picked up and not deleted expires
      before it would become visible again. That's not an exactly-once guarantee (SQS can still deliver a message
      twice). On the input queue, a message still waiting after 5 min is dropped (the client has timed out on it by
      then); the output queue's 5 min starts when the response is sent to it.
    - The queues stay FIFO (AK's default), recorded in the run metadata (decided 2026-11-27, #914).
    - **Tiers:** `request_handler`, `runner`, `response_handler`. The WebSocket connection handler is deployed but
      **not tracked** (no worker counts, memory or cool-down check; decided 2026-11-27, #914): every client connects
      just before `before`, so with CloudWatch's delay its starting count can be that connect burst, which never
      comes back in the cool-down, and every step would run to the maximum. Connecting isn't measured in phase 1.
    - Short function names (`req`, `runner`, `resp`, `wsconn`) keep the module's IAM role names
      (`<prefix>-<function>-lambda-role`) within 64 characters for ids up to 45 characters. The endpoint is the API's
      URL plus its stage. The Lambda Insights layer comes from a region → ARN map for one pinned version; an unlisted
      region fails the deploy (decided 2026-11-27, #914). No pre-Terraform input check (decided 2026-11-29, #914): a
      longer id fails when AWS refuses the role name, other `host_settings.lambda` keys are ignored, and the
      `batch_size × max agent delay` rule is a Terraform variable validation. The person running `after-all-steps`
      needs `logs:StartQuery` and `logs:GetQueryResults` (Logs Insights) on the functions' log groups and
      `/aws/lambda-insights`, and `step` needs `sqs:GetQueueAttributes` (queue depth) on the two queues; `sqs` is a
      cool-down check, so without it every step runs to the maximum cool-down.
  - every host: queue mode, WebSocket delivery, `logging.ak.level: TRACE`, the mock agent (or the real agent when `mock_agent` isn't set), session store
    `in_memory` (`session.type`, AK's default; the Terraform `create_redis_cluster`, `create_valkey_cluster` and
    `create_dynamodb_memory_table` stay `false`, their default).

### Deployment folders

- **No deployer class** (decided 2026-11-23, #912; replaces the `Deployer` ABC and `TerraformDeployer`): each host ×
  mode has a deployment folder, `benchmark/app/deploy/<platform>/<host>/<mode>/`
  (e.g. `aws/lambda/websocket/`; decided 2026-12-01, one mode name since #1081), with its Terraform files, `deploy.sh` and `destroy.sh`.
  - `deploy` runs the folder's `deploy.sh`; `finish` runs its `destroy.sh`. A missing folder or script is refused
    before anything runs, naming the path.
- Script contract, the same for every folder:
  - inputs as environment variables of the script process: `AK_BENCH_DEPLOYMENT_ID` (the tag value
    `<run-id>-<host>-<mode>`), `AK_BENCH_AUTH_SECRET`, `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` /
    `AK_BENCH_MOCK_AGENT_MAX_DELAY_S` (mock agent only), `AK_BENCH_HOST_SETTINGS` (JSON of `host_settings.<host>`'s extra keys, without `max_cooldown_s`),
    `AK_BENCH_OUTPUT` (where `deploy.sh` writes its result), `AK_BENCH_BUILD_AK_LOCAL` (`true` / `false`, see below);
  - `deploy.sh` writes `deployment.json`: `endpoint` (URL only), `resources`, `queues`, `logs`, `settings` (the host
    values for `run-metadata.json`);
  - exit code 0 = done; anything else = failed;
  - Terraform state is kept per deployment id, so two deployments of the same folder never share state: an S3 backend
    like the examples', one state key per deployment id (decided 2026-11-27, #914).
- **Auth signing secret** (decided 2026-11-23, #912): stored in the cloud's secret store, never as an environment
  variable on the deployed components. AWS: the folder's Terraform creates an SSM Parameter Store `SecureString` and
  gives every component read access; the app reads it through AK's secret capability (`secret.provider.type:
  aws_ssm`).
  - Lambda: the module's `ssm_enabled` doesn't cover the WebSocket connection handler, which checks the token at
    `$connect`, so the folder adds its SSM read grant and `AK_SECRET__PREFIX` (decided 2026-11-27, #914).
- **Real agent's OpenAI key** (decided 2026-11-27, #914): for a real-agent run the folder's Terraform also creates
  `/ak/<prefix>/openai_api_key` (SSM `SecureString`) from `OPENAI_API_KEY` in the caller's environment. The SSM
  prefix is the module's resource prefix (the deployment id), so it can't be a fixed shared one.
- **Where agentkernel comes from** (decided 2026-12-03, after run `20261202T045707Z` deployed an older uv-cached build
  of ak-py than its recorded git commit):
  - Installed the way the repo's examples do: by default the PyPI release `benchmark/app/pyproject.toml` pins
    (`agentkernel==<version>` in `dependencies`; the app's path source for tests ignores it, decided 2026-12-03); with `--build-ak-local` on `deploy` or `run`
    (`AK_BENCH_BUILD_AK_LOCAL=true`) from the wheel in `ak-py/dist`, with the examples' `local` flags
    (`--find-links ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel`).
  - With the flag, `deploy.sh` first rebuilds `ak-py/dist` from the working tree (`rm -rf dist && uv build`, as
    `ak-py/build.sh` does), so no older wheel or cached build is used, and pins `agentkernel` to the built wheel's
    version, so a higher PyPI release can't win over it.
  - Every package is checked: `deploy.sh` fails if its `agentkernel` files differ from `ak-py/src/agentkernel`.
  - The tier's extra is exported without the app's path source for ak-py (that source is what uv served from an old
    cached build) and `agentkernel` is added by name. `deploy` saves the flag in `state.json` (`build_ak_local`,
    read with a default) so `destroy.sh` gets the same inputs.
  - Every deploy script that installs agentkernel follows these rules.
  - To benchmark the branch's code, pass `--build-ak-local` and commit first, so `git_dirty` is `false`.
- The harness imports no cloud SDK for deploying; it only runs the scripts and reads `deployment.json`.

### Mock agent

- **A mock `Runner` in the benchmarked app** (decided 2026-11-06, replaces the earlier pre-hook that replied before
  the runner): `MockRunner(Runner)` and a `MockAgent(Agent)` that uses it, registered with the runtime like any agent
  (same shape as `DummyRunner` / `DummyAgent` in `ak-py/tests/test_pipeline_request_handler.py`). No AK code change.
  - `run()` waits a random delay per request, `await asyncio.sleep(random.uniform(min_delay, max_delay))` (min / max
    are `mock_agent.min_delay` / `max_delay`, recorded; defaults 2 s and 4 s; min = max gives a fixed delay), where the LLM
    call would be.
  - **Delay set at deploy** (decided 2026-11-06): `deploy` reads min / max from `ak-bench.yaml` and passes them to
    `deploy.sh`, which sets them as environment variables (`AK_BENCH_MOCK_AGENT_MIN_DELAY_S`,
    `AK_BENCH_MOCK_AGENT_MAX_DELAY_S`) on every component (decided 2026-11-27, #914). Only the agent runner's entry
    file imports `agent`, which picks mock or real from these variables (2026-11-30: the other tiers don't need the
    agent, and leaving it out keeps the OpenAI SDK out of their packages); the others carry them unused. Only the
    agent runner waits.
    Both Terraform modules take per-component `environment_variables` (e.g. `agent_runner.environment_variables`,
    `ak-aws/serverless/variables.tf:398`, `ak-aws/containerized/variables.tf:387`). The runner reads them once when
    it's created. Fixed for the deployment: changing them takes a new `deploy`, so they're in `run-metadata.json`,
    not `step-metadata.json`.
  - **Mock or real agent** (decided 2026-11-06): `ak-bench.yaml` has a `mock_agent` block with `min_delay` and
    `max_delay` (seconds, defaults 2 and 4; changed 2026-12-11 from no defaults). Block present: the mock agent.
    Block left out: `deploy` sets no delay variables and the app runs its real agent (with its LLM call). The run
    metadata records which agent ran.
  - Returns `AgentReplyAny(content={"echo": <prompt>})`. The prompt carries the client's `request_id`.
  - Keeps no per-request state on `self`; does no timing (stage times come from the trace logs); adds nothing to the
    session (no history, no framework context).
  - `stream()` is abstract on `Runner` (`core/base.py:462`), so it's written too, though WebSocket complete doesn't
    call it: the same delay, then the echo as stream events (WebSocket delta, later).
- So `Runtime.run` runs in full: pre-hooks, `agent.runner.run()` (`core/runtime.py:418`), post-hooks, then
  `self.sessions().store(session)` (`:427`). So the `AGENT_START` → `AGENT_DONE` stage is the delay plus the hooks
  and the in-memory session save. No hooks are configured on the agent; the system hooks (guardrails, multimodal,
  sandbox, A2UI) are always in the chain (`:126,134`) but none is switched on, so each runs as its no-op version.
- **Session store: `in_memory`** (`session.type`, set in the app's config) on every host, so the session save is an in-process write, no
  session store is deployed, and none is in the latency or the bill. Each worker keeps its own sessions; the mock
  runner reads nothing from them, so a client's requests handled by different workers get the same reply. Session
  history doesn't grow during steady traffic. Recorded in the run metadata. WebSocket connections aren't affected:
  both AWS hosts keep them in API Gateway's DynamoDB table (`websocket_api.connection_table`), not the session store.
- Everything around the agent run runs as normal: request handler, queues, agent runner, ChatService, session load,
  response handler, WebSocket push.
- The same app is used on every host. A real-LLM run (no `mock_agent` block) is an optional final realism check.

### AK change: `TRACE` log level and trace points (`ak-py`)

- **A normal Python log level, no separate logger library:** `TRACE = 5` registered with `logging.addLevelName` in
  `core/logger.py`, written through AK's existing loggers.
  - `TRACE` is the lowest level, so selecting it writes **every** level: `TRACE`, `DEBUG`, `INFO`, `WARNING`,
    `ERROR` and `CRITICAL`. At `DEBUG` and above, trace lines are dropped by the level check before formatting.
  - `"TRACE"` added to the `_LogLevelConfig.level` pattern (`core/config.py:659`). `AKLogger.resolve_level` reads
    `logging.getLevelNamesMapping()` (`core/logger.py:23`), so it resolves with no other change.
  - Benchmark runs set `logging.ak.level: TRACE`. **No other new configuration.**
  - Departure noted: Python's logging HOWTO advises against custom levels in libraries; taken on purpose so the normal
    level hierarchy works.
- **`TraceStage`**, a `str` enum in `core/logger.py`: `REQUEST_HANDLER_START`, `INPUT_ENQUEUED`, `AGENT_RECEIVED`,
  `AGENT_START`, `AGENT_FIRST_CHUNK` (streaming modes only), `AGENT_DONE`, `OUTPUT_ENQUEUED`, `OUTPUT_RECEIVED`,
  `RESPONSE_DELIVERED`; `rest` only: `RESPONSE_POLL_START`, `RESPONSE_FOUND` (traced like the rest, but `rest`
  isn't benchmarked, so they get no duration column and no point in the stage graphs).
- **One call per trace point:** `log.log(TRACE, "[%s] request_id=%s", stage, request_id)`, with an optional
  quoted `message` before the id (`[%s] message="%s" request_id=%s`). The id can be client-supplied, so it is the
  last field and parses to end of line (PR #1002 review). `%`-style args so nothing is formatted when off.
- **Line format**, same on every host:
  `2026-10-21T08:15:12.345Z - ak.pipeline.agent_runner - TRACE - [AGENT_DONE] message="..." request_id=<id>`.
  - Timestamp = the log record's creation time, **UTC, millisecond precision**, ISO 8601 with `Z`.
  - Stage in square brackets first. **Only trace lines carry the stage in `[...]`.**
  - The formatter change (`core/logger.py:42`) applies to **every** AK log line, not only `TRACE`.
  - **Clocks:** a duration between two points logged on different machines (e.g. `INPUT_ENQUEUED` →
    `AGENT_RECEIVED`, client sent → `REQUEST_HANDLER_START`, and `CLIENT_RECEIVED`) includes the clock offset between
    them. It isn't corrected; the load-generator machine must have clock sync (NTP) on. Durations inside one component
    and end-to-end latency use one clock and aren't affected (PR #893 review).
- **Parser** in `core/logger.py` next to `TraceStage`, so format and parser change together. The benchmark imports it through
  `agentkernel.core` (`TraceLine`, `TraceStage`).
  - A log backend's query filters on the substring `- TRACE - [` and parses `@message` with it (any prefix the backend
    adds is ignored). On Lambda the line arrives as written in either log format: the `ak` logger doesn't propagate to
    the root logger, and Lambda wraps only root-logger records in JSON (checked 2026-11-29, #914; confirmed on the
    first Lambda run).
- **Trace points on every code path a phase-1 host runs:** shared `pipeline/` (request handler, WS handler, agent
  runner, response handler), ECS containerized handlers, and the Lambda serverless handlers.
  - Each stage is logged exactly where named (e.g. `AGENT_DONE` before the output send, `AGENT_RECEIVED` at
    dequeue).
  - **Every trace line is written before the work it names, never after:** `INPUT_ENQUEUED` / `OUTPUT_ENQUEUED` just
    before the queue send, `RESPONSE_DELIVERED` just before the push / store write / platform delivery;
    `REQUEST_HANDLER_START`, `AGENT_RECEIVED`, `OUTPUT_RECEIVED` as soon as the request id is known, before validation,
    lookups (e.g. the connection's principal) or payload logging. Stages are then written in request order across
    components; logged after the send, `INPUT_ENQUEUED` came after `AGENT_RECEIVED` on the in_memory transport.
    - Delta exception: chunks are sent while the agent runs, so `AGENT_DONE` and `OUTPUT_ENQUEUED` are written once
      the stream ends (#911 Q2).
    - A rejected request still has its `REQUEST_HANDLER_START` line, with no later stages.
    - **Auth is not traced.** `REQUEST_HANDLER_START` (renamed from `REQUEST_RECEIVED`, PR #1002 review) marks the start
      of AK's handler, not the request's arrival: the identity dependency, an API Gateway authorizer and FastAPI's body
      parsing and validation run before it and have no trace line.
    - The send call's own time is in the next stage: the input-queue send in `AGENT_RECEIVED`, the output-queue send
      in `OUTPUT_RECEIVED` (so `OUTPUT_ENQUEUED` is about 0 in complete mode). If the AWS runs show these calls matter,
      a trace point after the call is added rather than moving the existing one back.
    - The WebSocket broadcast is no exception: `RESPONSE_DELIVERED` is written before the push, so connection lookup
      and push are in `CLIENT_RECEIVED`, including a response handler's first send (about 1.6 s on the first Lambda
      run). Writing it after the push (2026-12-01 to 2026-12-14) was dropped: on a CPU-saturated ECS task the push
      returned up to 2.2 s after the client had the reply, so `CLIENT_RECEIVED` went negative.
- **Trace lines are added next to the existing stage-style INFO lines, not in place of them:**
  - The INFO lines on the request path stay at `INFO` with their text but **drop their `[...]` tag** (e.g.
    `[AGENT DONE] request_id=...` → `Agent done: request_id=...`), so normal logs still show them.
  - The trace call for the matching stage goes where the stage is (which may differ from where the INFO line sits).
  - At `TRACE` both show. No metric filters or dashboards match on the old tags; the one example README that quoted one is updated.
  - Request-path lines on paths the benchmark doesn't run (A2A/MCP protocol, AG-UI, output error/pause) and the
    per-chunk debug lines also drop their tag, with no trace line added.
  - Off-path lines without a `request_id` (Gmail polling, realtime voice call start/end) keep their tag.
- Trace lines carry no worker id. Worker counts come only from the fetchers.

### Results

- Folder layout `results/<run-id>/<platform>/<host>/<mode>/<test type>/step-<N>/`.
  - `<mode>` is the AK `execution.mode` name (e.g. `websocket`). Each reply shape has its own mode name
    (`websocket` and `websocket_streaming`), so one level is enough (#1081; it was `<mode>/<message type>/`).
  - `step-<N>` zero-padded to the digits of the largest of the deployment's load steps (stored in `state.json` at
    `deploy`), so a step's folder name stays the same for the whole deployment even if `ak-bench.yaml` changes (a
    single `step` command doesn't know which steps will follow; PR #893 review).
  - Only what ran gets a folder.
- Per run: `run.log` (incl. the missing-responses warnings and every command's progress); every command appends
  to it.
- Per host × mode: `run-metadata.json`, `state.json` (the deployment and what has run on it, read by
  the separate commands), `cost.<fetcher>.csv` (AWS: whole-run billed cost by service, written by
  `post-run`). A host whose cost fetcher is per-step (`per_step = True`, in
  `after_all_steps`) writes a `cost.<fetcher>.csv` per step instead.
- Per test type: its step folders (no `summary.csv` or `graphs/` yet: see
  [Later](#later-summary-csv-and-graphs-comparing-the-steps)).
- Per step:
  - Every source writes only its own raw file as soon as it has its data; only `plot` joins them into
    `per-request.csv` and `per-time-window.csv` (decided 2026-12-06). So it doesn't matter when a fetcher's data
    arrives (during the step, after it, or at the end of the run): `plot` uses whatever is in the step folder, and
    running it again rebuilds the two CSVs (replaced, not merged) with any newer data.
  - `client-requests.csv` (written by `step`): one row per request: request id, session id, user id, scheduled send,
    sent, first chunk, complete, latency (`complete − sent`, worked out by the step from the monotonic clock, so it
    keeps full precision), status, settled (when it ended as an error or timeout: errors and timeouts are counted by
    it), error text. Its times, and the step times in `step-metadata.json`, are saved to the microsecond (every other
    file keeps milliseconds), so `plot` puts each request in the same time window as the step's own clock would.
  - `per-request.csv` (built by `plot`): request id, session id, user id, scheduled send, sent, first chunk, complete, latency, status,
    raw stage timestamps, and one `<STAGE>_s` duration column per request-path `TraceStage` value (not the
    `rest`-only ones) plus `CLIENT_RECEIVED_s`.
  - `per-time-window.csv` (built by `plot`): one row per window start and one per reading time, keyed by `ts`
    (milliseconds): `ts`, `window_start` (window rows only), step part, Tx, Rx, errors, timeouts, latency percentiles
    (window rows only), each queue's depth, worker counts per tier × count type × fetcher (e.g.
    `runner.running.aws.ecs_api`), CPU / memory per tier × metric × stat × fetcher (each on the row of its reading's
    time; see below).
  - `resource-usage.<fetcher>.csv`: raw per-worker samples in long form (`ts, tier, worker, metric, stat, value, fetcher`).
  - Raw files the other fetcher families store into, read by the collectors (decided 2026-11-23, #912):
    `scaling-samples.<fetcher>.csv` (`ts, tier, count_type, value, fetcher`), `queue-depth.<fetcher>.csv` (`ts, queue, waiting, in_flight, fetcher`),
    `stage-timestamps.<fetcher>.csv` (`request_id, stage, ts`).
  - `step-metadata.json`: the benchmark settings this step ran with. `plot` takes the step times, `throughput_latency_window_s`
    (`time_window_s` in steps recorded before the rename) and the poll intervals from it, not from the current `ak-bench.yaml`, which can change between steps.
  - `graphs/`.
- **Values at their own time** (decided 2026-12-07, replaces the 2026-11-05 carry-forward windows): every value is
  stored and drawn at the time it describes, with the precision its source has. Never squeeze a value into wider
  time slots than its own: a sub-second reading stays sub-second, a per-minute value is drawn across its minute.
  - **Point reading** (`period_s` unset): true at one moment (SQS queue depth). Kept on the row at its exact `ts`,
    never grouped into a window.
  - **Span value** (`period_s` set): true over the period ending at its `ts` (CloudWatch `ConcurrentExecutions` per
    minute, the Lambda memory bins, the Lambda log-stream counts). On the row at its period start (`ts - period_s`),
    clipped to the step start for the period the step starts in.
  - **Held count** (a point reading with `holds_value` set): true from its `ts` until the next one (a count of open
    spans, `aws.lambda_invocations`' approximate worker count), so the graphs draw it as steps, not as a line between readings.
  - Throughput and latency (Tx/s, Rx/s, errors, timeouts, latency p0..p100) are calculated and need a span: windows of
    `throughput_latency_window_s` from the step start, on the window rows only. Nothing else uses the windows.
  - Window rows' step part: the part covering most of the window (the window of the first send is `load`); a reading
    row takes the part its `ts` falls in. A reading on a window edge shares the window's row.
  - Nothing is carried forward. A tier's workers' values are combined (p0..p100, min / avg / max) per row, so only
    values of the same moment or period. Readings outside the step (`started` to `ended`) are left out.
- How each measurement is summarized:
  - per-request times, per-worker CPU / memory: p0 / p25 / p50 / p75 / p99 / p100. No avg column.
  - ECS service metrics: min / avg / max (all AWS gives).
  - counts, times, costs: the value itself.

### Graphs (PNG)

- One step (`step-<N>/graphs/`), drawn by `plot` from the step's `per-request.csv`, `per-time-window.csv` (built
  first, from the raw files) and `step-metadata.json`:
  1. `01-stage-times.png`: one box per stage (p25-p75, line at p50, whiskers p0 / p100, marker at p99).
  2. `02-stage-breakdown.png`: stacked stage times for the fastest, average and slowest real request (completed
     requests only). The average is over the requests with every stage, so its bar adds up (per stage only when no
     request has them all; decided 2026-12-01, H6).
  3. `03-timeline.png`: before → load → cool-down on one time axis, one panel each. Steady: Tx / Rx, latency
     percentiles per window, input queue, output queue, workers per tier. Burst: responses received so far, input queue,
     output queue, workers per tier (queues added 2026-12-01, H5). The graph's note says a queue's in flight counts
     messages received and not yet deleted: Lambda deletes a batch only when all of it is done (notes, K2).
     Count, queue and Tx / Rx y-axes start at 0 (whole numbers for counts and queues) with headroom for the legend;
     the latency panel has the same headroom. Each fetcher line is drawn from the rows where it has a value, at
     their exact time (decided 2026-12-07): a point reading as dots joined by a line (a failed poll leaves no reading,
     so the line joins the readings on either side; the failure is in the run log); a span value flat from its period
     start to its period end (clipped to the step), without dots, labelled "one value per <period_s> s", with a dotted
     line at each exact period edge (2026-12-07, run 20261207T054836Z). Tx / Rx and latency are drawn from the window
     rows. Tier panels here and in `05-resource-usage.png` follow the request's path, hard-coded: rest_service (ECS;
     decided 2026-12-13, #915), request_handler, runner, response_handler, then any other tier (deployment.json lists
     them A to Z; decided 2026-12-10).
  4. `04-every-request.png` (steady only): every request's latency vs send time, per-window percentiles, timeouts on
     the timeout line.
  5. `05-resource-usage.png`: CPU % and memory percentiles of each reading (or period), one row of panels per tier (Lambda:
     memory only). Y-axes start at 0 with headroom for a one-column legend; each fetcher has its own line style, so
     two fetchers giving the same values both stay visible (2026-12-01, H8).
- Rules:
  - every aggregate of a per-request measurement shows all six percentiles; box with whiskers to p0 / p100
    (`whis=(0, 100)`) and a p99 marker on category axes, bands (p0-p100 light, p25-p75 dark), a p50 line and a dashed
    p99 line otherwise;
  - each tier, pipeline stage and queue shown separately, never summed; whole-system values (Tx, Rx, end-to-end
    latency, totals) not split;
  - separate panels, never two y-axes; no threshold or pass/fail lines;
  - billed cost per run by service, drawn when the cost is written (AWS: by `post-run`).
  - a graph's note wraps to the graph's width, never cut off.
- No cross-host or cross-mode comparison graphs.

### Later: summary CSV and graphs comparing the steps

- Not built in the first stage (decided 2026-11-25): the per-step CSVs and graphs are enough for now. May be added
  later.
- When added, the summary is made **after all the step runs** (`run`: deploy → steps → after-all-steps (with its wait) →
  plot → finish), from the step folders' CSVs once `plot` has built them, not by each `step`.
- `summary.csv` per test type, one row per step: percentiles of end-to-end latency and each stage duration (with the
  row count used), min / avg / max of per-window Tx / Rx, error and timeout counts, time to answer all N (burst),
  `cooldown_max_reached`, the derived scaling numbers (see [Scaling](#scaling)) and CPU / memory per tier per fetcher
  (fetcher named) over the step's raw samples. Derived scaling times use the raw sample times, not the windows.
- Graphs comparing the steps of one host × mode × test type (`<test type>/graphs/`):
  1. `01-latency-per-step.png`: end-to-end latency percentiles per step, timeouts counted under each step.
  2. `02-stage-times-per-step.png`: the per-step stage-times graph for every step, one panel per step, same y scale.
  3. `03-resource-usage-per-step.png`: CPU % and memory percentiles per step, one row of panels per tier
     (Lambda: memory only).

### Phase 2: SLA numbers and tuning

- Computed from the phase-1 CSVs without re-running.
- SLA thresholds chosen from phase-1 values: latency percentiles per step, minimum Tx / Rx, maximum error / timeout
  rate, maximum scale-up / scale-down time.
- After-run SLA check: compares measured values to thresholds and records pass/fail per SLA number. Nothing changes
  during a run.
- A performance test report per host. Tuning AK to meet the SLAs is tracked under #468.

## Non-goals

- Flagging (Rx below Tx, saturation), alerts, early stops, or load / deployment changes based on results.
- Preventing or working around bottlenecks outside AK's workers (load generator, API Gateway quotas, ALB).
- Recording the load generator's own health.
- Comparing hosts with each other (no cross-host graphs).
- Non-queue execution; `rest` or `rest_streaming` in any round.
- `websocket_streaming` and `rest_polling` drivers in phase 1 (designed for, added later).
- Recording WebSocket connect times and front-door scaling (later; phase 1 only opens the connections before
  `before`).
- Repeated runs with spread across runs (later).
- The summary CSV and the graphs comparing the steps in the first stage (may be added later; see
  [Later](#later-summary-csv-and-graphs-comparing-the-steps)).
- Kubernetes hosts (EKS, then bare metal) with Kafka: right after the AWS hosts; designed when they're built.
- GCP, Azure and NATS hosts (interfaces allow them; nothing built).
- Vertical scaling.
- LLM latency and token cost.
- Running the benchmark in CI.

## Open questions

Q1-Q8 were resolved on 2026-10-30 and Q9 on 2026-11-01. None are open.

- **Q9 (resolved).** Where the `QueueDepthFetcher` finds the queue ids and the `TraceFetcher` the log sources:
  two more `Deployment` fields, `queues` and `logs`, filled by the deployer (see [Hosts](#hosts)). (2026-11-23,
  #912: now written by the deployment folder's `deploy.sh` into `deployment.json`; there is no deployer class.)

## Decided later

Parked on purpose; decided when that part is built.

- **L2 (decided 2026-11-26, PR #1002 review).** WebSocket delta: no per-chunk trace lines. The agent runner traces the
  first chunk (`AGENT_FIRST_CHUNK`) and the stream end (`AGENT_DONE`); the Response Handler writes `OUTPUT_RECEIVED`
  and `RESPONSE_DELIVERED` for the last chunk only (`done: true`), so a request has one line per stage. Per-chunk
  timing comes from the client.
- **L3.** Config vs CLI: `hosts`, `modes`, `test_types` and `load_steps` are in `ak-bench.yaml` and
  also come in through the commands (`--host`, `--mode`, `--test-type`, `--steps` / `--step`). The
  design keeps them in the config; during implementation, if one of them can be dropped from the config or from the
  commands, decide then and do it (2026-11-06).

## Check on the first runs

Answered by looking at real data, not by a decision. Each has a fallback already in the design.

- **R1.** Scaling fetchers: ECS keeps `aws.ecs_api` alone (decided 2026-12-13, #915). Still to check: call
  `aws.ecs_scaling_activities`' `fetch()` once by hand on the first run's deployment and check that its "Setting
  desired count to N" wording parses on every activity; also read each activity's `StatusCode` and `StatusMessage`, to confirm that a `Successful` or
  `Unfulfilled` activity's N is a desired count that was set and a `Failed` one's was not
  (AWS documents neither). Lambda: decided 2026-12-09, `aws.lambda_invocations`
  (approximate worker counts from the START / END lines) is bound; the first runs compare its per-minute maximum with `ConcurrentExecutions` (Maximum).
- **R2.** Lambda delay: the delay the after-all-steps read allows for. `aws.lambda_invocations` and the trace lines
  need the Logs Insights ingestion lag covered (300 s); `ConcurrentExecutions`' `metric_delay_s` and
  `aws.lambda_log_streams`' `log_delay_s` only if one of them gets bound.
- **R3.** Whether the 1-min default wait before the after-step fetch is enough for each log backend (ingestion delay).
  CloudWatch: no (2026-12-01 run, 60 s lost two trace lines that were ingested 2 min before the query); Lambda and
  ECS runs use 300 s (`after_all_steps_wait_s`).
- **R4.** Lambda Insights: whether its events carry `function_name`, and whether its log stream is one per execution
  environment (fallback: per-tier values). Answered 2026-12-12 (run `20261212T074712Z`): both yes, every row maps to
  its tier through `function_name` and the log stream is one per execution environment (`<function>/<id>`), so
  `per_log_stream` stays `true`.
- **R5.** ECS: Container Insights `Type = "Task"` events exist for Fargate tasks (only non-AWS examples so far). If
  not, `aws.ecs_service_metrics` replaces `aws.ecs_container_insights` (decided 2026-12-13, #915).
- **R6.** ECS: whether target tracking on a custom metric still uses the 3 / 15 one-minute datapoint rule after AWS's
  June 2026 faster-scaling change (check the CloudWatch alarms the policy creates). The same for the rest service's
  CPU / memory policies (added 2026-12-13, #915): whether a step scales it out, and whether its scale-in (300 s
  cooldown) ends within `max_cooldown_s`; if not, `host_settings.ecs.max_cooldown_s` is raised.
- **R7.** Cost: the run tag reaches every billed resource (ECS: the Fargate tasks through `propagate_tags`, NLB /
  ALB, VPC Link, the backlog Lambda; the Container Insights log group is untagged); anything untagged or shared is listed as a
  fixed allocation. Also confirm that Cost Explorer returns the tagged cost of torn-down resources (`post-run` reads it
  after teardown).
- **R10** (added 2026-11-27, #914). Lambda deployment: the zip stays under Lambda's size limits with the real agent's
  dependencies and the Lambda Insights layer; the Logs Insights `@timestamp` millisecond filter works; the 128 MB
  request handler's cold start; how many queries a steady 1000 step's trace read takes; nothing tagged with the
  deployment id is left after `finish`. Size answered before the first run (local builds): with one dependency set
  for every function (`agentkernel[api,openai]`; the `openai` extra pulls `openai-guardrails` and spaCy) each zip was
  116 MB zipped / 366 MB unzipped, over Lambda's 250 MB unzipped limit (2026-11-29). Since 2026-11-30 the app has one
  pyproject extra per tier, like the examples: only the agent runner (an image, 10 GB limit) gets `openai`, only the
  request handler gets `api`, and only the runner imports `agent.py`, so each zip is about 25 MB zipped / 50–55 MB
  unzipped. The image build needs a Docker daemon at deploy and destroy.
- **R8.** ~~Sessions: concurrent work on one session across workers.~~ Dropped 2026-11-06: sessions are `in_memory`,
  so each worker has its own copy and no shared store can be overwritten.
- **R9.** ECS API calls during the cool-down: `aws.ecs_api` is in the `ecs` host's `cooldown_checks` list, so every
  cool-down poll (every 10 s) calls `DescribeServices` (no `DescribeTasks` since worker spans were dropped,
  2026-12-07). Check the run log for ECS API throttling errors on the first ECS runs.
