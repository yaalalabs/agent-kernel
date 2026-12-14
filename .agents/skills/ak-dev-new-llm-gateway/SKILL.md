---
name: ak-dev-new-llm-gateway
description: >
  Step-by-step guide for adding a new built-in LLM gateway to Open Agent Kernel's cost management (beyond
  litellm and agentgateway). Use this skill when a gateway (Portkey, Kong AI Gateway, Langfuse, a cloud
  provider's gateway) needs a short `cost.gateway.type` name of its own. It starts with the check that most
  gateways are better served as a dotted-path `LLMGateway` subclass.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Adding a New LLM Gateway

This guide walks through adding a built-in gateway to cost management (`ak-py/src/agentkernel/cost/gateway/`).
Use `LiteLLMGateway` (`cost/gateway/litellm.py`) as the reference for a gateway with an admin key and a native
user model, and `AgentgatewayGateway` (`cost/gateway/agentgateway.py`) for one whose key creation is not
idempotent and has to be converged. The `ak-dev-architecture` skill's *Cost Management* file
(`references/cost.md`) covers the manager, the key store and the gateway client this guide builds on; the design
is `docs/specs/954-pluggable-cost-management/`.

## Existing Gateways

| Gateway | `type` value | Keys and budgets | Usage | Budget refusal |
|---|---|---|---|---|
| LiteLLM Proxy | `litellm` | `/user/new` + `/key/generate` with OAK's key value; the budget on the **user** | `/spend/logs/v2`: user, session | 422 `ExceededBudget ...` |
| Agentgateway | `agentgateway` | runtime keys over the admin API (hybrid storage), converged on one record; one `ak-budget` per key | `/api/logs/search`: user, session, request | 429 `budget exceeded` |
| Bring-your-own | dotted path, e.g. `myapp.gateways.PortkeyGateway` | whatever the subclass implements | | |

## Do You Need a Built-in?

`LLMGatewayFactory.create` already resolves a dotted path (`resolve_dotted(..., base=LLMGateway)`), builds it
with the `cost.gateway` block and checks it like a built-in, and a subclass reads its own settings from
`config.model_extra`. Add a built-in only when the gateway is broadly used, its admin API is stable enough to pin
a version, and it deserves a short name, docs, an example and a live test. Otherwise document the dotted-path
route in `docs/docs/advanced/cost.md` (*Your own gateway*) and stop there.

**The gateway must be able to:**
- create a key per user with a **value OAK generates** (`capabilities.user_keys`). Without it cost management
  cannot run: the factory refuses the configuration;
- attribute a call to that key's user, and refuse a call over a budget with an HTTP error that carries its own
  message;
- optionally set per-user budgets (`user_budgets`) and return per-call usage with filters (`usage_filters`).

## Verify the Gateway First

Run the real gateway in Docker before writing the adapter, and record each exchange the way
`docs/specs/954-pluggable-cost-management/research/gateway-verification.md` does. Settle at least:

1. **Key creation:** does re-sending the same key value create a second key? (Agentgateway does: the adapter
   lists and converges.) What does an existing user or alias answer?
2. **Budgets:** on the user or on the key? The status and body of a refusal for the budget OAK sets (LiteLLM
   answers 422 for a user budget and 400 for a key budget).
3. **What the SDK raises:** call the gateway through `litellm.completion` on the route you plan
   (`litellm_proxy/`, `openai/`), get refused, and read `error.status_code` and `error.body`. `error_from` reads
   those, never `error.response`.
4. **Attribution:** which request headers (or body fields) land in its usage records, and whether LiteLLM forwards
   them on that route (`extra_headers` are forwarded; the `metadata=` kwarg is not).
5. **Usage:** the API, its filters, its paging, which field is the cost and its currency, and what an unpriced
   call returns.
6. **Apply latency:** how soon a new key is accepted. `GatewayLiteLLM` already retries a 401 on a key created in the
   last 10 seconds once, after 2 seconds.

## The Contract

`LLMGateway` (`cost/gateway/base.py`) holds the admin client and the redaction. A subclass sets `capabilities`
and implements what it declares; an operation it does not declare keeps the base's `UnsupportedCapabilityError`.

- **`capabilities = GatewayCapabilities(user_keys=..., user_budgets=..., usage_filters=frozenset({...}))`**:
  declare only what was verified. `startup_check` may narrow `instance_capabilities` (Agentgateway drops its usage
  filters when the log store is off) with `self._instance_capabilities = ...derive(...)`.
- **`route(model) -> (litellm_model, api_base)`**: the LiteLLM model string and base URL a call is sent to.
- **`attribution_headers(attribution)` / `attribution_body(attribution)`**: what tells the gateway the session,
  agent and request. Every value a string; send only what is set. The user comes from the key.
- **`error_from(error) -> GatewayError | None`**: the gateway's own status and message for a refusal, `None` for
  anything that is not the gateway's answer (no body: a connection error). `_envelope_error` reads the OpenAI error
  envelope; reuse it when the gateway answers in that shape.
- **`create_user_key(user_id, budget, key) -> UserKey`**: **idempotent for the same value**. `UserKeyManager`
  stores a key as pending before calling this and re-sends a pending record after a crash, so a re-send must never
  make a second key or a second budget counter. Name the key with `alias_for(user_id)`.
- **`converge_user_key(user_id, key)`**: default no-op. Override it when concurrent creates can leave duplicate
  records: keep the oldest, delete the rest, treat a 404 on delete as success, and raise `GatewayAdminError` when
  the kept record holds another key.
- **`update_budget(user_id, budget, key)` / `current_budget(user_id, key)`**: set and read the budget OAK set,
  exactly as set. Refuse (`GatewayAdminError`) rather than overwrite when the gateway holds a different key than
  `key`: the key was rotated since the caller read it.
- **`revoke_user_key(user_id)`** (by alias, a missing key is fine) and **`revoke_key_value(user_id, key)`** (only
  that value; send its hash when the gateway accepts one, so the value is in no request).
- **`fetch_usage(query) -> UsageReport`**: **one page per call**, with `UsageReport.from_rows(query, currency,
  rows, next_position)`; the position is opaque to OAK (`UsageCursor` wraps it with the window). A failure raises
  `UsageRetrievalError`, never an empty report. An unpriced call is `cost=None`, not `0`.
- **`validate_duration(duration)`**: `ValueError` for a period the gateway cannot take; the factory checks
  `cost.budget.default.duration` with it at startup.
- **`startup_check()`**: check what the gateway needs (a required policy, a log store). A configuration that can
  never work raises `AKConfigError`; an unreachable gateway is logged and checked again on the first admin call.
- **Admin calls** go through `self._request(operation, method, path, accept=..., redact=(key,), error=...)`, never
  a new client. It raises `GatewayAdminError` with keys redacted from the detail; read an answer inside
  `with self._reading(operation, response.status_code):` so an unexpected shape is an admin error too.
- **No retries and no caching** in the adapter: `UserKeyManager` and `GatewayLiteLLM` own those.

## Step-by-Step

### 1. Create the Gateway File

`ak-py/src/agentkernel/cost/gateway/<name>.py`, a class named `<Name>Gateway(LLMGateway)`. Import its third-party
SDK (if any) inside the module, which the factory imports behind `require_extra`. Keep the admin API's paths and
shapes as class constants, with the source line they were read from in a comment.

### 2. Register with the Factory

Add an `elif gateway_type == "<name>":` branch in `LLMGatewayFactory.create` (`cost/gateway/base.py`), importing
the class inside `with require_extra("cost", "cost.gateway.type: <name>"):`. Add the name to the `type` field's
description in `_CostGatewayConfig` (`core/config.py`).

### 3. Configuration

Reuse `cost.gateway`: `base_url`, `admin_url` (when the admin API is on another address) and the admin key
(`admin_key`, else the secret `admin_key_key` names). A gateway whose admin API takes no credential sets
`takes_admin_key = False`, as `AgentgatewayGateway` does: no admin key is then read or sent. Add a field only when the gateway cannot work without it, and
raise `AKConfigError` from `__init__` for an unusable combination (`AgentgatewayGateway` refuses an empty
`admin_url`). A new secret goes through `SecretManager`, never `os.environ`.

### 4. Tests

- **`tests/test_cost_gateway_<name>.py`**: the adapter over an `httpx.MockTransport` that replays the shapes you
  recorded (see `test_cost_gateway_agentgateway.py`'s fake). Subclass `LLMGatewayContract` (`cost/testing.py`)
  with the `gateway`, `refusal` (a recorded refusal as the SDK raises it), `usage_query`, `failing_gateway` and
  `live_keys` fixtures, and `usage_request_ids` (the request ids `usage_query`'s pages return, in order) where the
  rows are known, then add the adapter's own cases: re-sends, duplicates, rotated keys, row mapping, paging,
  `startup_check`.
- **`tests/test_cost_<name>_live.py`**: the same contract against the real gateway, skipped unless
  `AK_TEST_<NAME>_URL` (and what else it needs) is set, as `test_cost_litellm_live.py` does.
- A new secret gets a `Consumer` row in `tests/test_secret_consumers.py`.
- A row per new test file in the `ak-dev-testing-conventions` skill's `test-files.md`.

### 5. Example

`examples/api/cost-<name>/`, from `examples/api/cost-litellm`: the gateway in Docker Compose with a priced mock
model, so `app_test.py` runs with no provider key, and the provider key passed to the gateway container only.

### 6. Documentation

- `docs/docs/advanced/cost.md`: the gateway under *Gateways* (what it needs, its refusal status, its usage
  filters), and the `type` list in the configuration table.
- The research note for the verification run, under `docs/specs/<issue>-*/research/`.
- The bundled `ak-add-capabilities` skill's *Cost Management* section, and `ak-cloud-deploy` when it needs
  deployment wiring.
- A `changelog.d/<issue>.added.md` fragment.

## Checklist

- [ ] The gateway was run and its key, budget, refusal, attribution and usage behaviour recorded
- [ ] `capabilities` declares only what was verified
- [ ] `create_user_key` is idempotent for the same value (or `converge_user_key` makes it so)
- [ ] `error_from` returns the gateway's own status and message, and `None` without a gateway answer
- [ ] Every admin call goes through `_request`, with user keys in `redact`
- [ ] `fetch_usage` returns one page per call and raises `UsageRetrievalError` on failure
- [ ] Registered in `LLMGatewayFactory.create` behind `require_extra("cost", ...)`, and named in the config description
- [ ] `LLMGatewayContract` passes over the mock and against the real gateway
- [ ] Example, docs page section, research note, skills and changelog fragment
