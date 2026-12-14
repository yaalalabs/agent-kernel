# Cost Management (`ak-py/src/agentkernel/cost/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Every model call OAK can reach goes through an **LLM gateway** as the run's user, with a key and a budget of that
user's own (#954; spec `docs/specs/954-pluggable-cost-management/`). A `cost` block in `config.yaml` enables it;
`CostManager.get()` returning `None` is the enabled-check (the thread and schedule pattern), and nothing in `core/`,
`api/` or `pipeline/` imports `cost/` except lazily inside that check. The package needs the `cost` extra (litellm,
httpx, cryptography); `require_extra("cost", ...)` guards the imports.

Coupling rules: `cost/` imports `core`, `identity` (the `Principal`, `Decision`, `CredentialCipher`) and the shared
drivers. A framework binding lives in `framework/<fw>/cost.py` and is exported lazily (PEP 562 `__getattr__`) from
`framework/<fw>/__init__.py` and `agentkernel/<fw>.py`, so importing an adapter never loads cost management.

### Key Components

- **`CostManager`** (`manager.py`): the process singleton (`get()` / `reset()`). It builds the gateway
  (`LLMGatewayFactory`), the key store (`UserKeyStoreFactory`), `UserKeyManager` and the authorizer, and runs the
  gateway's `startup_check`. `RESTAPI.build_app` and `AgentRunner.run` build it at startup, so a bad block stops the
  process; elsewhere it is built on first use. `usage(...)` (current UTC month by default, a cursor keeping the first
  page's window, an unsupported filter refused before any call) and `change_budget(principal, user_id, budget)`
  (authorize, provision the key, update, log) are what the routes call.
- **`AttributionResolver`** (`attribution.py`): who a call is charged to. `user_id_of(principal)` is
  `{namespace}|{subject}`; every anonymous caller shares one user. `current()` reads the run in progress (session,
  agent, request id) and raises `GatewayAttributionError` outside a run without an explicit `user_id`: no call goes
  unattributed.
- **`LLMGateway`** (`gateway/base.py`): the pluggable seam. `capabilities` (`user_keys`, `user_budgets`,
  `usage_filters`), `route(model) -> (model, api_base)`, `attribution_headers` / `attribution_body`,
  `create_user_key` (idempotent for the same value), `converge_user_key`, `update_budget`, `current_budget`,
  `revoke_user_key`, `revoke_key_value`, `fetch_usage`, `error_from` (a gateway refusal as `GatewayError`, else
  `None`), `validate_duration`, `startup_check`, `alias_for` (`ak-` + 32 hex of the user id's sha256). Admin calls go
  through one `httpx.Client` (`_request`): any failure is `GatewayAdminError` (or the `error=` subclass, such as
  `UsageRetrievalError`), keys redacted from the detail.
  - `LiteLLMGateway` (`gateway/litellm.py`): `/user/new` + `/key/generate` with OAK's own key value, the budget on
    the **user** (a user over budget is refused with **422** `ExceededBudget ...`), usage over `/spend/logs/v2` (user
    and session filters), the `litellm_proxy/` route.
  - `AgentgatewayGateway` (`gateway/agentgateway.py`): runtime keys over the admin API in hybrid storage, made
    idempotent by listing and converging (the collection `PUT` matches on nothing), one `ak-budget` per key (refused
    with **429** `budget exceeded`), usage over `/api/logs/search` (user, session and request filters), the `openai/`
    route at `base_url + /v1`. `admin_url` is required.
  - A bring-your-own gateway is a dotted path in `cost.gateway.type`, checked with `LLMGatewayContract`. To add a
    built-in gateway, use the `ak-dev-new-llm-gateway` skill.
- **User keys** (`keys/`): `UserKeyStore` keeps one `KeyRecord` per user under `sha256(user_id)`, encrypted with
  AES-GCM and bound to the user (a record copied to another user does not decrypt). Backends: `in_memory` (may run
  keyless, warns), `redis` / `valkey` (`SET NX`), `dynamodb` (partition key `user_key`, conditional puts, consistent
  reads), or a dotted path. A shared store refuses to start without `cost.key_store.encryption_key`.
  `UserKeyManager` (`keys/manager.py`) gets or creates a key: a new value is stored as pending before any gateway
  call, only the process whose value won creates it at the gateway, then marks it active (compare-and-swap); one lock
  per user; `created_within` serves the first-call 401 retry; `forget` revokes by alias, deletes, then revokes the
  deleted value.
- **`BudgetChangeAuthorizer`** (`budget.py`): the implementer's rule, `authorize(principal, change) -> Decision`,
  named by dotted path in `cost.budget.authorizer`. There is no built-in rule: without one every change is refused. A
  refusal's reason is shown to the caller; a raising authorizer is a refusal; a refusal creates no key.
- **`GatewayLiteLLM`** (`client.py`): the only place a model call through the gateway is made. `call_kwargs` builds
  each call from the run: the user's key, the route and API base, the attribution headers and body; OAK's `api_key`,
  `api_base` and model always win and `base_url` is dropped. `client`, `fallbacks` and `model_list` are refused
  (`_routable`, before any key is looked up; empty ones are dropped), and a caller's `Authorization`, `api-key` and
  `x-api-key` headers are removed. Streams ask for usage. A refusal becomes `GatewayError` (status and message, key
  as `[redacted]`, never chained); a 401 on a key created in the last 10 s is retried once after 2 s.
  `GatewayLiteLLM.if_enabled()` is `None` without a `cost` block: OAK's own calls (attachment descriptions,
  `analyze_attachments`, thread naming) switch on it.
- **`GatewayLiteLLMModule`** (`client.py`): stands in for the `litellm` module in a binding (`completion` /
  `acompletion` through `GatewayLiteLLM()` per call, everything else litellm's). `rebound(function)` rebuilds a
  framework method over a copy of its globals with `litellm` replaced, and refuses at import a method that no longer
  reads a `litellm` global or has a closure.
- **Bindings** (`framework/<fw>/cost.py`): each replaces where its framework *makes* the LiteLLM call and resolves
  `GatewayLiteLLM()` per call, never storing a key on `self`. `GatewayLitellmModel` (openai-agents, `rebound`
  `_fetch_response`), `GatewayLiteLLMClient` (ADK `llm_client`), `GatewayChatClient` (MAF, a Chat Completions client
  over `GatewayLiteLLM`; honours `allowed_tools`), `GatewayLiteLLMModel` (smolagents `create_client`; refuses a
  `client`), `GatewayCrewLLM` (CrewAI, always `is_litellm=True`, four handlers `rebound`, copies keep the class;
  structured output refused, also by `CrewAIRunner._build_crew` with cost on), `GatewayChatLiteLLM`
  (langchain-litellm, `client` set after validation). Pydantic AI and the Claude Agent SDK have no binding.
- **`CostRESTRequestHandler`** (`handler.py`): `PUT /api/v1/cost/budgets` and `GET /api/v1/cost/usage` (the caller's
  own usage only: the caller's user filter on every page). An `AuthorisedRESTRequestHandler`, so it needs an
  `identity` block; nothing mounts it implicitly. 401 / 403 / 404 / 400, and a bare 500 for `GatewayAdminError` or a
  `CredentialError`.

### Error seam

`GatewayError` and `GatewayAdminError` live in `core/util/error_util.py`, so core never imports `cost/`.
`user_facing_error_message` re-raises a `GatewayError` (or `GatewayAdminError`) found in an error's chain instead of
turning it into category text; `ChatService`, the streaming route, the thread handler and AG-UI map it to the
gateway's status and message (admin errors to a generic 500). Without a `cost` block nothing raises one.

### Gotchas

- Every `AK_COST__*` variable creates a `cost` block: injecting only `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME` (the
  Terraform flag `create_dynamodb_cost_key_table` does) without a `cost` block in `config.yaml` fails config loading
  with `cost.gateway Field required`.
- Agentgateway prices a call from its model catalog: a USD budget on an unpriced model never blocks.
- The gateway's own budget refusal is the enforcement; OAK never counts spend itself.
