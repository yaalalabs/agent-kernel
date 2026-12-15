# ak-bench

Benchmark harness for Agent Kernel (`ak-bench`). It deploys the benchmarked app, sends load to it in steps, records
throughput, latency, scaling, resource usage and cost, and draws graphs. See
[docs/specs/786-benchmark-system/design.md](../docs/specs/786-benchmark-system/design.md) for the system design.

> Status: two built-in hosts, `lambda` (AWS Lambda + SQS, [deployment folder](app/deploy/aws/lambda/websocket/README.md))
> and `ecs` (AWS ECS Fargate + SQS, [deployment folder](app/deploy/aws/ecs/websocket/README.md)).

## Install

```bash
cd benchmark
uv sync
uv run ak-bench --help
```

Copy [ak-bench.example.yaml](ak-bench.example.yaml) to `ak-bench.yaml` and edit it.

Billed cost on AWS (`post-run`): the caller needs `ce:GetCostAndUsage`, and `ak-bench-run-id` must be activated once as
a cost allocation tag in the billing / management account (Billing console → Cost allocation tags); without it Cost
Explorer returns no cost and `post-run` writes no `cost.aws.cost_explorer.csv`.

Cloud data on AWS (`after-all-steps`): the trace lines and CPU / memory (and on `lambda` the approximate worker counts) are read
with CloudWatch Logs Insights, so the caller needs `logs:StartQuery` and `logs:GetQueryResults` on the deployment's log
groups (`logs` in its `deployment.json`), plus `/aws/lambda-insights` (`lambda`) or
`/aws/ecs/containerinsights/<prefix>/performance` (`ecs`, `<prefix>` being its cluster name). A missing permission
fails only that fetcher: its columns stay empty and the run log has the error. The queue depth (`sqs`, polled during
each step and its cool-down, on both hosts) needs `sqs:GetQueueAttributes` on the deployment's two queues (`queues`
in its `deployment.json`). `sqs` is also a cool-down check, and a failed cool-down read counts as not settled, so
without this permission every step runs to `max_cooldown_s`.

ECS (`ecs` host): besides what its [deployment folder](app/deploy/aws/ecs/websocket/README.md) needs to deploy, the
caller needs `ecs:DescribeServices` (`deploy.sh`, and `aws.ecs_api` during each step) and `ecs:DescribeTaskDefinition`
(`deploy.sh`); `application-autoscaling:DescribeScalingActivities` only to call the `aws.ecs_scaling_activities`
fetcher (written, not bound to the host). `aws.ecs_api` is a cool-down check too, so without `ecs:DescribeServices`
every step runs to `max_cooldown_s`.

## Commands

A benchmark run is split into commands you can run one at a time (deploy once, run single steps when you choose,
plot, tear down), or all at once with `run`.

### Stages and commands

The stages of a benchmark run, and the command that runs each (`run` chains 0–5):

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
   ├─ 2.5 After-step wait  after_step_wait_s (60 s), only when the host has after_step fetchers (lambda, ecs: none, skipped)
   ├─ 2.6 After-step fetch after_step fetchers once over [started, ended] (data deleted too soon to wait
   │                       for the end of the run) → their raw files in the step folder
   └─ 2.7 Write            step timestamps into state.json; client-requests.csv (one row per request, as the
                           client saw it), step-metadata.json; the step CSVs are built by plot (4.1)

