---
name: ak-dev-bench-architecture
description: >
  Map of the ak-bench benchmark harness (benchmark/): how a run flows (deploy, step, after-all-steps, plot, finish, post-run),
  where each piece of code lives (fetchers/, hosts/, load/, run/, results/, app/deploy/), the extension seams
  (fetchers, hosts, deployment folders, client drivers) and the rules every change to the harness follows
  (record and report only, the harness never calls a cloud API, built-ins only, stateless fetchers). Use this
  skill before changing or extending ak-bench: it holds the end-to-end workflow (baseline, research, implement,
  verify, docs, report) every ak-bench change follows, and picks the step-by-step skill: ak-dev-bench-new-fetcher,
  ak-dev-bench-new-host, ak-dev-bench-new-client-driver or ak-dev-bench-change-harness.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# ak-bench Harness Architecture

`benchmark/` is the AK team's benchmark harness (`ak-bench` CLI) and the app it deploys (`benchmark/app/`). It is
its own uv project, not part of the `agentkernel` package, and imports only AK's public API (`agentkernel.core`,
`agentkernel.identity`, `agentkernel.secret`, `agentkernel.<framework>`), never AK internals.

Design sources (read the section you touch before changing it):

- `docs/specs/786-benchmark-system/design.md`: the system design (what is measured, the run flow, hosts, client
  drivers, deployment folders, results, graphs). Its `research/` folder has the per-platform research.
- `docs/specs/912-ak-benchmark-harness/`: `design.md`, `spec.md`, `plan.md` for the harness core as built.
- `benchmark/README.md`: commands and every `ak-bench.yaml` key.
- `benchmark/app/deploy/README.md`: the deployment-folder script contract.

## Which skill for which change

| You want to add | Skill | What changes |
|---|---|---|
| A new way to read scaling, CPU / memory, queue depth, trace lines or cost from a platform | `ak-dev-bench-new-fetcher` | One file under `fetchers/<platform>/<family>/`, plus a line in a host |
| A new place AK runs (EKS, Cloud Run, Azure Container Apps, ...) | `ak-dev-bench-new-host` | Entries in `hosts/<platform>.py`, one deployment folder per mode |
| A new Agent Kernel execution mode (`websocket_streaming`, `rest`, `rest_polling`, ...) | `ak-dev-bench-new-client-driver` | One driver file in `load/driver/`, a factory branch, a deployment folder per host |
| Any other feature: a new kind of data, CSV column, graph, config key, command, step-flow change, app change | `ak-dev-bench-change-harness` | Shared code in `fetchers/core/`, `results/`, `run/`, `load/`, `config.py`, `cli.py` or `app/` |

Most new hosts need new fetchers first, and every new host or driver needs deployment folders; the host skill covers
the folders.

A new platform (GCP, Azure, Kubernetes) is the fetcher skill for each source it needs, then the host skill. A new
transport (Pub/Sub, Kafka) is a `QueueDepthFetcher` subclass plus the deployment folders that use it.

Anything that isn't one of these plug-ins changes code every host shares: use `ak-dev-bench-change-harness`.
Anything that judges results (thresholds, alerts, auto-tuning) is out of scope: see the rules below.

## How to do an ak-bench change end to end

The person asking may only say "add the GKE host" or "add per-request CPU". The agent does the whole change, and
it must be correct and must not break what exists. Every `ak-dev-bench-*` skill follows these stages:

1. **Understand and scope.** Restate what will be measured or changed and which skill(s) apply. Read the #786
   design sections the change touches and the code you will change (and its callers and tests).
2. **Baseline.** Before editing, run `(cd benchmark && uv run pytest -q)` and `(cd benchmark/app && uv run pytest -q)` from the repo root
   and note any failure that already exists, so you neither hide nor get blamed for it.
