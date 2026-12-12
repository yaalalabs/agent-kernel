# #914: AWS Lambda benchmark host (`lambda`, WebSocket complete) — Implementation Plan

Order of work for [spec.md](spec.md) (requirements: [design.md](design.md)). Each iteration leaves
`cd benchmark && uv run pytest -q` green. Tests for new code land with the code (cloud-free, stubbed SDK); the
"Tests" iteration closes the gaps and runs the whole suite. The deployment folder is checked by hand in the
acceptance run, not in CI.

## Execution order

- Fetcher chain, in order: 2 (`boto3` + `common/`) → 3 (sqs, trace) → 4 (scaling) → 5 (memory) → 6 (`lambda`
  host).
- 7 (deployment folder) depends on nothing else and can be done at any point before 8.
- Then 8 (tests) → 9 (billed cost, needs 2 and 6) → 10 (acceptance run, needs 1-7 and 9) → 11 (docs, skills,
  changelog).
- 9's real `post-run` (its steps 6-7) runs about a day after iteration 10's `finish`.
- 1 (route fix) and 12 (load label, `TimeGrid`) were done here, then moved to #912 with the other shared harness
  changes (2026-12-05; design: "Harness changes moved to #912").

## Iteration 1: Chat route in the WebSocket frame

> Moved to #912 on 2026-12-05: the driver, the mock server and the driver test are #912's now.

- **Goal:** every frame the driver sends carries `"route": "chat"`; the mock server proves it.
- **Files:** `benchmark/ak_bench/load/driver/ws_complete.py`, `benchmark/tests/mocks/ws_server.py`,
  `benchmark/tests/load/test_ws_complete_driver.py`.
- **Steps:**
  1. Add `CHAT_ROUTE = "chat"` to the driver and put it in the frame (#912 spec, the driver's `send()`).
  2. Mock server: a frame whose `route` isn't `"chat"` gets the `$default` `SYSTEM_RESPONSE`, no `CHAT_QUEUED` or
     reply, and bumps a `misrouted` counter.
  3. Driver test (`:34`): expected frame gains the route; new case with a route-less frame asserts the `$default` reply and
     `misrouted == 1`.
- **Verify:** `uv run pytest -q tests/load` (all load tests still pass against the stricter mock server).

## Iteration 2: `boto3` and the shared AWS helpers

- **Goal:** `fetchers/aws/common/` exists and is tested; nothing uses it yet.
- **Files:** `benchmark/pyproject.toml`, `benchmark/uv.lock`; new `ak_bench/fetchers/aws/__init__.py`,
  `common/__init__.py`, `common/session.py`, `common/cloudwatch_logs.py`, `common/cloudwatch_metrics.py`,
  `common/periods.py`; tests `tests/fetchers/aws/common/test_aws_common_{session,logs_insights,metric_data,periods}.py`.
- **Steps:**
  1. `boto3>=1.42.96,<2.0.0` in `dependencies`, then `uv lock` (spec: Config changes).
  2. `AwsClients` (spec: `AwsClients`).
  3. `LogsInsights` + `LogsInsightsLimitError`: one run, half-open `@timestamp` filter, every result page read, split by
     `recordsMatched`, split points on `align_s`, recursion, smallest-range error (spec: `LogsInsights`).
  4. `MetricQuery` / `MetricData` with paging (spec: `MetricData`).
  5. `DelayedPeriods.window()` / `starts()` (spec: `DelayedPeriods`).
  6. Tests per the spec's Testing table rows for these four files (`MetricData`'s `NextToken` paging included).
     New test folders get no `__init__.py`, like the existing ones.
- **Rule for every fetcher in iterations 3-5:** return an empty result for an empty `resources` / `queues` / `logs`
  before reading `settings["region"]` (spec: Fetchers), and keep per-call state in locals only.
- **Verify:** `uv run pytest -q tests/fetchers/aws/common`.

## Iteration 3: Queue depth and trace fetchers

- **Goal:** `sqs` and `aws.cloudwatch_logs` return `QueueInfo` / `TraceInfo` from stubbed clients.
- **Files:** new `fetchers/aws/queue_depth/{__init__,sqs}.py`, `fetchers/aws/trace/{__init__,cloudwatch_logs}.py`;
  tests `tests/fetchers/aws/queue_depth/test_aws_queue_depth_sqs.py`,
  `tests/fetchers/aws/trace/test_aws_trace_cloudwatch_logs.py`.
