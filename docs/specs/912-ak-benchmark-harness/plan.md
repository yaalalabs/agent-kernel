# #912: Benchmark harness (`ak-bench` core) — Implementation Plan

Builds [spec.md](spec.md) in twelve iterations. Section names below are `spec.md` sections. Each iteration adds its own
tests and leaves both projects green:

- harness: `cd benchmark && uv run pytest -q`
- app: `cd benchmark/app && uv run pytest -q`

Before starting: the `TraceStage` / `TraceLine` parser comes from #911, on `develop` since #1002.

No file under `ak-py/` changes in any iteration.

## Iteration 1: Project skeleton and config

- **Goal:** `benchmark/` installs with uv, `ak-bench --help` runs, and `ak-bench.yaml` loads into `BenchConfig`
  with every rule of `design.md` Configuration.
- **Files:** `benchmark/pyproject.toml`, `uv.lock`, `README.md` (install + test commands only for now),
  `ak-bench.example.yaml`, `ak_bench/__init__.py`, `errors.py`, `config.py`, `cli.py` (sub-commands parsed, each
  still raising "not implemented"), `tests/conftest.py` (`fast_config`), `tests/test_config.py`
- **Steps:**
  1. Write `pyproject.toml` as in Dependencies and tooling (path source on `../ak-py`, `ak-bench` script, dev group);
     `uv lock`.
  2. Add the error classes (Errors).
  3. Add `BenchConfig` (an AKConfig-style pydantic-settings `BaseSettings` on `YamlConfigSettingsSource`, with `get()` / `_reset()`) and its sub-models, `FetchersConfig.poll_interval_for` /
     `check_names`, `MockAgentConfig.delays`, `max_cooldown_for` (Configuration).
  4. Add `ak-bench.example.yaml` with every #786 key and its default plus the two new `step_run` keys.
  5. Add `BenchCli` with the global flags and the six sub-commands' arguments, and `main()` (Commands → CLI).
- **Verify:** `uv run ak-bench --help`; `uv run pytest tests/test_config.py -q`

## Iteration 2: Fetcher contracts and host types, CSV store, run log, host registry

- **Goal:** a mock host made of one mock fetcher per family loads, validates, and each family stores its rows (one CSV per
  fetcher since 2026-12-07), thread-safely.
- **Files:** `ak_bench/fetchers/core/{base,scaling,resources,trace,queue_depth,cost,fetcher_schedule}.py`,
  `hosts/host.py`, `hosts/registry.py`, `results/common/keyed_csv.py`, `run/run_log.py`, `run/fetcher_invoker.py`,
  `tests/mocks/fetchers.py`, `tests/mocks/host.py`, `tests/fetchers/core/test_fetcher_schedule.py`,
  `tests/fetchers/core/test_family_store.py`, `tests/fetchers/core/test_is_settled.py`, `tests/test_registries.py` (host part)
- **Steps:**
  1. Add the dataclasses, `RunInfo`, `Deployment` (`from_json` / `to_json`), `Host` (Fetcher contracts and host types).
  2. Add `KeyedCsv` with the per-path lock and temp-file write (Fetcher contracts and host types → `KeyedCsv`).
  3. Add `BaseFetcher` (`fetch_and_store`, `is_settled`, `has_value`) and the five family bases with their `store()`
     and `is_settled()` (Fetcher contracts and host types → family table).
  4. Add `FetcherSchedule` (`all`, `validate`) with the four refusal rules.
  5. Add `RunLog` (Run log) and `FetcherInvoker` (Step runner → `FetcherInvoker`).
  6. Add `HostRegistry` with an empty `_BUILTINS`; `Deploy.check` and `Step` run `validate()`, `get()` doesn't (Registries).
  7. Add the mock fetchers and `mock_host()` (Testing → Fixtures).
- **Verify:** `uv run pytest tests/fetchers/core tests/test_registries.py -q`

## Iteration 3: Benchmarked app (mock agent and token auth)

Independent of Iterations 1–2; can be built in parallel.

- **Goal:** `benchmark/app/` runs the mock agent or the real agent, and accepts only signed tokens.
- **Files:** `benchmark/app/pyproject.toml`, `uv.lock`, `README.md`, `agent.py`, `config.yaml`, `mock_agent.py`,
  `identity.py`, `app/deploy/README.md`, `app/tests/test_mock_agent.py`,
  `app/tests/test_identity.py`