3. After all steps
   ▶ ak-bench after-all-steps --deployment D      (refused after teardown; can be run again: re-reads, replaces)
   ├─ 3.1 Wait       what is left of after_all_steps_wait_s (300 s default, the least Lambda and ECS need) since the last step ended
   │                 (since deploy_started if no step ran); in run and by hand; skipped without after_all_steps fetchers
   ├─ 3.2 Per step   each per-step fetcher over each step's [started, ended] → raw files in that step folder
   │                 (every fetcher writes its own <family>.<fetcher>.csv, e.g. resource-usage.aws.lambda_insights.csv; a re-run
   │                 replaces that fetcher's file once the new read succeeded)
   │                 (traces, scaling, resources: plot fills the step CSVs from them; a step folder without
   │                 client-requests.csv is skipped; lambda: traces, invocations, lambda_insights;
   │                 ecs: traces, ecs_container_insights)
   ├─ 3.3 Whole run  each whole-run fetcher (per_step = False, e.g. cost) once over [deploy_started, now]
   │                 → stored for the deployment
   └─ 3.4 after_all_steps_at saved in state.json

4. Plot
   ▶ ak-bench plot --deployment D | --run-id R      (can be run any time; --run-id plots every deployment in the run;
                                                     warns about steps after-all-steps hasn't read yet)
   ├─ 4.1 each step: per-request.csv and per-time-window.csv built from client-requests.csv, step-metadata.json
   │      and the raw fetcher files in its folder (replaced on every plot, so late data fills in), then its graphs
   │      (a step folder from before plot built them is drawn from its CSVs; one without its files is skipped)
   └─ 4.2 cost graph (only if a cost.<fetcher>.csv exists, e.g. cost.aws.cost_explorer.csv); no built-in graph reads the stage 3.3 data yet

5. Finish
   ▶ ak-bench finish --deployment D      (warns about steps after-all-steps hasn't read yet, then tears down anyway)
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

### Command reference

| Command | What it does |
|---|---|
| `deploy --host <h> --mode <m> [--run-id <id>] [--build-ak-local]` | Deploys one host × mode by running its deployment folder's `deploy.sh`. Writes `run-metadata.json` and `state.json`, and prints the **deployment id** `<run-id>-<host>-<mode>`. `--mode` is an Agent Kernel `execution.mode` name (`websocket`); a name Agent Kernel doesn't have is refused. Starts a new run id unless `--run-id` is given; refuses a host × mode that already has a deployment in that run. If `deploy.sh` fails, runs `destroy.sh` and exits with an error. agentkernel is the PyPI release pinned in `app/pyproject.toml`; `--build-ak-local` builds it from the `ak-py` working tree instead (a fresh `ak-py/dist` wheel); both built-in hosts (`lambda`, `ecs`) require `--build-ak-local` for now, and their `deploy.sh` stops without it. `run-metadata.json` records which (`ak_source`) and whether the git tree had uncommitted changes (`git_dirty`). |
| `step --deployment <id> --test-type steady\|burst --step <N> [--replace]` | Runs one step: before window → load → cool-down → wait and fetch. `--step` must be one of the load steps saved at deploy. Writes `step-<N>/`: the fetchers' raw files, `client-requests.csv` (what the client saw of each request) and `step-metadata.json`; `plot` builds the step CSVs from them. Refuses an existing step folder unless `--replace` is given. |
| `step --deployment <id> --force-unlock [--yes]` | Clears a deployment lock held from **another machine** and runs no step. Use it only once the command on that machine is known to be dead. Prints who held the lock and since when, and asks for confirmation (`--yes` skips the prompt). |
| `after-all-steps --deployment <id>` | Waits what is left of `step_run.after_all_steps_wait_s` since the last step ended, then runs the host's after-all-steps fetchers: a per-step fetcher over each step's own time range into that step's folder (so the next `plot` fills its cloud columns), a whole-run fetcher (cost) once over the time from the deploy until now. Records `after_all_steps_at` in `state.json`. A deployment already torn down is refused. Safe to run again (after `step --replace`, for example): it re-reads every step and replaces what it stored. |
| `plot --deployment <id>` or `--run-id <id>` | For each step run so far, builds `per-request.csv` and `per-time-window.csv` from the files in its folder (using the settings in its `step-metadata.json`, not the current `ak-bench.yaml`), then draws its graphs. Run it any time, as often as you like: each run rebuilds the CSVs with whatever data is in by then. A step whose CSVs fail to build is logged and the others go on. Warns, naming them, about steps `after-all-steps` hasn't read yet (their cloud columns are empty) when the host has per-step after-all-steps fetchers. |
| `finish --deployment <id>` | Warns about steps `after-all-steps` hasn't read yet (teardown can delete what it reads, e.g. log groups), then tears down (`destroy.sh`), records the teardown time and says whether `post-run` is needed. If `destroy.sh` fails, exits with an error: resources may be left running, and `finish` can be run again. A deployment already torn down is refused. |
| `post-run --deployment <id>` or `--run-id <id>` | Runs the after-teardown fetchers (on AWS: the billed cost, about a day after teardown) and draws only those fetchers' graphs (cost → cost-by-service). Safe to run again. |
| `run [--host <h>]... [--mode <m>]... [--steps <N>]... [--build-ak-local]` | For each selected host × mode: `deploy` → every step (steady N, then burst N, then the next N) → `after-all-steps` (with its wait) → `plot` → `finish`. Each flag can be repeated; leaving one out means the config's list, else all built-ins. Every `--steps` value must be in `load_steps`. `--build-ak-local` is passed to every `deploy`. If a step, `after-all-steps` or `plot` fails, the run stops and leaves the deployment up; the error prints the `ak-bench finish --deployment <id>` command to delete it. Ctrl-C stops the run at once without `finish` (see below). |

Global options (before the command):

| Option | Default | Meaning |
|---|---|---|
| `--config` | `$AK_BENCH_CONFIG_PATH_OVERRIDE`, else `./ak-bench.yaml` | Benchmark config file |
| `--results-dir` | `benchmark/results/` | Where results go: `results/<run-id>/...`, plus `run.log` per run (every command's progress, also printed to the console). Ignored by git; `state.json` holds the auth secret until `finish` |
| `--deploy-root` | `benchmark/app/deploy/` | Folder holding the deployment folders (`<platform>/<host>/<mode>/`) |

One command at a time per deployment: `deploy`, `step`, `after-all-steps`, `plot`, `finish` and `post-run` each
hold the deployment's lock in `state.json` while they work, and another command on the same deployment is refused
until it ends. A lock left by a killed command on the same machine is taken over by the next command; one left on
another machine needs `step --force-unlock`.

Exit codes: `0` done, `1` refused or failed (the message says why; nothing is deployed when a check fails), `130`
interrupted with Ctrl-C.

Ctrl-C ends only the current command and tears nothing down: `destroy.sh` is not run, the deployment lock is
released, and the run log gets a `WARNING` naming the deployment id (unless it is already torn down). Its resources
may still be running (and billing); `ak-bench finish --deployment <id>` tears them down, also after an interrupted
`deploy`.

Example, one deployment by hand:

```bash
uv run ak-bench deploy --host lambda --mode websocket --build-ak-local  # agentkernel from ak-py's working tree
uv run ak-bench step --deployment <id> --test-type steady --step 1
uv run ak-bench step --deployment <id> --test-type burst --step 1
uv run ak-bench after-all-steps --deployment <id>
uv run ak-bench plot --deployment <id>
uv run ak-bench finish --deployment <id>
uv run ak-bench post-run --deployment <id>    # later, once the bill is in
```

## Configuration (`ak-bench.yaml`)

[ak-bench.example.yaml](ak-bench.example.yaml) lists every key, with its default unless its comment gives the default. Unknown keys are refused, naming the
key. Any key can also be set by an `AK_BENCH_`-prefixed environment variable, nested keys joined with `__`
(`AK_BENCH_STEP_RUN__THROUGHPUT_LATENCY_WINDOW_S=5`); it wins over the file.

| Key | Default | Meaning |
|---|---|---|
| `hosts`, `modes` | all built-ins | What `run` selects when the CLI doesn't narrow it |
| `test_types` | `[steady, burst]` | Test types `run` runs per step |
| `load_steps` | `[1, 10, 100, 1000]` | Client counts; saved by `deploy`, so changing them needs a new deploy |
| `step_run.before_window_s` | `60` | Recording time before load starts |
| `step_run.max_cooldown_s` | `1800` | Longest cool-down before the step ends anyway |
| `step_run.after_step_wait_s` | `60` | Wait before the after-step fetch; only when the host has after-step fetchers |
| `step_run.after_all_steps_wait_s` | `300` | How long `after-all-steps` waits after the last step ended (it waits only what is left), in `run` and by hand; skipped when the host has no after-all-steps fetchers. Set it to at least the slowest fetcher's data delay |
| `step_run.client_timeout_s` | `300` | A request with no reply by then is a timeout |
| `step_run.throughput_latency_window_s` | **required** | Span of the throughput and latency columns in `per-time-window.csv` (Tx/s, Rx/s, errors, timeouts, latency percentiles); must be > 0. Fetcher readings don't use it. Renamed from `time_window_s`, which is now refused |
| `step_run.cooldown_poll_interval_s` | `10` | Time between two cool-down polls |
| `step_run.cooldown_lookback_s` | `180` | How far back each cool-down check reads |
| `steady_traffic.min_send_interval_s` / `max_send_interval_s` | `1` / `5` | Random gap before each of a client's requests, its first included (steady) |
| `steady_traffic.load_time_s` | `300` | How long steady load is sent |
| `fetchers.default.poll_interval_s` | **required** | Poll interval of a during-step fetcher not listed by name; `0` = read again as soon as the last read returns |
| `fetchers.<name>.poll_interval_s` | | Poll interval for the fetcher `<name>`; wins over the interval the host gives the fetcher; `0` allowed, as above. A name no host has is refused before deploy |
| `host_settings.<host>.max_cooldown_s` | | Overrides `step_run.max_cooldown_s` for that host; other keys go to `deploy.sh` as `AK_BENCH_HOST_SETTINGS`. Don't leave `AK_BENCH_HOST_SETTINGS` exported in your shell: ak-bench reads it as `host_settings` |
| `mock_agent.min_delay` / `max_delay` | `2` / `4` | Block present: mock agent sleeping a random delay in [min, max]. Block left out: real agent. A negative value or min > max: `deploy` refuses |

### `per-time-window.csv`

Every value is stored and drawn at the time it describes, with the precision its source has. Never squeeze a value
into wider time slots than its own: a sub-second reading stays sub-second, a per-minute value is drawn across its
minute.

One row per window start (every `throughput_latency_window_s` from the step start) plus one per reading time, sorted
by `ts` (milliseconds). A reading that lands on a window edge shares the window's row. Nothing is carried forward: a
cell is filled only on the row of its own reading.

| Column | On which rows |
|---|---|
| `ts` | every row |
| `window_start` | window rows only (the same time as `ts`) |
| `step_part` | every row: a window row takes the part covering most of it (the window of the first send is `load`); a reading row the part its `ts` falls in |
| `tx_per_s`, `rx_per_s`, `errors`, `timeouts`, `latency_p0` .. `latency_p100` | window rows only |
| `<queue>.waiting.<fetcher>`, `<queue>.in_flight.<fetcher>` | the row at the reading's `ts` |
| `<tier>.<count_type>.<fetcher>` | a point reading: the row at its `ts`; a span value (`period_s` set): the row at its period start, clipped to the step start |
| `<tier>.<metric>.<stat>.<fetcher>` | as worker counts; the workers' values of that one moment or period combined (p0..p100, min / avg / max) |

The graphs draw a point reading at its exact time (dots joined by a line; a failed poll leaves no reading, so the line joins the readings on either side of it; the failure is an `ERROR` line in the run log) and a span value
flat across its period.

### Per-minute, late data (CloudWatch): `period_s` and `metric_delay_s`

Two settings of a fetcher that reads CloudWatch. They are **not** in `ak-bench.yaml`: each fetcher has its own, with a
default, set where the host creates the fetcher ([ak_bench/hosts/aws.py](ak_bench/hosts/aws.py)).

| Setting | Default | Meaning |
|---|---|---|
| `period_s` | `60` | **How long one number covers.** CloudWatch gives one number per minute, e.g. "11:01 to 11:02: 5 workers", saved with the minute's end time (11:02). The graphs draw it across 11:01 to 11:02. A fetcher that reads a value at one moment (SQS) leaves it unset. The Lambda memory fetchers call it `bin_s`. |
| `metric_delay_s` | `120` | **How late CloudWatch publishes a minute.** The 11:01-11:02 number can be read from about 11:04. The fetcher never reads the newest 2 minutes, so it never gets a half-finished minute. Only on the CloudWatch metric fetcher (the Lambda log-stream counter has the same thing as `log_delay_s`). |

Example, one step whose load ends at 11:31:20:

- 11:31 to 11:32: 5 workers busy. CloudWatch stores it as one number, saved as 11:32:00 (`period_s = 60`).
- About 11:34: that number can be read (`metric_delay_s = 120`). Before that, the newest number readable is from before
  the load.
- So a cool-down check on such a fetcher waits until it reads a minute from after the load ended
  (`has_data_after()`), or it would compare two "before the load" numbers and end the step early. The Lambda host
  has no such check: its cool-down ends on the requests and the SQS queues alone (an invocation fed by SQS holds its
  message in flight until it returns, so empty queues mean nothing is running).
- On Lambda, `step_run.after_all_steps_wait_s` must cover the Logs Insights ingestion lag of the lines the trace,
  `aws.lambda_invocations` (approximate worker counts) and `aws.lambda_insights` fetchers read (the host binds no CloudWatch metric fetcher), or
  the last minutes of the last step are not in the logs yet when `after-all-steps` reads them, and they are blank in
  the graphs (earlier steps are read long after they ended). Use at least 300 s: Logs Insights can miss log lines
  ingested a couple of minutes before the query.
- On ECS, the cool-down check `aws.ecs_api` reads the ECS API, so it has no CloudWatch delay. The per-task CPU and
  memory (`aws.ecs_container_insights`, from the Container Insights performance log events) and the trace lines are
  read from CloudWatch Logs by `after-all-steps`, so `step_run.after_all_steps_wait_s` must be at least 300 s there
  too. Keep `step_run.max_cooldown_s` at 1800 s: the runner's scale-in is expected to take about 15–25 min (target
  tracking's scale-in alarm is taken to need 15 one-minute datapoints below target, which AWS doesn't document, then
  the 60 s scale-in cooldown between scale-ins). The rest service scales in with a 300 s cooldown, so a step that
  scales it out can take longer. A step that hits the maximum has `cooldown_max_reached: true` under its entry in
  the deployment's `state.json`; raise `host_settings.ecs.max_cooldown_s` then.

## Extending

Adding a fetcher, a host (with its deployment folders) or an execution mode has a step-by-step dev skill each; start
with the map in [ak-dev-bench-architecture](../.agents/skills/ak-dev-bench-architecture/SKILL.md):

- [ak-dev-bench-new-fetcher](../.agents/skills/ak-dev-bench-new-fetcher/SKILL.md): a new way to read scaling, CPU /
  memory, queue depth, trace lines or cost from a platform.
- [ak-dev-bench-new-host](../.agents/skills/ak-dev-bench-new-host/SKILL.md): a new host bundle and its deployment
  folders.
- [ak-dev-bench-new-client-driver](../.agents/skills/ak-dev-bench-new-client-driver/SKILL.md): a new execution mode.
- [ak-dev-bench-change-harness](../.agents/skills/ak-dev-bench-change-harness/SKILL.md): any other feature in the
  shared code (a new kind of data, CSV column, graph, config key, command, app change).

## Tests

```bash
(cd benchmark && uv run pytest -q)
(cd benchmark/app && uv run pytest -q)
make lint-benchmark-check   # ruff check + ruff format --check; `make lint-benchmark` fixes
```
