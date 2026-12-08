# #954: Pluggable cost management through an LLM gateway — Implementation Plan

Builds [spec.md](spec.md) in five tasks, epic #969 and tasks #970–#974. Each task is one PR, merged in order, and each
iteration is one commit with its own tests. Every PR keeps `develop` green and changes nothing without a `cost` block,
except iteration 1.4: every run then publishes a request id, and a queued run's body carries it (spec.md behavioural
changes 4 and 5). Both are internal.

- **Tasks 1–3** only add code: a `cost` block is parsed, but nothing runs.
- **Task 4** turns the feature on.
- **Task 5** ships the deployment, examples, docs and skills.
- **Tasks 2 and 3** can run in parallel once task 1 has landed.

## Task 1 (#970): foundation and core changes

### Iteration 1.1: Verification run

- **Goal:** every **[verify]** in spec.md is settled before code depends on it.
- **Files:** `research/gateway-verification.md` (new), `spec.md`.
- **Steps:**
  1. Start LiteLLM Proxy (with Postgres) and Agentgateway v1.8.1 standalone (`storage.mode: hybrid`, SQLite) in Docker.
  2. On LiteLLM:
     - `extra_headers` and `metadata` reach the proxy for the `litellm_proxy/` provider
     - `session_id` lands under both values of `missing_session_id`
     - `/user/new` with `auto_create_key: false`, then `/key/generate` with a custom `key`, makes a key the model
       endpoint accepts
     - re-sending the same value, in sequence and concurrently, answers an error that `/key/info?key=` resolves to
       `active` for that user
  3. On Agentgateway:
     - `budgets` inside the REST `value` is accepted
     - what a collection upsert matches on
     - how long a new key takes to apply
     - the 429 refusal body
     - `/api/logs/search` returning `agentgateway.session` and `ak.request_id` with the documented operator mapping
     - whether the copy of the admin API served with the UI sits behind its login
  4. Record what was sent and received, then update spec.md. A finding that contradicts spec.md goes back through design
     review before any later iteration: key provisioning (2.2, 2.3, 3.3) depends on it.
- **Verify:** no **[verify]** marker is left in spec.md, except the binding seams (iterations 4.4 and 4.5).

### Iteration 1.2: Config

- **Goal:** `AKConfig.cost` parses and validates. Nothing reads it.
- **Files:** `ak-py/pyproject.toml` (`cost` extra), `uv.lock`, `core/config.py`.
- **Steps:**
  1. Add the `cost` extra: `httpx`, `litellm` and `cryptography`, at the existing bounds.
  2. Add `_CostConfig` and its models, and `AKConfig.cost` (spec.md, Config changes).
  3. Add `SECTION` / `TTL_REASON` on `_CredentialStoreBackendConfig`, with the cost subclasses setting them.
- **Verify:** `uv run pytest tests/test_cost_config.py tests/test_config.py tests/test_identity_credentials.py`;
  `make lock-bounds-check`.

### Iteration 1.3: Package skeleton, models, attribution

- **Goal:** `agentkernel.cost` imports without optional SDKs; the models and the user-id rule exist.
- **Files:** `cost/__init__.py`, `cost/errors.py`, `cost/model.py`, `cost/attribution.py`.
- **Steps:**
  1. Lazy exports (PEP 562).
  2. The errors.
  3. The models (spec.md, Models), including `KeyRecord.to_plaintext` / `from_plaintext` and
     `UsageReport.from_rows`.
  4. `AttributionResolver` (spec.md, Attribution).
- **Verify:** `uv run pytest tests/test_cost_models.py tests/test_cost_attribution.py`.

### Iteration 1.4: Request id on the run

- **Goal:** every run publishes `ak.request_id`.
- **Files:** `core/base.py`, `core/runtime.py`, `core/service.py`, `core/chat_service.py`, `pipeline/agent_runner.py`.
- **Steps:** follow spec.md, Request id on the run (core).
- **Verify:** `uv run pytest tests/test_runtime.py tests/test_session_identity.py tests/test_chat_service_core.py
  tests/test_pipeline_agent_runner.py`.

### Iteration 1.5: `GatewayError` and the error seam

- **Goal:** a `GatewayError` reaches every surface with its status and message, and a `GatewayAdminError` as 500
  `Internal server error`. Nothing raises either yet.
- **Files:**
  - `core/util/error_util.py`, `core/chat_service.py`
  - `api/handler.py`
  - `integration/thread/thread_chat.py`, `integration/agui/handler.py`
- **Steps:** follow spec.md, GatewayError and the error seam (core).
- **Verify:** `uv run pytest tests/test_cost_errors.py tests/test_error_util.py tests/test_chat_service_streaming.py
  tests/test_thread_integration.py tests/test_agui_handler.py`.

## Task 2 (#971): LLM gateways

### Iteration 2.1: Gateway contract

