# #915: AWS ECS benchmark host (`ecs`, WebSocket), implementation plan

- **Issues:** #915
- **Follows:** `design.md` and `spec.md`
- **Readers:** the agent that implements it, then a maintainer tracking progress.

Everything is in one PR. The ECS folder uses the in-repo module by local path and requires `--build-ak-local`, as the
Lambda folder does (DD3), so the real run is done before merge. Each code iteration leaves
`cd benchmark && uv run pytest -q` passing. New tests land with the code they test; the Tests iteration fills the gaps.

Order: 1 and 2 depend on nothing. Then 3 → 4 → 5 → 6, because the host binds the fetchers. 7 can be done at any point
before 8. 8 needs 1-7. 9 runs about a day after 8's `finish`; 10 and 11 can go on meanwhile, and 12 comes last.

## Progress

- [x] Iteration 1: Module `propagate_tags`
- [x] Iteration 2: Harness changes (`TIER_ORDER`, `max_cooldown_s`)
- [x] Iteration 3: `aws.ecs_api` fetcher
- [x] Iteration 4: `aws.ecs_container_insights` fetcher
- [x] Iteration 5: Spare fetchers (written, not bound)
- [x] Iteration 6: `ecs` host and registry
- [x] Iteration 7: Deployment folder `aws/ecs/websocket/`
- [ ] Iteration 8: Acceptance run (by hand)
- [ ] Iteration 9: Billed cost (a day after 8)
- [ ] Iteration 10: Record the first-run answers
- [ ] Iteration 11: Tests
- [ ] Iteration 12: Sync docs, skills and changelog

## Iteration 1: Module `propagate_tags`

- **Goal:** both ECS services of the containerized module copy their tags onto their tasks.
- **Files:** `ak-deployment/ak-aws/containerized/modules/agent-runner/main.tf`,
  `ak-deployment/ak-aws/containerized/modules/rest-service/main.tf`, the module's `README.md`,
  `changelog.d/915.changed.md`.
- **Steps:**
  1. `propagate_tags = "SERVICE"` with its one-line comment in both services: after `launch_type` in the agent runner,
     after `security_group_ids` in the REST service (spec: Module change).
  2. The README line and the changelog fragment (spec: Module change).
- **Closes:** none (D2 is checked on the real run, iteration 8).
- **Verify:** in `ak-deployment/ak-aws/containerized/`, `TF_DATA_DIR=$(mktemp -d) terraform init -backend=false &&
  terraform validate`; `git diff --stat ak-deployment/` shows only the two `main.tf` files and the README.

## Iteration 2: Harness changes (`TIER_ORDER`, `max_cooldown_s`)

- **Goal:** `rest_service` panels are drawn first; `step_run.max_cooldown_s` defaults to 1800.
- **Files:** `benchmark/ak_bench/results/graphs/step_graphs.py`, `benchmark/ak_bench/config.py`,
  `benchmark/README.md` (`:59`, `:168`), `benchmark/ak-bench.example.yaml` (`:9`), `tests/results/test_plots.py`,
  `tests/test_config.py`.
- **Steps:**
  1. `TIER_ORDER` starts with `rest_service` (spec: Consumer changes).
  2. `max_cooldown_s: float = 1800`, and the three doc lines that name 2700 (spec: Consumer changes).
  3. `test_plots.py:196-200` and `test_config.py:136-137` (spec: Testing, changed tests).
  4. No changelog fragment: `ak-bench` is unreleased (spec: Consumer changes).
- **Closes:** none.
- **Verify:** `cd benchmark && uv run pytest -q tests/results/test_plots.py tests/test_config.py`;
  `grep -rn 2700 benchmark/README.md benchmark/ak-bench.example.yaml benchmark/ak_bench benchmark/tests` finds only
  the `host_settings.lambda` example value (`ak-bench.example.yaml:31`).

## Iteration 3: `aws.ecs_api` fetcher

- **Goal:** `EcsApiScalingInfoFetcher` gives `desired` / `running` per tier from one `DescribeServices` per cluster.
- **Files:** new `benchmark/ak_bench/fetchers/aws/scaling/ecs_api.py`; new
  `tests/fetchers/aws/scaling/test_aws_scaling_ecs_api.py`.