- **Steps:**
  1. Write `pyproject.toml` like `e2e/app/pyproject.toml` with `agentkernel[api,openai]` from `../../ak-py`;
     `uv lock` (Dependencies and tooling).
  2. Add `MockRunner` / `MockAgent` (Mock agent app).
  3. Add `BenchIdentityProvider` (Client authentication).
  4. Add `mock_delays()` and `agent.py` (mock vs real selection, raise when only one variable is set) and `config.yaml` (Mock agent app →
     `config.yaml`).
  5. Write `app/deploy/README.md` with the deployment-folder script contract, including "no component sets
     `AK_BENCH_AUTH_SECRET`" (Deployment folders).
- **Verify:** `cd benchmark/app && uv run pytest -q`

## Iteration 4: Load generator and WebSocket complete driver

- **Goal:** N clients connect to a local mock server, send burst or steady load, and every request ends `ok`,
  `error` or `timeout` with the right timestamps.
- **Files:** `ak_bench/load/records.py`, `driver/base.py`, `driver/ws_complete.py`, `driver/factory.py`, `token.py`,
  `schedule.py`, `generator.py`, `tests/mocks/ws_server.py`, `tests/load/test_schedule.py`, `tests/load/test_ws_complete_driver.py`,
  `tests/load/test_load_generator.py`, `tests/load/test_token_cross_check.py`, `tests/test_registries.py` (driver part)
- **Steps:**
  1. Add `RequestRecord`, `ResponseEvent`, `RequestStatus` (Load generator → Records).
  2. Add `ClientDriver` and `WebSocketCompleteDriver` (frame, receive task, reply matching, `trace_stages`).
  3. Add `DriverFactory` (Registries).
  4. Add `TokenSigner` (Client authentication).
  5. Add `BurstSchedule` / `SteadySchedule` (Schedules).
  6. Add `LoadGenerator` and `LoadResult` (`connect`, `run`, timeout watcher, `all_settled`, `close`).
  7. Add `MockWsServer` (Testing → Fixtures).
- **Verify:** `uv run pytest tests/load tests/test_registries.py -q`

## Iteration 5: State, deployment lock, deployment folders, results layout

- **Goal:** a mock deployment folder deploys and destroys through its scripts, `state.json` round-trips, and the step
  lock follows the live / stale / other-machine rules.
- **Files:** `ak_bench/run/state.py`, `run/deployment_folder.py`, `results/common/layout.py`,
  `tests/mocks/deploy/mock-async-complete/{deploy.sh,destroy.sh}`, `tests/run/test_state_and_lock.py`
- **Steps:**
  1. Add `ResultsLayout` with the step-folder padding (Results layout).
  2. Add `DeploymentFolder` and `ScriptEnv` (Deployment folders).
  3. Add `DeploymentState` (`locate`, `create`, `update` with `flock`, `0600` file) (State).
  4. Add `DeploymentLock` (`acquire`, `release`, `force_unlock`) (State → Lock rules).
  5. Add the mock deployment folder scripts with `MOCK_DEPLOY_EXIT` / `MOCK_DESTROY_EXIT` (Testing → Fixtures).
- **Verify:** `uv run pytest tests/run/test_state_and_lock.py -q`

## Iteration 6: Step runner and step-end check

- **Goal:** one step runs connect → before → load → cool-down → wait + fetch against the mock host and server, and
  returns a `StepRecord`.
- **Files:** `ak_bench/run/step_end_check.py`, `run/step_runner.py`, `tests/run/test_step_end_check.py`,
  `tests/run/test_step_runner.py`
- **Steps:**
  1. Add `StepEnd` / `StepEndCheck` (`start`, `poll`, settle window, max cool-down first) (Step-end check).
  2. Add `StepRecord` / `StepRunner` with the tracking tasks, the 30 s stop timeout and the missing-responses
     `WARNING` (Step runner).
- **Verify:** `uv run pytest tests/run/test_step_end_check.py tests/run/test_step_runner.py -q`

## Iteration 7: CSVs