- **Goal:** the ABC every gateway subclasses, and the suite that checks it.
- **Files:** `cost/gateway/base.py`, `cost/gateway/__init__.py`, `cost/testing.py`.
- **Steps:**
  1. Add `GatewayCapabilities` and the `LLMGateway` ABC.
  2. Add the admin `httpx.Client` and `_raise_for_status`.
  3. Add `LLMGatewayFactory` with its construction checks, and `LLMGatewayContract`.
  4. Exercise the suite with an in-test fake gateway.
- **Verify:** `uv run pytest tests/test_cost_gateway_base.py`.

### Iteration 2.2: LiteLLM

- **Goal:** `LiteLLMGateway` passes the contract.
- **Files:** `cost/gateway/litellm.py`.
- **Steps:** follow spec.md, LiteLLMGateway, over an `httpx.MockTransport` that replays the 1.105.7 shapes.
- **Verify:** `uv run pytest tests/test_cost_gateway_litellm.py`.

### Iteration 2.3: Agentgateway

- **Goal:** `AgentgatewayGateway` passes the contract.
- **Files:** `cost/gateway/agentgateway.py`.
- **Steps:** follow spec.md, AgentgatewayGateway, with the bodies recorded in iteration 1.1.
- **Verify:** `uv run pytest tests/test_cost_gateway_agentgateway.py`.

## Task 3 (#972): user keys, budgets and CostManager

### Iteration 3.1: Shared pieces

- **Goal:** the cipher and the DynamoDB driver serve the key store.
- **Files:** `identity/credential/store.py`, `core/util/driver/dynamodb.py`.
- **Steps:**
  1. Add `CredentialCipher.from_secret`, with `from_config` delegating to it.
  2. Add `DynamoDBDriver.put_if_absent`.
- **Verify:** `uv run pytest tests/test_identity_credentials.py tests/test_shared_drivers.py`.

### Iteration 3.2: Key store

- **Goal:** keys are kept encrypted, and only one key per user wins.
- **Files:** `cost/keys/store.py`, `in_memory.py`, `redis_like.py`, `redis.py`, `valkey.py`, `dynamodb.py`;
  `cost/testing.py`.
- **Steps:** follow spec.md, User keys (the store and its factory), and add `UserKeyStoreContract`.
- **Verify:** `uv run pytest tests/test_cost_key_store.py`.

### Iteration 3.3: Key manager

- **Goal:** get-or-create, with the store settling races before any gateway call.
- **Files:** `cost/keys/manager.py`.
- **Steps:** follow spec.md, User keys (`UserKeyManager`).
- **Verify:** `uv run pytest tests/test_cost_key_manager.py`.

### Iteration 3.4: Budget authorizer

- **Goal:** the implementer's rule decides budget changes.
- **Files:** `cost/budget.py`, `cost/testing.py`.
- **Steps:** follow spec.md, Budgets, and add `BudgetChangeAuthorizerContract`.
- **Verify:** `uv run pytest tests/test_cost_budget.py`.

### Iteration 3.5: CostManager

- **Goal:** one object owns the gateway, the keys and the authorizer, and serves usage and budget changes. Nothing builds
  it yet.
- **Files:** `cost/manager.py`.
- **Steps:** follow spec.md, Cost manager (`get` / `reset`, `usage`, `change_budget`).
- **Verify:** `uv run pytest tests/test_cost_manager.py`.

## Task 4 (#973): activate, gateway client, routes and framework bindings

### Iteration 4.1: Gateway client

- **Goal:** the one place a gateway call is made.
- **Files:** `cost/client.py`.
- **Steps:** follow spec.md, Gateway client: `call_kwargs` / `acall_kwargs`, `completion` / `acompletion`, error
  conversion with redaction, and the first-call 401 retry.
- **Verify:** `uv run pytest tests/test_cost_client.py`.

### Iteration 4.2: Activation and Agent Kernel's own calls

- **Goal:** with a `cost` block, the feature is on.
- **Files:**
  - `api/http.py`, `pipeline/agent_runner.py`, `pipeline/io_handler.py`
  - `core/multimodal/hooks.py`, `core/multimodal/tools.py`
  - `integration/thread/naming.py`, `integration/thread/recorder.py`
- **Steps:**
  1. Build `CostManager` in `RESTAPI.build_app`, `AgentRunner.run` and `IOHandler.run`.
  2. Route the multimodal and thread-naming calls through `GatewayLiteLLM` when cost is on.
- **Verify:** `uv run pytest tests/test_cost_manager.py tests/test_multimodal_tools.py tests/test_thread_manager.py
  tests/test_thread_integration.py`.

### Iteration 4.3: REST routes

- **Goal:** `PUT /api/v1/cost/budgets` and `GET /api/v1/cost/usage`.
- **Files:** `cost/handler.py`.
- **Steps:** follow spec.md, REST routes.
- **Verify:** `uv run pytest tests/test_cost_routes.py`.