- **Steps:**
  1. The class and `fetch` steps 1-4: grouping by cluster, the 10-service `ValueError`, `failures`, not `ACTIVE`
     and "not returned" raise, samples at `end` (spec: `EcsApiScalingInfoFetcher`, SD4).
  2. The test file's row of the spec's Testing table.
- **Closes:** none.
- **Verify:** `cd benchmark && uv run pytest -q tests/fetchers/aws/scaling/test_aws_scaling_ecs_api.py`.

## Iteration 4: `aws.ecs_container_insights` fetcher

- **Goal:** per-task `cpu_pct` / `mem_pct` / `mem_mb` per minute from the Container Insights performance log group.
- **Files:** new `benchmark/ak_bench/fetchers/aws/resources/ecs_container_insights.py`; new
  `tests/fetchers/aws/resources/test_aws_resources_ecs_container_insights.py`.
- **Steps:**
  1. The class constants, the query, `LogsInsights` to `end + WRITE_DELAY_S`, the `Timestamp` range check in Python,
     the maths and the `ResourceNotFoundException` left uncaught (spec: `EcsContainerInsightsResourceFetcher`, SD6).
  2. The test file's row of the spec's Testing table.
- **Closes:** D7.
- **Verify:** `cd benchmark && uv run pytest -q tests/fetchers/aws/resources/test_aws_resources_ecs_container_insights.py`.

## Iteration 5: Spare fetchers (written, not bound)

- **Goal:** `aws.ecs_scaling_activities` and the generic `CloudWatchMetricResourceFetcher` work and are tested.
- **Files:** new `benchmark/ak_bench/fetchers/aws/scaling/ecs_scaling_activities.py`,
  `benchmark/ak_bench/fetchers/aws/resources/cloudwatch_metric.py`; new
  `tests/fetchers/aws/scaling/test_aws_scaling_ecs_scaling_activities.py`,
  `tests/fetchers/aws/resources/test_aws_resources_cloudwatch_metric.py`.
- **Steps:**
  1. `EcsScalingActivitiesScalingInfoFetcher`: paging, the `StartTime` range, the `DESIRED` regex, the
     `ScalingInfo.errors` entry (spec: `EcsScalingActivitiesScalingInfoFetcher`).
  2. `CloudWatchMetricResourceFetcher`: `DelayedPeriods` window, one `MetricData.get`, period-end `ts`, `_now()` hook
     (spec: `CloudWatchMetricResourceFetcher`, SD8).
  3. The two test files' rows of the spec's Testing table.
- **Closes:** none.
- **Verify:** `cd benchmark && uv run pytest -q tests/fetchers/aws/scaling tests/fetchers/aws/resources`.

## Iteration 6: `ecs` host and registry

- **Goal:** `HostRegistry.get("ecs")` returns a host whose lists pass `validate()`.
- **Files:** `benchmark/ak_bench/hosts/aws.py`, `benchmark/ak_bench/hosts/registry.py` (`:9`),
  `benchmark/README.md` (`:8`), `benchmark/ak-bench.example.yaml`, `tests/hosts/test_aws_hosts.py`,
  `tests/test_registries.py`, `tests/test_config.py`.
