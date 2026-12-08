# #959: Remove direct mode; queue mode is the only mode — Implementation Plan

Six iterations. Iterations 1 to 4 are the four PRs of the design's rollout, in that order. Iterations 5
and 6 are sweeps that close the work. Every iteration leaves `develop` green. Each PR adds to, or
updates, the one changelog fragment `changelog.d/959.breaking.md`.

**Before you start**

- Draft 02 (resume over SQS, blocker B3) must be merged before the release that ships iteration 2.
  Iterations can be built and merged before then.
- Iterations 3 and 4 do the handler decoupling draft 04 describes. If draft 04 lands first, skip
  what it already did.
- Rebase on #905, #989 and #924 as they merge (design.md, "Before this can start").

## Iteration 1: Examples and deployments move to the split

- **Goal:** no example, e2e app, `agent/` deployment or use case runs direct or as a single
  container, while the modules still have `queue_mode`.
- **Files:** the 20 deployments in spec.md, "Consumer changes"; delete
  `examples/aws-containerized/{openai-stream,openai-websocket}`;
  `docs/docs/examples/overview.md:118,120`; `.github/integration-test-config.yaml`;
  `.github/workflows/integration-test-weekly.yaml:371-377`.
- **Steps:**
  1. For each deployment: add `execution.queues` and a response store to `config.yaml`, add the
     agent runner entry point (and the response handler on Lambda), and set `queue_mode = true` in
     `deploy/main.tf` with the module's agent-runner settings.
  2. Wire each converted AWS example to the shared CI security groups, as
     `docs/specs/716-reuse-sg-in-integration-test-pipeline/` describes.
  3. Weekly workflow: pass the agent-runner and response-handler security groups to every
     `aws-serverless` job, and delete the "every other aws-serverless example is `queue_mode = false`"
     comment.
  4. Delete the two direct ECS examples and their mentions.
- **Verify:** each converted example's `*_test.py` passes locally on `in_memory`; a manual weekly
  run (`cloud: all`) is green; the weekly cleanup leaves no queue, Lambda or ECS service behind.

## Iteration 2: Remove `queue_mode` and `create_redis_cluster` from the modules

- **Goal:** spec.md section 12 done, the migration guide published.
- **Files:** the five modules and two submodules in spec.md section 12; every caller's `deploy/main.tf`
  (delete `queue_mode = true`, and `create_redis_cluster` on Azure and GCP);
  `docs/docs/deployment/migrate-to-queue-mode.md` (new); `docs/sidebars.js`.
- **Steps:**
  1. Apply the six rules of spec.md section 12 module by module, adding a `moved` block for every
     address that loses its `[0]`. The modules already require Terraform 1.9.5 or later, and
     `ak-aws/containerized/api_gateway.tf` already uses `moved`.
  2. Delete the lines from every caller in the same PR. CI plans the examples against the local
     modules.
  3. Write the migration guide whole, covering all four iterations, since they ship in one release.
     Its contents are in design.md section 7, plus the Helm replacement and the duplicate-run
     limitation (spec.md behavioural changes 10 and 12).
- **Verify:** `terraform validate` on each module; `terraform plan` of one existing queue-mode
  deployment per module shows no destroy (the `moved` blocks work); `grep -rn queue_mode ak-deployment examples e2e agent use-cases` is empty; weekly run green.

## Iteration 3: `PipelineClient` and the `RESTGateway` rename

- **Goal:** spec.md sections 2, 4, 7 (the `pipeline` exports) and 13 done; every caller uses
  `RESTGateway`. Nothing is deleted yet, apart from `RestHandler`.
- **Files:** `pipeline/client.py` (new), `pipeline/request_handler.py`, `pipeline/io_handler.py` →
  `pipeline/rest_gateway.py`, `pipeline/__init__.py`, `api/a2a/a2a.py`, `api/mcp/akmcp.py`,
  `deployment/gcp/akcloudrun.py`, `deployment/aws/containerized/core/api/websocket_api.py`
  (the import only); the Helm chart; the three `app_io_handler.py` examples; every Python file that
  names `IOHandler` or `RESTAPI.run` in `examples/`, `e2e/`, `agent/`, `use-cases/`; the tests that
  name `IOHandler` or `RestHandler`.
- **Steps:**
  1. Create `PipelineClient` by moving the methods in spec.md section 2 out of `RestHandler`, which
     now extends it. Point A2A and MCP at `PipelineClient`.
  2. Move `RestHandler`'s remaining HTTP code into `RequestHandler` (spec.md section 3) and delete
     `RestHandler`. Until iteration 4, `RequestHandler` extends `PipelineClient` and
     `AgentRESTRequestHandler`, which still supplies the paths and `list_agents`.
  3. Rename `IOHandler` to `RESTGateway` (spec.md section 4) and update the exports.
  4. Port every caller: `RESTAPI.run()` → `RESTGateway.run()`, plus the three handler-passing apps in
     spec.md's table. `RESTAPI.run` still exists here, so nothing breaks mid-PR.
  5. Rename the Helm values key, templates and names, and add the `fail` check (spec.md section 13).
  6. Rename the three `app_io_handler.py` files and what names them.
- **Verify:** `uv run pytest`; the new `tests/test_pipeline_client.py`; `chart-test.yaml` (lint and
  kind smoke); `grep -rn "IOHandler\|RestHandler\|io_handler\|ioHandler" --exclude-dir=versioned_docs --exclude-dir=specs --exclude-dir=blog .`
  matches only docs, skills and the changelog.

## Iteration 4: Delete the direct path