### Iteration 4.4: Bindings for openai-agents, google-adk and MAF

- **Goal:** these frameworks' calls go through `GatewayLiteLLM`.
- **Files:** `framework/openai/cost.py`, `framework/adk/cost.py`, `framework/maf/cost.py`, and their `__init__` exports.
- **Steps:**
  1. Re-verify each seam at the `uv.lock` version, and update spec.md's binding table.
  2. Implement the binding.
  3. A framework whose seam cannot route the call per call gets no binding, and that is recorded.
- **Verify:** `uv run pytest tests/test_cost_bindings_openai.py tests/test_cost_bindings_adk.py
  tests/test_cost_bindings_maf.py`.

### Iteration 4.5: Bindings for smolagents, crewai and langchain/langgraph, and the remaining frameworks

- **Goal:** the remaining frameworks are covered or documented.
- **Files:** `framework/smolagents/cost.py`, `framework/crewai/cost.py`, `framework/langgraph/cost.py`,
  `ak-py/pyproject.toml` (`langchain-litellm` in the `langgraph` extra), `uv.lock`.
- **Steps:**
  1. Do as in 4.4 for these three.
  2. Record the Pydantic AI and Claude Agent SDK outcome (does a `run_options` `Authorization` header override the
     client's key?) in spec.md.
- **Verify:** `uv run pytest tests/test_cost_bindings_*.py`; `make lock-bounds-check`.

## Task 5 (#974): deployment, examples, docs and skills

### Iteration 5.1: AWS Terraform

- **Goal:** operators can provision the DynamoDB key store.
- **Files:** `ak-deployment/ak-aws/serverless/` and `ak-deployment/ak-aws/containerized/` (variables, the table,
  IAM, env vars, outputs, README).
- **Steps:**
  1. Add the `create_dynamodb_cost_key_table` flag, default `false`: partition key `user_key`, no TTL.
  2. Grant `GetItem`, `PutItem` (conditional) and `DeleteItem` on that table, to the tiers that run agents and serve the
     routes.
  3. Inject `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME`, following `create_dynamodb_thread_table`.
  4. The gateway's secrets go through the existing `ssm_enabled` grant.
- **Verify:** `terraform fmt -check` and `terraform validate` in both stacks; `terraform plan` with the flag on and off.

### Iteration 5.2: Examples

- **Goal:** a runnable example for each built-in gateway.
- **Files:** `examples/api/cost-litellm/`, `examples/api/cost-agentgateway/`.
- **Steps:**
  1. Docker Compose for the gateway.
  2. A `config.yaml` with a default budget and a sample `BudgetChangeAuthorizer`.
  3. An agent using a binding.
  4. An `app_test.py` covering a call, the usage route, a budget change by an admin and a refused change, and a tiny
     budget exceeded, with the gateway's error preserved.
- **Verify:** each example's `app_test.py` passes against its Compose stack.

### Iteration 5.3: Tests

- **Goal:** live coverage, and the full suite green.
- **Files:** `tests/test_cost_litellm_live.py` and `tests/test_cost_agentgateway_live.py` (env-gated, skipped
  otherwise), `tests/test_secret_consumers.py` (rows for `cost.gateway.admin_key` and `cost.key_store.encryption_key`).
- **Steps:**
  1. Run both contracts against the real gateways.
  2. Add the secret-consumer rows.
  3. Run everything.
- **Verify:** `cd ak-py && uv run pytest`; `make lint-check-all`.

### Iteration 5.4: Docs site

- **Goal:** the feature is documented.
- **Files:** `docs/docs/advanced/cost.md` (new), the sidebar, `docs/docs/advanced/secrets.md`.
- **Steps:** document:
  - the config
  - the coverage rule
  - each gateway's operator setup (LiteLLM UTC and stream usage; Agentgateway hybrid storage, the `apiKey` policy, the
    header mapping snippet, a private admin port, the price catalog)
  - the routes and the Python API
  - the bindings and the unsupported frameworks
  - error behaviour
- **Verify:** the docs build; `ak-dev-sync-docs-from-branch` reports nothing left.

### Iteration 5.5: Sync skills and changelog

- **Goal:** skills and the changelog match the code.
- **Files:**
  - bundled skills: `ak-py/src/agentkernel/skills/ak-build/`, `ak-add-capabilities/`
  - dev skills: `.agents/skills/ak-dev-architecture/SKILL.md` (a Cost management section, and `cost/` in the directory
    tree) and `.agents/skills/ak-dev-testing-conventions/SKILL.md` (the new test files and three contracts)
  - `changelog.d/954.added.md`
- **Steps:** run `ak-dev-sync-skills-from-branch` and `ak-dev-sync-changelog-from-branch`. The fragment is `added`,
  because every user-visible change requires a new `cost` block. The request id on every run (iteration 1.4) is
  internal and needs no fragment.
- **Verify:** both sync skills report nothing left to sync; the Changelog Check passes.