- **Steps:**
  1. `ecs_api`, `container_insights`, the "written, not bound" comment and `HOSTS["ecs"]`, sharing `sqs`, `traces` and
     `cost` with `lambda` (spec: `ecs` host).
  2. The registry docstring and the `README.md:8` note lose "ecs comes with #915" (spec: `ecs` host).
  3. `ak-bench.example.yaml`: `fetchers.aws.ecs_api.poll_interval_s: 1` and `host_settings.ecs: {}` (spec: Consumer
     changes).
  4. `test_aws_hosts.py` (`ECS_LISTS` and the four test changes), `test_registries.py` (the three tests that name the
     built-ins) and `test_config.py` (the example's fetcher keys against every built-in host) (spec: Testing, changed tests).
- **Closes:** D6.
- **Verify:** `cd benchmark && uv run pytest -q tests/hosts tests/test_registries.py tests/test_config.py`
  (`test_config.py` loads the example file).

## Iteration 7: Deployment folder `aws/ecs/websocket/`

- **Goal:** `deploy.sh` / `destroy.sh` follow the script contract; the Terraform validates against the in-repo module.
- **Files:** new folder `benchmark/app/deploy/aws/ecs/websocket/` (`terraform_env.sh`, `deploy.sh`, `destroy.sh`,
  `providers.tf`, `variables.tf`, `main.tf`, `outputs.tf`, `terraform.tfvars`, `Dockerfile.rest_service`,
  `Dockerfile.agent_runner`, `rest_service.py`, `agent_runner.py`, `README.md`); `benchmark/app/pyproject.toml`
  (`rest_service` extra), `benchmark/app/uv.lock`; new `tests/deploy/test_ecs_terraform_env.py`.
- **Steps:**
  1. `terraform.tfvars`, then `terraform_env.sh` with the hashed prefix (it reads `region` from the tfvars) (spec:
     Inputs, SD1), and its test (spec: Testing, SD3).
  2. The two entry files and Dockerfiles; the `rest_service` extra and `uv lock` (spec: Images and entry files).
  3. `providers.tf`, `variables.tf` (with the prefix and delay validations), `main.tf` with the local module source,
     `outputs.tf` (spec: Terraform, SD5).
  4. `deploy.sh` steps 1-8, with the `--build-ak-local` guard, and `destroy.sh` steps 1-6 (spec: `deploy.sh`,
     `destroy.sh`, SD2).
  5. The folder `README.md`, the tree in `benchmark/app/deploy/README.md`, and the `ecs` folder path in the status note
     of `benchmark/README.md:8` turned into a link to that `README.md` (spec: Folder `README.md`).
  6. `.terraform.lock.hcl` for the three platforms (spec: Working files).
- **Closes:** none (the folder is proved on the real run, iteration 8).
- **Verify:** `cd benchmark && uv run pytest -q tests/deploy`; `bash -n deploy.sh && bash -n destroy.sh &&
  bash -n terraform_env.sh`; in the folder, `TF_DATA_DIR=$(mktemp -d) terraform init -backend=false && terraform
  validate`; `AK_BENCH_BUILD_AK_LOCAL=false ./deploy.sh` (with the other `AK_BENCH_*` set) exits 1 with the guard's
  message before building anything.

## Iteration 8: Acceptance run (by hand)

- **Goal:** D1-D5 hold on real AWS.
- **Steps:**
  1. Activate `ak-bench-run-id` as a cost allocation tag if not yet.
  2. Mock-agent run with `after_all_steps_wait_s: 300`, command by command (`ak-bench run` calls `finish` itself, so
     it leaves no time for step 3): `ak-bench deploy --host ecs --mode websocket
     --build-ak-local`, `step` steady and burst,
     `after-all-steps`, `plot`.
  3. Before `finish`, the by-hand checks of the spec's Done map for D1-D4 (tags on a running task of each service,
     no secret in the task definitions, the runner's scalable target).
  4. The step's CSVs and the cool-down lines in the run log (Done map D5, D6).
  5. `ak-bench finish --deployment <id>`; then nothing is tagged with the deployment id, and the Container Insights
     log group is still gone a few minutes after `destroy.sh` (design: Check on the first runs).
  6. R1 (in step 3, before `finish`): call `aws.ecs_scaling_activities`' `fetch()` once by hand on the deployment,
     and read each activity's `StatusCode` and `StatusMessage` (design: R1).
     R5, R6, R7, R9: read and note per the design's "Check on the first runs".
- **Closes:** D1, D2, D3, D4, D5.
- **Verify:** the results folder has the four ECS CSVs per step and the graphs; the R notes are written down for 10.

## Iteration 9: Billed cost (a day after 8)

- **Goal:** `post-run` writes the billed cost of the ECS deployment.
- **Steps:**
  1. `ak-bench post-run --deployment <id>` about a day after `finish`.
  2. Check `cost.aws.cost_explorer.csv` has an `Amazon Elastic Container Service` row (Fargate tagged through DD4).
- **Closes:** D10.
- **Verify:** the CSV and `graphs/cost-by-service.png` exist; the ECS row is non-zero.

## Iteration 10: Record the first-run answers

- **Goal:** the R answers and any setting they change are in the code and both design folders.
- **Files:** `docs/specs/786-benchmark-system/design.md` ("Check on the first runs"),
  `Scratches/25.Benchmarking-Design/` (the matching docs, both artifacts), and, only if an answer needs it,
  `ak_bench/fetchers/aws/resources/ecs_container_insights.py` (`TIMESTAMP_TO_END_S`), `ak_bench/hosts/aws.py`
  (swap in `aws.ecs_service_metrics` if R5 fails), `host_settings.ecs.max_cooldown_s` (if R6 fails), with their tests.
- **Steps:**
  1. Write the R1, R5, R6, R7 and R9 answers and the teardown result in both folders.
  2. Apply what they change, with the matching test updates.
  3. A changelog fragment only if a user-visible default changed.
- **Closes:** D9.
- **Verify:** `cd benchmark && uv run pytest -q && uv run ruff check . && uv run ruff format --check .`;
  `make lint-check-all`.
## Iteration 11: Tests

- **Goal:** every row of the spec's Testing table and every changed test exists and passes; lint is clean.
- **Files:** any test file from iterations 2-7 and 10 still missing a row.
- **Steps:**
  1. Walk the spec's Testing table and "Changed tests" list, and add what's missing.
  2. Test file names are unique across `tests/`, and no new test folder (`tests/deploy/` included) gets an `__init__.py`.
- **Closes:** D8.
- **Verify:** `cd benchmark && uv run pytest -q && uv run ruff check . && uv run ruff format --check .`; from the repo
  root, `make lint-check-all`.

## Iteration 12: Sync docs, skills and changelog

Every change to a benchmark doc is also made in #786 `design.md` and `Scratches/25.Benchmarking-Design/`, in the same
turn. The #915 decisions are already in both (`implementation/code-layout.md:188-193,552`).

- **Docs:**
  - `benchmark/README.md`: the `ecs` host; caller IAM `ecs:DescribeServices`, `ecs:DescribeTaskDefinition`,
    `application-autoscaling:DescribeScalingActivities`; "ECS scale-in takes about 15-25 min";
    `after_all_steps_wait_s ≥ 300` for ECS; `--build-ak-local` required for ECS too (spec: Consumer changes,
    Behavioural change 1). `:8`, `:59` and `:168` were done in 2 and 6.
  - `benchmark/app/README.md`: the ECS entry files and the `rest_service` extra.
  - Docs website: no `ak-bench` page (`grep -rl ak-bench docs/src docs/docs` is empty), so no change.
- **Dev skills:**
  - `.agents/skills/ak-dev-bench-new-host/SKILL.md`: `ecs` as the second reference host, `aws/ecs/websocket/` as its
    folder.
  - `.agents/skills/ak-dev-bench-new-fetcher/SKILL.md:22-23`, `:154`: `CloudWatchMetricResourceFetcher` beside
    `CloudWatchMetricScalingInfoFetcher`.
  - `ak-dev-bench-architecture`: check it; it's a generic code map, expected no change. Bundled skills under
    `ak-py/src/agentkernel/skills/` don't mention `ak-bench`: no change.
- **Changelog:** `changelog.d/915.changed.md` (the module, iteration 1, Behavioural change 4) and new
  `changelog.d/915.added.md` (the `ecs` host, Behavioural change 1). Behavioural changes 2, 3 and 5 need none:
  `ak-bench` is unreleased (`changelog.d/912.added.md` is pending), so no user has the old behaviour. No migration
  note.
- Run `ak-dev-sync-docs-from-branch`, `ak-dev-sync-skills-from-branch` and `ak-dev-sync-changelog-from-branch` to
  confirm.
- **Closes:** Standard items.
- **Verify:** the three sync skills report nothing missing; `cd benchmark && uv run pytest -q`; `make lint-check-all`.
