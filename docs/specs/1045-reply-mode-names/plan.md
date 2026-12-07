# #1045: One name per reply mode — Implementation Plan

Six iterations. The Python half cannot be split further than iterations 1 and 2: the enum, its
readers and the test constructions that name the old values all stop compiling together, so they
land together and the suite is green at the end of every iteration.

Section references are to [spec.md](spec.md).

## Iteration 1: the config contract and every reader

- **Goal:** the six names are the only ones `AKConfig` accepts; every src reader and every existing
  test runs on them. Suite green.
- **Files:**
  - `core/model.py` (§1), `core/config.py` (§2)
  - `pipeline/{io_handler,agent_runner,request_handler}.py`, `pipeline/ws/gateway.py`,
    `deployment/gcp/akcloudrun.py`,
    `deployment/aws/serverless/core/router/rest_lambda.py`,
    `deployment/aws/serverless/core/webhook_host.py` (§3)
  - the 26 test files listed in spec.md's Testing section
- **Steps:**
  1. `ExecutionMode` members and docstring; delete `ReplyMessageType` (§1).
  2. `_ExecutionConfig`: the two class constants, the one `before` validator, the mode-set
     properties; delete `_check_message_type`, `_reject_legacy_stream`, `resolved_message_type`,
     `STREAM_MIGRATION_MESSAGE`, and the `message_type` field (§2).
  3. The seven src readers, per the §3 table. `webhook_host.py` is the only shape change: two
     checks become one allowed-names list.
  4. Sweep the 45 `_ExecutionConfig(...)` constructions using §Testing's collapse table; drop every
     `AK_EXECUTION__MESSAGE_TYPE` monkeypatch; flatten the three `(mode, message_type)`
     parametrizations.
  5. Delete the assertions that name what no longer exists — `_REJECTED_PAIRS`,
     `test_resolved_message_type_default`, the `STREAM_MIGRATION_MESSAGE` cases. New coverage is
     iteration 2's job, so this step only removes.
- **Verify:** `cd ak-py && uv run pytest` green; `uv run mypy src/` no new errors.

## Iteration 2: the migration errors

- **Goal:** every removed spelling is pinned to the message that names its replacement.
- **Files:** `tests/test_config.py` (`TestExecutionMode`), `tests/test_lambda_router.py`,
  `tests/test_lambda_webhook_host.py`
- **Steps:**
  1. One case per `REMOVED_MODES` entry, from YAML **and** from `AK_EXECUTION__MODE`.
  2. `message_type` from YAML and `AK_EXECUTION__MESSAGE_TYPE` from env, both raising
     `MESSAGE_TYPE_REMOVED_MESSAGE`. **The env case is the load-bearing one** — the whole removal
     rests on a `before` validator seeing a field the model no longer declares.
  3. A typo'd mode raising pydantic's own enum error listing the six names.
  4. The three booleans parametrized over the six names.
  5. The Lambda router and webhook guard refusing `rest_streaming` under the new names.
- **Verify:** `uv run pytest tests/test_config.py tests/test_lambda_router.py tests/test_lambda_webhook_host.py`

## Iteration 3: Terraform

- **Goal:** every old name fails at `terraform plan`, and the mode reaches the container on ECS.
- **Files:** `ak-aws/{containerized,serverless}/{variables,state}.tf`,
  `ak-aws/containerized/{rest_service,queue_mode}.tf`,
  `ak-aws/containerized/modules/{rest-service,agent-runner}/{variables,main}.tf`,
  `ak-gcp/{containerized,serverless}/{variables,state,queue_mode}.tf`
- **Steps:**
  1. Per-stack `execution_mode` allowed lists and their migration `error_message`s (§5).
  2. Delete the `message_type` variable and every `AK_EXECUTION__MESSAGE_TYPE` injection.
  3. **Move `AK_EXECUTION__MODE` out of the WebSocket-only branches on ECS** (§5) — without this
     the new name is validated and then discarded in REST modes.
  4. Rekey the seven expressions in §5's table.
- **Verify:** `terraform validate` in each of the four root modules; a `plan` with
  `execution_mode = "rest_sync"` fails naming `rest` / `rest_streaming`, and one with
  `execution_mode = "rest_streaming"` fails on `ak-aws/serverless` and passes on
  `ak-aws/containerized`.