3. **Research** (each skill lists what to find out for its kind of change). Rules:
   - Verify every external fact (API names and fields, metric names, resolutions, publish delays, quotas, limits,
     defaults, pricing and billing rules, required permissions) in the **official** docs (AWS, Google Cloud,
     Microsoft Learn, kubernetes.io, the library's own docs), and check it is current. Never write these from
     memory; earlier drafts of this design had several wrong cloud facts written that way.
   - Facts about this repo (AK frame shapes, TRACE points, Terraform defaults, Helm values) come from the code:
     read it and cite `file:line`.
   - Compare the options, don't stop at the first one that works: for each, what it gives, what it costs, its
     limits, and what it needs set up. Pick the one that best serves what the #786 design measures and say why the
     others lost.
   - Record the findings with their source links in `docs/specs/786-benchmark-system/research/` (the file for that
     topic, or a new one listed in its README). Write "not verified" against anything you couldn't confirm, and add
     values that can only be measured on a real run to the #786 "Check on the first runs" section.
4. **Decide, or ask.** Make the ordinary choices yourself, following the design. Ask the person only when the
   choice is really theirs: two options are equally good but measure different things, the change alters what the
   benchmark measures or reports, or it costs money (a real cloud deploy, a paid feature such as Container
   Insights). Never run `deploy` / `run` against a real cloud account without the person's go-ahead.
5. **Implement** the smallest complete change with the step-by-step skill. Reuse what exists; touch shared code only
   when the skill says it's needed.
6. **Verify.**
   - Both test suites green (and no new failure compared to the baseline), new tests for the new code, ruff check and
     format clean on the files you changed (format only your own files).
   - Search for every consumer of anything you changed (`grep` the name across `benchmark/`) and confirm each still
     works.
   - Go through the skill's checklist item by item.
   - Cloud code you couldn't run: say so plainly. The by-hand cloud run is the person's step unless they ask you to
     run it.
7. **Docs.** The #786 design (and its research notes), `benchmark/README.md`, `ak-bench.example.yaml`,
   `benchmark/app/deploy/README.md` as the change needs, and this skill set if a rule changed. If a local
   `Scratches/25.Benchmarking-Design/` folder exists (not in git), it is the main design folder: read its
   `AGENT-INSTRUCTIONS.md` and update it together with #786.
8. **Report.** What changed (files), what the research found and the sources, what was decided and why, what was
   not verified, and what the person must do (cloud prerequisites, the first real run).

**Never break existing results or configs.** People keep `results/` folders and re-plot them later, and the graphs
and analysis read the files by name:

- Don't rename or remove a CSV file, a CSV column, a `state.json` / `deployment.json` / metadata key, a fetcher
  name (it keys CSV columns and `fetchers.<name>`), a host name, a mode, or a CLI flag. Add new ones
  next to them.
- Read new `state.json` keys with `.get()` and a default, so a deployment created before the change still works
  with `step`, `after-all-steps`, `plot`, `finish` and `post-run`.
- A new `ak-bench.yaml` key gets a default unless the design says it's required.

## Run flow

```
deploy   -> FetcherSchedule.validate checks the host's fetcher lists (also before each step; never on teardown), DriverFactory checks the mode,
            fetchers.<name> keys are checked, the deployment folder must exist  (all before any script runs)
         -> app/deploy/<platform>/<host>/<mode>/deploy.sh writes deployment.json -> Deployment, saved in state.json
step     -> StepRunner: every client's ClientDriver connects -> before window (during_step fetchers start polling)
            -> cooldown_checks read their starting values -> LoadGenerator sends load through the drivers
            -> cool-down: every request settled, then each cooldown_checks fetcher settled for its settle_window_s
            -> only with after_step fetchers: wait after_step_wait_s -> after_step fetchers once
            -> client-requests.csv (what the client saw), step-metadata.json
after-all-steps -> wait what is left of after_all_steps_wait_s since the last step ended (skipped without after_all_steps fetchers)
            -> per_step fetchers over each step's [started, ended] into its folder (a step without client-requests.csv is skipped)
            -> whole-run fetchers (per_step = False) once over [deploy_started, now] -> after_all_steps_at in state.json
plot     -> per step: per-request.csv + per-time-window.csv built from client-requests.csv, step-metadata.json and the
            raw fetcher files (replaced each time, so late data fills in), then its graphs; then the cost graph (cost.<fetcher>.csv)
finish   -> destroy.sh only, prints whether post-run is needed
(plot and finish warn, never refuse, about steps after-all-steps hasn't read when the host has per-step after_all_steps fetchers)
post-run -> after_teardown fetchers (on AWS: billed cost, ~1 day later) -> only those fetchers' graphs
```

Each command holds the deployment's lock in `state.json`; `run` chains them per host × mode.
Every source writes only its own raw file (the client `client-requests.csv`, each fetcher its family's file) and only
`plot` joins them, so it doesn't matter when a fetcher's data arrives. `plot` lays out the windows from the step's own
`step-metadata.json` (times, `throughput_latency_window_s`, poll intervals), never from the current `ak-bench.yaml`.
A failed step, after-all-steps or plot stops `run` and leaves the deployment up (it prints the `finish` command).
The numbered stage list (0 pre-checks → 6 post-run, with sub-stages and the command that runs each) is in
`benchmark/README.md` → Stages and commands; keep it in step with any change to the flow.

## Code layout (split by role, not by topic)

```
ak_bench/
  fetchers/                 the ONLY code that calls a cloud / platform SDK
    core/                   contracts: BaseFetcher + the five family bases and their result dataclasses, FetcherSchedule
    common/                 maths any platform's fetchers share, no SDK and no I/O (OpenSpans: a count of open spans)
    <platform>/             aws/, later gcp/, azure/, kubernetes/: named after the system the code CALLS, not where AK runs
      common/               shared helpers that aren't contracts (SDK session, log-query helper); only when needed
      <family>/             scaling/, resources/, trace/, queue_depth/, cost/: one file per implementation
  hosts/                    which fetchers each host uses; no fetching code
    host.py                 Host, Deployment, RunInfo
    registry.py             HostRegistry: built-in name -> Host
    <platform>.py           the host bundles of one platform (aws.py, later gcp.py, ...)
  load/                     talks only to the deployed app: LoadGenerator, schedules, token signing
    driver/                 ClientDriver (base.py), DriverFactory (factory.py), one file per mode
  run/                      commands, state.json + lock, deployment-folder scripts, StepRunner, StepEndCheck; no SDK
  results/                  reads stored files, writes CSVs / graphs / metadata; no SDK
  time_grid.py              TimeGrid: the one "which slot is time t in" maths, used by results/ and fetchers/
app/                        the benchmarked AK app (mock agent, token identity), its own uv project
  deploy/<platform>/<host>/<mode>/                  deploy.sh, destroy.sh, Terraform, entry files
tests/                      mirrors ak_bench/, plus mocks/ (mock fetchers, mock host, MockWsServer, mock deploy folder)
                            and deploy/ (deployment-folder scripts run cloud-free, e.g. ecs terraform_env.sh)
```

Folder rules: a folder is created only when it holds a file (no empty `core/` or `common/`); file names name the
source (`ecs_api.py`), class names stay full (`EcsApiScalingInfoFetcher`); `tests/` mirrors `ak_bench/`.

## The five fetcher families (`fetchers/core/`)

| Family base | Result type (`fetch()` returns) | Stored in | `is_settled()` | `has_value()` |
|---|---|---|---|---|
| `ScalingInfoFetcher` | `ScalingInfo(samples: [CountSample])` | `scaling-samples.<fetcher>.csv` | every tier's latest `running` == its starting value | any `running` sample |
| `ResourceUsageFetcher` | `ResourceUsage(samples: [ResourceSample])` | `resource-usage.<fetcher>.csv` | – | always |
| `TraceFetcher` | `TraceInfo(stages: {request_id: {TraceStage: ts}})` | `stage-timestamps.<fetcher>.csv` | – | always |
| `QueueDepthFetcher` | `QueueInfo(samples: [QueueDepth])` | `queue-depth.<fetcher>.csv` | every queue's latest `waiting == in_flight == 0` | any sample |
| `CostFetcher` | `CostInfo(items: [CostItem])` | `cost.<fetcher>.csv` | – | always |

The family base writes `store()` (appends through `KeyedCsv` to the fetcher's own `<family>.<fetcher>.csv`, never a file another fetcher writes; a re-read in `after_step` / `after_all_steps` / `after_teardown` first deletes that file, once the read succeeded) and, where
it can, `is_settled()`. A platform subclass writes `fetch()` only. Only families with `is_settled()` can sit in
`cooldown_checks`.

## Where a fetcher runs: the host's `FetcherSchedule` lists

| List | When | `fetch()` window | `results` folder |
|---|---|---|---|
| `during_step` | background, every `poll_interval_s`, start of before → end of cool-down | (last poll, now) | step folder |
| `cooldown_checks` | each cool-down poll, in order; `fetch()` + `is_settled()`, nothing stored | (now − `cooldown_lookback_s`, now) | – |
| `after_step` | once per step, after the cool-down and `after_step_wait_s` (no wait when the list is empty) | (step start, step end) | step folder |
| `after_all_steps` | `after-all-steps`, before plot, after one wait from the last step's end | per-step fetcher: each step's (start, end); whole-run fetcher: (deploy start, now) | step folder; deployment folder |
| `after_teardown` | `post-run` | (deploy start, teardown end) | deployment folder |

The list picks the window; the fetcher never knows which list it is in. One object can be in one storing list plus
`cooldown_checks` (which stores nothing), never in two storing lists (see the one-CSV-per-fetcher rule below).
`BaseFetcher.per_step` (class flag, default `True`; the family sets it, `CostFetcher` is `False`) says whether a
fetcher's data belongs to one step or the whole run; `validate()` refuses a whole-run fetcher in `during_step`,
`cooldown_checks` or `after_step`, and `in_step_lists()` (what the step CSVs and graphs lay out) includes the per-step
fetchers in `after_all_steps`. Which list a fetcher goes in:

- current value only, no history (queue depth, running count) → `during_step`;
- history kept longer than the run, arriving within minutes (logs, most metrics) → `after_all_steps`: one wait at the end
  of the run instead of one per step; the fetcher's `per_step` flag says whether it is read per step or once;
- arrives in hours (cost, billing) → `after_teardown`, run by `post-run`;
- arrives late and is deleted quickly (sub-minute CloudWatch metrics, kept 3 h) → `after_step`;

## Rules every change follows

- **Record and report only.** The harness records CSVs and draws graphs. No thresholds, warnings about results,
  early stops, or auto-tuning of load or deployments. (Exceptions already built: the missing-responses `WARNING` per
  step.) The cool-down check reading fetcher values to end a step is part of the flow, not a judgement.
- **Only `fetchers/` calls a cloud or platform SDK.** `run/`, `load/`, `results/` and `hosts/` never do. Deploying
  is not Python: it is the deployment folder's `deploy.sh` / `destroy.sh`.
- **No per-cloud or per-host classes** (`AWSBenchmarker`, `LambdaBenchmarker`). Cloud, compute type and transport vary
  independently: fetchers are grouped by the platform they call, hosts are composed from them.
- **Built-ins only.** No `register()`, no dotted-path bring-your-own: a new host is an entry in `HostRegistry`, a new
  driver a branch in `DriverFactory`. Unknown names fail naming the built-ins.
- **The harness never branches on host type** (serverless vs containerized, AWS vs GCP). It only reads the lists.
- **Values at their own time.** Every value is stored and drawn at the time it describes, with the precision its source has. Never squeeze a value into wider time slots than its own: a sub-second reading stays sub-second, a per-minute value is drawn across its minute. A point reading (`period_s = None`) sits at its
  exact `ts`; a span value (`period_s` set) across the period ending at its `ts`. Only the throughput and latency
  columns (Tx/s, Rx/s, errors, timeouts, latency percentiles) are calculated over windows
  (`step_run.throughput_latency_window_s`); nothing else uses them.
- **Fetchers are stateless and thread-safe.** `run` and `deployment` are `fetch()` parameters; nothing per-call is
  kept on `self`.
- **One CSV per fetcher, never shared.** Each fetcher writes only its own `<family>.<fetcher>.csv`; two fetchers must
  never write the same CSV, or data is lost (a re-read deletes the fetcher's file). A fetcher is in **at most one
  storing list** (`during_step`, `after_step`, `after_all_steps`, `after_teardown`): in two, the later list's re-read
  deletes what the earlier one stored (a live-only source such as SQS loses the whole step's history).
  `cooldown_checks` stores nothing, so a fetcher can also sit there. A source can't be stored from two lists: a second
  fetcher of the same family is refused (one fetcher per family).
- **One fetcher per family per host.** Plot merges a family's CSVs per request and stage (trace columns carry no
  fetcher name), so a second fetcher of the same family would overwrite the first. Keep alternatives written but
  unbound; `FetcherSchedule.validate()` refuses two of one family before anything is deployed.
- **Fetcher names are unique per host.** The name is its CSV's file name and keys the columns, so two fetchers
  with one name would write one file and lose data. `FetcherSchedule.validate()` refuses a missing name and two distinct fetchers with one
  name, and one fetcher in two storing lists (the same object in a storing list and `cooldown_checks` is fine).
- **A tier is a key of `deployment.resources`.** Adding a tier is a `deployment.json` change only; fetchers loop over
  tiers and CSVs / graphs lay out columns per tier.
- **Failures never stop the run.** `FetcherInvoker` logs a failing fetcher to the run log and carries on; its columns
  stay empty.
- Follow `ak-dev-code-quality` (classes over script-style functions, one-line section comments) and
  `ak-dev-testing-conventions`.

## Tests and checks

```bash
(cd benchmark && uv run pytest -q)        # harness, cloud-free; runs in CI (test-reusable.yaml)
(cd benchmark/app && uv run pytest -q)    # the benchmarked app; runs in CI
make lint-benchmark-check                 # ruff check + format over benchmark/; runs in CI (lint-check-all)
```

CI runs `pytest` for both projects, and `make lint-check-all` includes `lint-benchmark-check`. No test may
need a cloud account, a cloud region or network beyond `127.0.0.1`. Test folders have no `__init__.py`, so every
test file name must be unique across `tests/` (pytest refuses two `test_cloudwatch_metric.py` in different folders). Tests register the mock host with
`monkeypatch.setitem(HostRegistry._BUILTINS, "mock", mock_host())` (`tests/mocks/host.py`) and use the scripted mock
fetchers in `tests/mocks/fetchers.py`.

## Docs to keep in sync

- A change to what is measured, a new host, fetcher or driver: update `docs/specs/786-benchmark-system/design.md`
  (Hosts table, Client drivers, the per-platform research) and `benchmark/README.md` if a command or config key
  changes.
- A new deployment-folder input or output: `benchmark/app/deploy/README.md` and the #786 Deployment folders section.
- A new extension pattern or a rule learned while building one: update the matching `ak-dev-bench-*` skill.