- **Goal:** spec.md sections 1, 3 (the `AgentRESTRequestHandler` half), 5, 6, 8, 9, 10 and 11 done.
- **Files:** `api/handler.py`, `api/http.py`, `api/__init__.py`, `pipeline/request_handler.py`,
  `integration/agui/{handler.py (deleted),queue_handler.py,__init__.py}`, `agentkernel/agui.py`,
  `integration/thread/{thread_chat.py,__init__.py}`, `agentkernel/thread.py`, `core/chat_service.py`,
  `core/util/removed.py` (new), the Lambda routers, `websocket_api.py`,
  `deployment/common/` (deleted), `deployment/aws/core/response_store/` (deleted), and the comments
  spec.md names.
- **Steps:**
  1. Lift `AgentRESTRequestHandler`'s paths, `list_agents` and `_reject_user_id_form` into
     `RequestHandler`, then delete `AgentRESTRequestHandler`.
  2. Fold the AG-UI handler (spec.md section 6) and delete `AgentThreadRequestHandler`.
  3. Delete `RESTAPI.run` and the three methods that go with it, and make `build_app` require handlers.
  4. Delete the Lambda and ECS direct handlers and add the three startup checks (spec.md section 10).
  5. Delete the `ChatService` members in spec.md section 9 and drop `rest_api_mode`.
  6. Delete the two shim packages and move their four test files to the pipeline paths.
  7. Delete `requires_pipeline` from `RESTRequestHandler` and the four handlers that set it, and its
     early return in `LambdaWebhookGuard._check_transport` (spec.md section 5).
  8. Add `RemovedNames` and wire it into the six packages (spec.md section 8).
- **Verify:** `uv run pytest`; the first acceptance grep in design.md ("Done when") returns only
  `AWSWebsocketAPI.get_default_handlers`.

## Iteration 5: Tests

- **Goal:** spec.md's Testing section is complete, and nothing direct-only is left in `ak-py/tests`.
- **Files:** the files in spec.md's "New", "Renamed and moved" and "Deleted" tables. Most changes land
  with iterations 3 and 4; this iteration checks the list end to end.
- **Steps:**
  1. Before deleting each direct chat-route test class in `test_api_http.py`, confirm its twin in
     `test_pipeline_request_handler.py`, and add any that is missing.
  2. Port every async-only `ChatService` case whose rule the sync path does not already cover.
  3. Add `tests/test_removed_names.py` and the Lambda and ECS startup-check cases.
- **Verify:** `cd ak-py && uv run pytest`; `make lint-check-all`; the nightly and weekly integration
  runs green on AWS, Azure and GCP; `chart-test.yaml` green.

## Iteration 6: Sync docs, skills and changelog

- **Goal:** no doc or skill describes direct mode, `queue_mode`, `RESTAPI.run`, `IOHandler` or
  `ioHandler` as current. Run `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch`
  before merge to confirm.
- **Docs** (34 pages in `docs/docs` match; find them with
  `grep -rlE "RESTAPI\.run|IOHandler|io_handler|ioHandler|queue_mode|direct mode|AgentRESTRequestHandler|AgentThreadRequestHandler|AGUIRequestHandler|RestHandler" docs/docs`):
  - `deployment/aws-serverless.md`, `aws-containerized.md`, `azure-containerized.md`,
    `gcp-serverless.md`, `gcp-containerized.md`, `overview.md`: no direct mode, no `queue_mode`, a link
    to the migration guide.
  - `advanced/queue-mode-guide.md`, `scheduling.md`, `secrets.md`, `threads.md`,
    `identity-and-access.md`; `api/rest-api.md`, `a2a-server.md`, `mcp-server.md`; `integrations/*.md`;
    `agent-skills.md`.
  - READMEs: `README.md`, `ak-py/README.md`, `ak-deployment/ak-k8s/README.md`, and the AWS, Azure and
    GCP module READMEs (with `ak-gcp/*/run.md` and the `common` READMEs for `create_redis_cluster`).
  - Versioned docs (0.9.x): a deprecation note only. Blog: an editor's note on
    `docs/blog/2026-08-17-aws-queue-mode-scalability.md:36` only. `docs/specs/`: untouched.
- **Dev skills** (`.agents/skills/`):
  - `ak-dev-architecture`: drop the "`RESTAPI.run` delegation rule" and the activation rule (Queue
    Execution Pipeline, rule 1); add `PipelineClient`; rename `IOHandler`; move the `ThreadRunner`
    import to `agentkernel.pipeline`; drop "direct mode" from the ECS tables and the
    `AgentThreadRequestHandler` / `AGUIRequestHandler` entries; reword the chat-layering diagram.
  - `ak-dev-testing-conventions`: the renamed and deleted test files.
  - `ak-dev-architecture` also drops every `requires_pipeline` mention (`SKILL.md:432`, `:521`, `:658`,
    `:695`, `:1781`).
  - `ak-dev-new-messaging-integration`: the "Adapters must be mounted inside the pipeline" rule
    (`SKILL.md:37`) loses its `requires_pipeline` sentence.
  - `ak-dev-new-messaging-integration` and `ak-dev-new-queue-transport`: `IOHandler` → `RESTGateway`,
    and no `RESTAPI.run`.
- **Bundled skills** (`ak-py/src/agentkernel/skills/`): `ak-cloud-deploy` (`SKILL.md` and
  `evals/evals.json`), `ak-add-integration`, `ak-add-capabilities`, `ak-build`, `ak-init` (each
  `SKILL.md`, and `evals/evals.json` where it has one).
- **Changelog:** `changelog.d/959.breaking.md` names the removed classes and module paths, the
  removed Terraform variables, the Helm key and Service rename, the new startup checks, and the
  duplicate-run limitation, and it links the migration guide. Write it with
  `ak-dev-sync-changelog-from-branch`.
- **Verify:** the second, third and fifth acceptance greps in design.md ("Done when") return only the
  changelog and the migration guide; the docs site builds with no broken links.