## Iteration 4: Helm and the chart CI job

- **Goal:** `helm template` refuses an old name and any `messageType`.
- **Files:** `ak-k8s/chart/templates/_helpers.tpl`, `ak-k8s/chart/templates/configmap-env.yaml`,
  `ak-k8s/chart/values.yaml`, `.github/workflows/chart-test.yaml`
- **Steps:**
  1. `agent-kernel.executionValidate`, included from `configmap-env.yaml:1` beside the secret-store
     helper (§6). `hasKey`, not `with` — `messageType: null` must fail too.
  2. Drop the `AK_EXECUTION__MESSAGE_TYPE` block; `values.yaml` to `mode: rest` with the six names
     in its comment.
  3. `chart-test.yaml:78-83`: render `execution.mode=websocket_streaming` and assert
     `AK_EXECUTION__MODE`. **Without this the chart job fails on the first run.**
- **Verify:** `helm template smoke ak-deployment/ak-k8s/chart --set execution.mode=websocket_streaming`
  renders; `--set execution.mode=async` and `--set execution.messageType=delta` each fail with the
  replacement named; `ct lint --config ak-deployment/ak-k8s/ci/ct.yaml`.

## Iteration 5: examples

- **Goal:** every example runs on the new names.
- **Files:** the 42 example `config.yaml` with an `execution` block (11 of them setting
  `message_type`), the 21 example `main.tf` setting `execution_mode` or `message_type`,
  `examples/k8s/*/values*.yaml`
- **Steps:**
  1. `config.yaml`: collapse each pair to one `mode`, and rewrite the comments that explain the two
     settings (`openai-sse-queue-mode`, `openai-websocket` and `openai-stream` each narrate the
     pair in prose).
  2. `main.tf`: `execution_mode` to the new name, delete `message_type`.
- **Verify:** `make lint-check-all`; `terraform validate` in a changed `deploy/` of each cloud.
  CI's `scripts/deploy/inject_dependencies.py` rewrites each `yaalalabs/ak-*` source to the
  branch's `ak-deployment/` path, so integration tests exercise iteration 3's modules rather than
  the published `0.10.2` ones.

## Iteration 6: docs, skills and changelog

- **Goal:** nothing left teaching the old names, and the change is announced.
- **Dev skills** (`.agents/skills/`):
  - `ak-dev-architecture/SKILL.md` — the AKConfig section's "**`execution` mode and message type**
    (#641)" bullet describes the pair, the four modes and `_check_message_type`.
  - `ak-dev-testing-conventions/SKILL.md` — the "Never hand-build the `execution` block" guidance
    names `resolved_message_type` and its example builds `_ExecutionConfig(mode=ASYNC,
    message_type="delta")`; the `test_config.py` row names the matrix.
- **Bundled skills** (ship inside the wheel — an agent reads these and then writes a user's config):
  - `skills/ak-cloud-deploy/SKILL.md` lines 7, 47-50, 78, 485-705, 817
  - `skills/ak-add-integration/SKILL.md:70`
- **Docs** (`docs/docs/`, ~35 pages naming `execution.mode` or `execution_mode`): the deployment
  pages, `api/rest-api.md`, `architecture/execution-flow.md`, `advanced/queue-mode-guide.md`, plus
  `ak-deployment/ak-k8s/README.md:102,198-218` and `examples/k8s/openai-queue-mode/README.md`.
  Add the old-pair → new-name migration table and the upgrade order: **package and module version
  together**, since a user's `main.tf` on the published `0.10.2` module rejects the new names.
  `docs/versioned_docs/version-0.10.1/` is **not** touched — it is a frozen release snapshot.
- **Changelog:** `changelog.d/1045.breaking.md`, written for users: the six names, the removal of
  `message_type`, and that every old spelling fails at load naming its replacement. Written with
  `ak-dev-sync-changelog-from-branch`; the `!` commit subject is required alongside it.
- **Verify:** `uv run python scripts/changelog_fragments.py` passes; run
  `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` before merge;
  `grep -rn "rest_sync\|rest_async\|message_type" docs/docs examples .agents ak-py/src/agentkernel/skills`
  returns nothing but deliberate migration references.