- **Goal:** from a `StepRecord` and the raw fetcher files, every step CSV is written (no summary CSV: #786 Later).
- **Files:** `ak_bench/results/common/percentiles.py`, `results/csv/{per_request,per_window}.py`,
  `results/csv/{scaling_columns,resource_columns}.py`, `results/metadata.py`, recorded CSV fixtures
  under `tests/fixtures/`, `tests/results/test_results.py`
- **Steps:**
  1. Add `percentiles()` (Percentiles).
  2. Add `PerRequestWriter` (Per-request CSV).
  3. Add `WindowGrid`, `PerWindowWriter`, `ScalingCollector`, `ResourceCollector` with the fill rule and the
     declared empty columns (Per-time-window CSV).
  4. Add `RunMetadataWriter` / `StepMetadataWriter` (Metadata).
- **Verify:** `uv run pytest tests/results/test_results.py -q`

## Iteration 8: Graphs

- **Goal:** every per-step graph and the cost graph are drawn from CSVs alone, empty data included (no graphs
  comparing the steps: #786 Later).
- **Files:** `ak_bench/results/graphs/{plots,step_graphs,cost_graph}.py`, `tests/results/test_plots.py`
- **Steps:**
  1. Add `StepPlots` with the #786 drawing rules, `Agg` backend, temp-file write, per-graph error
     logging (Graphs).
  2. Add `CostReport`.
- **Verify:** `uv run pytest tests/results/test_plots.py -q`

## Iteration 9: Commands and the teardown rules

- **Goal:** `deploy`, `step`, `after-all-steps`, `plot`, `finish`, `post-run` and `run` work end to end against the
  mock host; a failed `deploy.sh` is cleaned up, a failed `run` is left up with the `finish` command in its error;
  Ctrl-C tears nothing down and leaves the deployment for `finish`.
- **Files:** `ak_bench/run/commands.py`, `cli.py` (wire each sub-command to its class, `--force-unlock` help text),
  `README.md` (command reference), `tests/run/test_commands.py`, `tests/run/test_teardown_guarantee.py`
- **Steps:**
  1. Add `Deploy` (checks 1–6 before any script, cleanup on `ScriptFailed`) (Commands).
  2. Add `Step` and `Step.force_unlock` (deployment lock held for the whole command, `--replace`); every other
     command on a deployment holds the same lock.
  3. Add `AfterAllSteps`, `Plot`, `Finish` (teardown only; deletes `auth_secret` after a good teardown), `PostRun`
     (draws only its fetchers' graphs through `FetcherGraphs`).
  4. Add `Run` (dry check of every combination, step order, the `after_all_steps_wait_s` wait, no `Finish` after a
     failed step, after-all-steps or plot: `RunStopped` names the `finish` command; none on Ctrl-C).
  5. Wire the CLI: `BenchError` → exit 1, `KeyboardInterrupt` → exit 130; `DeploymentLock` logs the Ctrl-C `WARNING`.
  6. Finish `benchmark/README.md`: commands, `ak-bench.yaml` reference, when to use `--force-unlock`.
- **Verify:** `uv run pytest tests/run/test_commands.py tests/run/test_teardown_guarantee.py -q` (the mock host exists only
  inside the tests, so there is no by-hand `ak-bench run` until the AWS issues add a real host)

## Iteration 10: Tests and CI

- **Goal:** the full suites pass and the harness and app tests run on every PR.
- **Files:** `.github/workflows/test-reusable.yaml`
- **Steps:**
  1. Add the "Test benchmark harness" step after "Test ak-py" in the `unit-tests` job (Consumer changes).
  2. Run both full suites; check that no test needs network beyond `127.0.0.1` or a cloud account.
  3. Add the "Test benchmark app" step with `working-directory: benchmark/app` (O8, decided yes 2026-11-25).
- **Verify:** `cd benchmark && uv run pytest -q`; `cd benchmark/app && uv run pytest -q`; the PR's `unit-tests`
  job shows both new steps passing.

## Iteration 11: Sync docs and skills

- `AGENTS.md:28-49` (Repo map): add a `benchmark/` line next to `e2e/` (`ak-bench` harness + benchmarked app, see
  `benchmark/README.md`).
- `.agents/skills/ak-dev-testing-conventions/SKILL.md:577` (`test-reusable.yaml` description): add that `unit-tests`
  also runs `uv run pytest` in `benchmark/` and `benchmark/app/`.
- `AGENTS.md` (dev skills table): add a row for the `ak-dev-bench-*` skills.
- New dev skills under `.agents/skills/`: `ak-dev-bench-architecture`, `ak-dev-bench-change-harness`,
  `ak-dev-bench-new-fetcher`, `ak-dev-bench-new-host`, `ak-dev-bench-new-client-driver`.
- `Makefile`: `lint-benchmark` / `lint-benchmark-check` (ruff check + format over `benchmark/`), called by
  `lint-all` / `lint-check-all`.
- Changelog fragment `changelog.d/912.added.md`.
- No update needed (checked):
  - `.agents/skills/ak-dev-code-quality/SKILL.md:307` and `docs/docs/core-concepts/configuration.md:398` describe the
    `TRACE` level from #911; this issue doesn't change it.
  - `ak-dev-architecture`: the harness is outside the `agentkernel` package and adds no AK component.
  - Docs website and bundled skills (`ak-py/src/agentkernel/skills/`): the benchmark is an AK-team tool, not a user
    feature.
  - `benchmark/README.md` and #786 `design.md` already cover `--force-unlock`.
- Run the `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` flows before merge to confirm.

## Iteration 12: `plot` builds the step CSVs

- **Goal:** `step` writes only `client-requests.csv` and `step-metadata.json` (besides the fetchers' raw files);
  `plot` builds `per-request.csv` and `per-time-window.csv` from them, so a fetcher whose data arrives after the step
  still lands in the CSVs on the next `plot` (decided 2026-12-06). Same file names, columns and graphs as before.
- **Files:** `ak_bench/results/common/keyed_csv.py`, `results/csv/{per_request,per_window}.py`, `run/commands.py`,
  `tests/fixtures/step/{client-requests.csv,step-metadata.json}`, `tests/fixtures/step-csvs/`,
  `tests/results/{test_results,test_plots}.py`, `tests/run/test_commands.py`
- **Steps:**
  1. Add `KeyedCsv.replace()` (write exactly these rows, header even with none), and a `timespec` to
     `KeyedCsv.cell()`: the client times in `client-requests.csv` and the step times in `step-metadata.json` are
     written to the microsecond, so `plot` puts each request in the window the step's own clock would.
  2. Add `ClientRequests` next to `PerRequestWriter` (Client requests); `Step` writes it after saving the step times,
     then `step-metadata.json`, and no longer builds the CSVs.
  3. `PerRequestWriter.write(step_dir)` reads `client-requests.csv`; `PerWindowWriter(host, deployment).write(step_dir)`
     reads it and the step times and `time_window_s` (`throughput_latency_window_s` since 2026-12-07) from `step-metadata.json`. Both replace their file.
  4. `Plot.draw`: build then draw a step with both files; draw an old folder with only `per-request.csv`; skip any
     other with a run-log line; a step whose CSVs fail is logged and the others go on.
  5. Record the CSVs the old code built from the fixtures in `tests/fixtures/step-csvs/` and check the new build
     against them.
- **Verify:** `cd benchmark && uv run pytest -q`

## Iteration 13: Fetch the cloud data once, after all steps

- **Goal:** a run waits once for late cloud data instead of once per step: `after-all-steps` reads each step's
  per-step data over that step's own range, after one wait from the last step's end (decided 2026-12-06). Same
  files and columns as before.
- **Files:** `ak_bench/fetchers/core/{base,cost,fetcher_schedule}.py`, `run/{step_runner,commands,state}.py`,
  `config.py`, `results/metadata.py`, `cli.py`, `ak-bench.example.yaml`, `tests/mocks/host.py`,
  `tests/fetchers/core/test_fetcher_schedule.py`, `tests/run/{test_commands,test_step_runner,test_teardown_guarantee}.py`
- **Steps:**
  1. Add `BaseFetcher.per_step` (`True`; `CostFetcher`: `False`); `validate()` refuses a whole-run fetcher in a step
     list; `in_step_lists()` includes the per-step `after_all_steps` fetchers.
  2. `StepRunner`: wait `after_step_wait_s` and fetch only when `after_step` has fetchers.
  3. `AfterAllSteps`: wait what is left since the last step ended, per-step fetchers over each step into its folder
     (skip a step without `client-requests.csv`), whole-run fetchers once into the deployment folder, save
     `after_all_steps_at`; `Run` no longer passes a wait.
  4. `DeploymentState.steps_not_read()`; `plot` and `finish` warn about those steps when the host has per-step
     `after_all_steps` fetchers.
  5. Move the mock host's `trace` and `resource` to `after_all_steps`.
- **Verify:** `cd benchmark && uv run pytest -q`