- **Steps:**
  1. `SqsQueueDepthFetcher` (spec: `SqsQueueDepthFetcher`).
  2. `CloudWatchLogsTraceFetcher`: one query over all log groups, `TraceLine.parse`, line timestamp, earliest stage
     kept (spec: `CloudWatchLogsTraceFetcher`).
  3. Tests per the Testing table.
- **Verify:** `uv run pytest -q tests/fetchers/aws/queue_depth tests/fetchers/aws/trace`.

## Iteration 4: Scaling fetchers

- **Goal:** `aws.cloudwatch_metric.ConcurrentExecutions` gives one `running` count per tier per minute;
  `aws.lambda_log_streams` written (not bound).
- **Files:** new `fetchers/aws/scaling/{__init__,cloudwatch_metric,lambda_log_streams}.py`; tests
  `tests/fetchers/aws/scaling/test_aws_scaling_{cloudwatch_metric,lambda_log_streams}.py`.
- **Steps:**
  1. `CloudWatchMetricScalingInfoFetcher`: `DelayedPeriods` window, one `MetricData.get` for all tiers, period-end
     `ts`, missing period → 0, `metric_delay_s = 120`, `_now()` hook (spec: `CloudWatchMetricScalingInfoFetcher`).
  2. `LambdaLogStreamsScalingInfoFetcher`: `period_s` not whole minutes in 60-3600 refused (`bin()` caps `s` at 60), REPORT `stats ... bin()` with `align_s`
     (spec: `LambdaLogStreamsScalingInfoFetcher`).
  3. Tests per the Testing table (`MetricData`'s paging is already tested in iteration 2).
- **Verify:** `uv run pytest -q tests/fetchers/aws/scaling`.

## Iteration 5: Memory fetchers

- **Goal:** `aws.lambda_report_memory` and `aws.lambda_insights` write the four memory columns; CPU stays empty.
- **Files:** new `fetchers/aws/resources/{__init__,lambda_report_memory,lambda_insights}.py`; tests
  `tests/fetchers/aws/resources/test_aws_resources_{lambda_report_memory,lambda_insights}.py`.
- **Steps:**
  1. Shared shape: `metrics`, `bin_s` (whole minutes, written `bin(<bin_s / 60>m)`), `align_s=bin_s`, bin-end `ts`,
     `bin` parsed with `LogsInsights.parse_time` (spec: Memory fetchers).
  2. `LambdaReportMemoryResourceFetcher`: per-tier REPORT query, MB (÷ 10⁶) and `%` maths.
  3. `LambdaInsightsResourceFetcher`: one query on `/aws/lambda-insights`, `per_log_stream`, function → tier, only
     `ResourceNotFoundException` caught.
  4. Tests per the Testing table, including `fetch_and_store` writing `resource-usage.<fetcher>.csv`.
- **Verify:** `uv run pytest -q tests/fetchers/aws/resources`.

## Iteration 6: `lambda` host and registry

- **Goal:** `HostRegistry.get("lambda")` returns the host, whose lists pass `validate()`; `ak-bench deploy --host lambda` finds it.
- **Files:** new `ak_bench/hosts/aws.py`; `ak_bench/hosts/registry.py`; `ak-bench.example.yaml`;
  new `tests/hosts/test_aws_hosts.py`; `tests/test_registries.py`.
- **Steps:**
  1. `hosts/aws.py`: one `AwsClients`, one object per fetcher, the five lists in the design's order, the "written,
     not bound" comment for `aws.lambda_log_streams` (spec: `lambda` host).
  2. `registry.py`: `_BUILTINS = {**aws.HOSTS}`; docstring "ecs comes with #915".
  3. Drop `fetchers.aws.ecs_api` from `ak-bench.example.yaml` (`:25-26`). The `aws.ecs_api` names in
     `tests/test_config.py:116-126` are in the tests' own inline configs, not the example, so they stay.
  4. `tests/hosts/test_aws_hosts.py` per the Testing table (offline import included).
  5. `tests/test_registries.py`: `:13-16` expects `built-ins: lambda, mock`; `:19-21` patches `_BUILTINS` to `{}`;
     `:28` expects `["lambda", "mock"]`.
- **Verify:** `uv run pytest -q tests/hosts tests/test_registries.py tests/test_config.py` (`test_config.py` loads
  the example file, `:49`).

## Iteration 7: Deployment folder `benchmark/app/deploy/aws/lambda/async-complete/`

- **Goal:** `deploy.sh` / `destroy.sh` follow the script contract; bad inputs fail in Terraform (validations, output
  precondition) or AWS.
- **Files:** the shared `../modules/lambda_insights/main.tf`; new folder with `terraform_env.sh`, `deploy.sh`, `destroy.sh`, `providers.tf`, `variables.tf`,
  `main.tf`, `outputs.tf`, `.terraform.lock.hcl`, the four entry files, `README.md`.
- **Steps:**
  1. `../modules/lambda_insights/main.tf` (shared by every Lambda folder): the Lambda Insights region → ARN map
     copied from AWS's x86-64 table for one version, version and date in a comment; `layer_arn` output refusing a
     missing region (spec: Inputs).
  2. `terraform_env.sh`: the `AK_BENCH_*` inputs as `TF_VAR_*`, `TF_DATA_DIR`, `tf_init` (spec: Inputs). No
     pre-Terraform check script (decided 2026-11-29).
  3. Entry files (spec: Entry files).
  4. Terraform: `providers.tf` (S3 backend, `default_tags`, `docker` with `disable_docker_daemon_check`), `variables.tf`, `main.tf` (module,
     `local.tiers`, the two `SecureString`s, the connection handler's SSM policy), `outputs.tf` (`deployment`).
     Generate `.terraform.lock.hcl` with `terraform providers lock` for the three platforms (spec: Terraform,
     Working files).
  5. `deploy.sh` steps 1-7 and `destroy.sh` steps 1-6 (spec: `deploy.sh`, `destroy.sh`).
  6. Folder `README.md` (spec: Folder `README.md`).
- **Verify:** in the folder, `TF_DATA_DIR=$(mktemp -d) terraform init
  -backend=false && terraform validate` (downloads providers and registry modules, so it needs network; the temp
  `TF_DATA_DIR` keeps `.terraform/` out of the folder); `bash -n deploy.sh && bash -n destroy.sh`.

## Iteration 8: Tests

- **Goal:** every row of spec.md's Testing table exists and passes; lint clean.
- **Files:** any test file from iterations 1-7 still missing a row.
- **Steps:**
  1. Walk the spec's Testing table and changed-tests list; add what's missing.
  2. Check test file names are unique across `tests/` (no `__init__.py` in the test folders).
- **Verify:** `cd benchmark && uv run pytest -q && uv run ruff check . && uv run ruff format --check .`

## Iteration 9: Billed cost (`aws.cost_explorer`)

- **Goal:** `post-run` on a `lambda` deployment writes `cost.<fetcher>.csv` (UnblendedCost per day × service, by the
  `ak-bench-run-id` tag) and only the billed cost graph; R7 answered.
- **Files:** new `ak_bench/fetchers/aws/cost/{__init__,cost_explorer}.py`; `ak_bench/hosts/aws.py`; new
  `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py`; `tests/hosts/test_aws_hosts.py`;
  `app/deploy/aws/lambda/async-complete/README.md`; `benchmark/README.md`; `changelog.d/914.added.md`.
- **Steps:**
  1. `CostExplorerCostFetcher`: request, every page, Logs Insights usage dropped, rows per day × service (spec:
     `CostExplorerCostFetcher`).
  2. `hosts/aws.py`: `cost = CostExplorerCostFetcher(clients)` in `after_teardown`, replacing the "#916" comment
     (spec: `lambda` host).
  3. Tests:
     - new `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py` per the spec's Testing row: the request filter
       (tag key and value, metric, granularity, grouping, window), the mapping to `CostItem` rows, pagination, the
       excluded Logs Insights charges, an empty deployment record, `fetch_and_store` writing `cost.<fetcher>.csv`; no
       `__init__.py` in the new test folder;
     - `tests/hosts/test_aws_hosts.py`: `LAMBDA_LISTS["after_teardown"] = ["aws.cost_explorer"]`; post-run's
       graphs for that list are `cost-by-service.png` only (#912's `FetcherGraphs`).
  4. Folder README: cost prerequisites (tag activation, `ce:GetCostAndUsage`), the `post-run` line, no-`cost.<fetcher>.csv`
     advice, the untagged log group (spec: Folder `README.md`); `benchmark/README.md`: `ce:GetCostAndUsage` and the
     tag prerequisite; the changelog fragment mentions the billed cost.
  5. Activate `ak-bench-run-id` as a cost allocation tag before iteration 10's deploy, if not yet.
  6. By hand, about a day after iteration 10's `finish` (which prints `post-run needed: aws.cost_explorer`):
     `ak-bench post-run --deployment $DEP`; check `cost.<fetcher>.csv` (rows per day × service, the deploy-to-teardown days,
     no Logs Insights `DataScanned-Bytes` charge) and `graphs/cost-by-service.png`; run it again and check the rows
     are replaced, not doubled.
  7. Answer R7: compare the tagged services with what the deployment creates (Lambda, SQS, API Gateway, CloudWatch
     Logs, SSM, ECR, ...), list anything untagged or shared (the `/aws/lambda-insights` log group), and confirm the
     torn-down resources' cost is returned. Record it in #786 `design.md` and `Scratches/25.Benchmarking-Design/`
     (both artifacts), and confirm the Logs Insights usage type name seen in the bill.
- **Verify:** `uv run pytest -q tests/fetchers/aws/cost tests/hosts`, then the full suite and lint as in iteration 8;
  steps 6-7 by hand.

## Iteration 10: Acceptance run (by hand, real AWS)

- **Goal:** the design's Acceptance list holds and the first-run checks are answered.
- **Steps:**
  1. Mock-agent run with `step_run.after_all_steps_wait_s` 300: `ak-bench run --host lambda --steps <small N>`, then a
     1000 step; check every Lambda column (queue depth both queues, trace stages, `aws.lambda_invocations` per tier,
     memory from Lambda Insights only; CPU empty) and the cool-down check order in the run log.
  2. Tag on every resource; auth secret only in SSM; tokens accepted at `$connect`.
  3. A run with `host_settings.lambda.lambda_insights: false` (no layer, `aws.lambda_insights` empty).
  4. The run log shows deploy → steps (no after-step wait) → after-all-steps (one wait, "step steady/1: 3 fetchers"
     per step) → plot → finish, and `finish` runs
     only `destroy.sh`. After `finish`: nothing tagged with the deployment id is left (only `/aws/lambda-insights`).
  5. Record the first-run checks (design: "Check on the first runs"): package sizes (printed by `deploy.sh`), Logs Insights split
     count and time for the 1000 step, the `toMillis(@timestamp)` filter and `bin()` alignment,
     128 MB request handler, the REPORT `@memorySize` unit (÷ 10⁶), R1-R4. From R2, replace the 120 s constructor defaults of `metric_delay_s` and `log_delay_s`;
     from R4, set `per_log_stream` in `hosts/aws.py`. Update the matching tests and re-run iteration 8's verify.
- **Verify:** results folder holds the CSVs and graphs with the columns above; findings recorded in iteration 11.

## Iteration 11: Sync docs, skills and changelog

Everything in design.md "Docs, skills, changelog and config". Every #914 change to a benchmark doc is also made in
#786 `design.md` and `Scratches/25.Benchmarking-Design/` in the same turn (both artifacts republished).

- **Harness-only wording from #912, now out of date** (written when no host existed):
  - `benchmark/README.md:7`: the "no built-in host yet ... (#917)" status line → the `lambda` host and its folder,
    `ecs` with #915; add the harness caller's IAM permissions (`sqs:GetQueueAttributes`, `logs:StartQuery`,
    `logs:GetQueryResults`, `cloudwatch:GetMetricData`, plus what Terraform needs).
  - `benchmark/README.md:58`: the `deploy --host ecs` example → `--host lambda`.
  - `benchmark/app/deploy/README.md:5`: "There are none yet: they come with the host issues" → names
    `aws/lambda/async-complete/`.
  - `benchmark/ak_bench/hosts/registry.py:8` docstring: already changed in iteration 6.
  - `changelog.d/912.added.md`: drop "No built-in host ships yet" (#912 is unreleased).
  - `.agents/skills/ak-dev-bench-new-host/SKILL.md:194-196` and `:212`: the "once `_BUILTINS` holds real hosts" and
    "once the first host lands" notes are done; describe today's registry tests (`built-ins: lambda, mock`,
    `_BUILTINS` patched to `{}` for `(none)`) and point to `hosts/aws.py` / `aws/lambda/async-complete/` as the
    reference host.
- **Other docs:**
  - `benchmark/app/deploy/README.md:30` and `benchmark/app/README.md:6-10`: the mock delays go unchanged to every
    component that imports `agent`.
  - Docs website: no `ak-bench` page (`grep -rl ak-bench docs/src docs/docs` is empty), no change.
- **Other dev skills** (`.agents/skills/`):
  - `ak-dev-bench-new-fetcher/SKILL.md:142-147`: name `fetchers/aws/common/` (`AwsClients`, `LogsInsights`,
    `MetricData`, `DelayedPeriods`) as the helpers to reuse; `:199`: the `FakeClients` + `Stubber` test pattern.
  - `ak-dev-bench-new-client-driver/SKILL.md:118`: check the front door's route selection with the frame shapes (API
    Gateway routes on `$request.body.route`).
  - `ak-dev-bench-architecture`: no change (generic code map). User skills under `ak-py/src/agentkernel/skills/`:
    none mention `ak-bench`, no change.
  - Confirm with `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` before merge.
- **Design folders:** #786 `design.md` and `Scratches/25.Benchmarking-Design/` get the R1-R4 answers, the first-run
  findings and the chosen `metric_delay_s` / `per_log_stream` from iteration 10. The #914 decisions are already
  there (done 2026-11-27).
- **Changelog** (with `ak-dev-sync-changelog-from-branch`): `changelog.d/914.added.md`, `ak-bench`'s first built-in
  host `lambda` (behavioural changes 1 and 2). No `fixed` fragment for the chat route (now in #912): the
  harness is unreleased, so no user had the bug.

## Iteration 12: Sends labelled as load, on a shared `TimeGrid`

> Moved to #912 on 2026-12-05, except the `fetchers/aws/common/` part: `DelayedPeriods` and
> `LogsInsights._split_points` on `TimeGrid` stay here.

- **Goal:** the window that contains `t_load_up` is `load` in `per-time-window.csv`; one `TimeGrid` replaces the slot
  maths in `WindowGrid`, `fill_periods`, `DelayedPeriods` and `LogsInsights._split_points` (spec: Slot maths).
  `fill_periods` and the carry-forward went on 2026-12-07: readings sit at their own time (`WindowGrid.place`).
- **Files:** new `ak_bench/time_grid.py`, `tests/test_time_grid.py`; `ak_bench/results/csv/per_window.py`;
  `ak_bench/fetchers/aws/common/{periods,cloudwatch_logs}.py`; `tests/results/test_results.py`; the #912 spec's
  Per-time-window CSV; the bench skills naming `WindowGrid`.
- **Verify:** the full suite and lint as in iteration 8; the old and new slot maths give the same results on random
  inputs (only `step_part` of the load-start window changes).

## Iteration 13: Lambda's per-step fetchers read at the end of the run

- **Goal:** a Lambda run waits once (`after_all_steps_wait_s`), not 300 s after every step (#912's per-step
  `after_all_steps`, merged 2026-12-06).
- **Files:** `ak_bench/hosts/aws.py` (`after_step=[]`, the per-step fetchers in `after_all_steps`, same order; three since 2026-12-09: trace,
  `aws.lambda_invocations`, Lambda Insights);
  `ak_bench/run/commands.py` (one line per step in after-all-steps); `ak-bench.example.yaml`
  (`after_all_steps_wait_s` note: 300 s for Lambda); `tests/hosts/test_aws_hosts.py`;
  `tests/fetchers/aws/scaling/test_aws_scaling_cloudwatch_metric.py` (an old step read late has every minute);
  the deployment README (when the cloud data is read, log groups deleted by `finish`); the #786 / Scratches/25 Lambda
  slots.
- **Verify:** the full suite and lint as in iteration 8.

## Final verification

- `cd benchmark && uv run pytest -q && uv run ruff check . && uv run ruff format --check .`
- Iteration 10's acceptance list holds.
- Billed cost: `finish` printed `post-run needed: aws.cost_explorer`; `post-run` about a day later wrote `cost.<fetcher>.csv`
  and only the cost graph for the deployment; R7 recorded.
