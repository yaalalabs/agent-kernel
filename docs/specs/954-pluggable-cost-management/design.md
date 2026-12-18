# #954: Pluggable cost management through an LLM gateway: per-user keys, budgets and usage

Agent Kernel sends every LLM call it can reach through one configured LLM gateway. Each user calls with their own gateway
API key, created the first time that user is seen and stored encrypted. Every call also carries the session, agent and
request ids in headers. Spend is metered, budgeted and enforced entirely by the gateway: Agent Kernel never checks a
budget, and a gateway's error reaches the caller unchanged. Agent Kernel's part:

- provision the key, with the default budget from config, or no budget
- serve an endpoint to change a user's budget, guarded by a rule the implementer supplies
- read usage back from the gateway, through a Python API for any user and a REST endpoint for the caller's own usage

The gateway is a pluggable adapter. Each adapter declares what its gateway supports, and Agent Kernel offers nothing the
gateway cannot do.

## Motivation

- Agent Kernel has no cost capability. The `cost` block does not exist among the optional capability blocks
  (`ak-py/src/agentkernel/core/config.py:2326-2354`: `thread`, `schedule`, `okf`, `identity`, `authorization`,
  `registry`).
- Agent Kernel's own LLM calls go straight to the provider through `litellm`, with no gateway and no attribution:
  - multimodal: `core/multimodal/hooks.py:74`, `:98`; `core/multimodal/tools.py:78`
  - thread naming: `integration/thread/naming.py:122`
- The only user identity Agent Kernel can trust is the run's published principal, under `ak.principal`
  (`core/base.py:33`). Application code cannot write it. A `Principal` has `subject` and `namespace`. `namespace` is
  the scope the subject is unique within: the OIDC issuer, `static`, or a Slack team id. There is no separate
  `issuer` field (`core/model.py:403-415`).
- `Runtime` has no request id:
  - `Runtime.run` (`core/runtime.py:588`) and `Runtime.stream` (`:647`) take agent, session, requests and principal
    only.
  - The id exists on the chat envelope (`core/model.py:793`). `RequestBuilder` lists it as a known field
    (`core/chat_service.py:153`), so it never reaches the run.
- A gateway's error never reaches the caller today:
  - Each adapter catches a framework error and replies with `user_facing_error_message(e)`. There are 14 call sites
    across all 8 adapters, for example `framework/openai/openai.py:280`.
  - That message is chosen by status: a 429 becomes "Too many requests", a 401 becomes "Invalid API configuration or
    credentials" (`core/util/error_util.py:48-72`).
  - So a gateway's budget refusal arrives as a generic text reply.
- LiteLLM Proxy can do everything the requirements ask for through its admin API, except filter usage by Agent
  Kernel's request id (`research/litellm-admin-api.md`):
  - users with budgets that cover every key they own, and budget changes
  - keys with a value the caller chooses, and a key-status lookup
  - session attribution, and usage filtered by user and session
- Agentgateway 1.8.x standalone can create and change per-user keys with budgets, and serves usage through its logs
  API, filtered by any logged attribute (`research/agentgateway-runtime-keys.md`). This is read from the docs and the
  v1.8.1 source, not yet run, and supersedes the 1.7.x reading in `research/gateways.md:25`, `:100`. Its limits:
  - it needs `storage.mode: hybrid`, a database and an `llm.policies.apiKey` block
  - the admin port has no authentication
  - writes apply asynchronously, so a new key can get 401 on its first call
  - runtime keys are not documented in Kubernetes mode
- The framework seams where a client can add per-call headers are mapped in `research/framework-bindings.md`.

## Decisions from review

Answers to the design's open questions, over three review rounds. Each is applied in the requirements below.

| # | Question | Decision |
|---|---|---|
| 1 | User id form | `{issuer}\|{subject}`, where issuer is `principal.namespace` |
| 2 | Anonymous callers | One shared user, id `anonymous` |
| 3 | Usage by request id on LiteLLM | Not supported |
| 4 | Gateway error text | The gateway's error on a model call is preserved: `{"error": "<the gateway's message>"}` |
| 5 | Usage over REST | Added. The endpoint returns only the caller's own usage; the Python API stays unrestricted |
| 6 | Where the budget lives | On the LiteLLM user, not the key |
| 7 | Default budget | Optional. Without one, users get unlimited keys |
| 8 | How Agent Kernel reads Agentgateway usage | Through its logs API (`/api/logs/search`), not its database |
| 9 | Who generates a user's key value | Agent Kernel, on every gateway. The key store settles a race before any gateway call, and activation is a compare-and-swap, so provisioning never orphans a key and never revokes one it did not just create |
| 10 | Gateway admin-API failures | Internal: logged with the gateway's status and text; every surface answers 500 `Internal server error` |
| 11 | Usage report size | Paged: at most one gateway page per call, with a cursor for the next |

## Requirements

### Activation and configuration

- A `cost` block in `AKConfig` enables the capability by being present: `_CostConfig | None = None`, the pattern of
  `thread`, `schedule` and `identity` (`core/config.py:2326`, `:2332`, `:2346`). There is no `enabled` flag.
- Without a `cost` block nothing changes:
  - Agent Kernel makes no gateway calls and adds no headers.
  - The cost routes answer 404.
  - `CostManager.get()` returns `None`.
  - Errors are reported as they are today.
- Any of the following raises `AKConfigError` at startup:
  - an invalid block
  - a `gateway` without `type` or `base_url`
  - a configured feature the gateway does not declare (see LLM gateway)

```yaml
cost:
  gateway:
    type: litellm                  # litellm | agentgateway | dotted path to an LLMGateway
    base_url: http://litellm:4000  # model endpoint
    admin_url: ""                  # admin API; empty -> base_url (agentgateway: its admin port, e.g. :15000)
    admin_key: ""                  # empty -> SecretManager.get(admin_key_key); agentgateway has none
    admin_key_key: LLM_GATEWAY_ADMIN_KEY
  budget:
    default:                       # optional; absent -> users are created with no budget (unlimited)
      max_budget: 10.0             # in the gateway's currency (USD for both built-ins)
      duration: 30d                # passed through in the gateway's own format
    authorizer: myapp.cost.BudgetRules  # dotted path to a BudgetChangeAuthorizer; absent -> every change is refused
  key_store:
    type: redis                    # in_memory | redis | valkey | dynamodb | dotted path to a UserKeyStore
    encryption_key: AK_COST_KEY_ENCRYPTION_KEY  # secret name, resolved through SecretManager
    redis: {url: "redis://redis:6379"}          # prefix defaults to ak:cost:key:
```

- New fields, and why none can be derived from existing config:
  - `gateway.type`, `gateway.base_url`: which gateway sits in front of the models is deployment knowledge. No existing
    block holds a model endpoint.
  - `gateway.admin_url`: Agentgateway serves its admin API on a different port from the model endpoint. It defaults to
    `base_url`, so LiteLLM needs nothing.
  - `gateway.admin_key` and `admin_key_key`: the house secret-field shape. The empty value falls back to
    `SecretManager.get(admin_key_key)` at the point of use, never inside `AKConfig`.
  - `budget.default`: requirement 6. Budget amounts are new data. It is optional (decision 7): without it, a user is
    created with no budget, and one warning at startup says so.
  - `budget.authorizer`: requirement 2. Who may change a budget belongs to the implementer, and no existing block
    names it.
  - `key_store`: per-user keys are new data that must persist across processes.
    - The backend blocks are defaults-only subclasses of the credential-store backend models
      (`_CredentialRedisConfig`, `_CredentialValkeyConfig`, `_CredentialDynamoDBConfig`, `core/config.py:1611-1633`),
      with prefix `ak:cost:key:` and table `ak-cost-keys`.
    - `encryption_key` cannot reuse `identity.credentials.encryption_key`, because that block opts into retaining
      request credentials, which is a separate decision.
- Dotted-path classes receive their own sub-block (`extra="allow"`, the identity-provider pattern).

### LLM gateway (`LLMGateway`)

- An ABC in `agentkernel/cost/gateway/`. It is the only place a gateway is named. `CostManager`, `UserKeyManager`, the
  routes and the usage API talk only to the ABC.
- `capabilities: GatewayCapabilities` is a class-level declaration (the `SandboxCapabilities` pattern):
  - `user_keys`: can create a per-user key at run time, with a value Agent Kernel generates (decision 9). A gateway
    that only issues key values of its own cannot declare it.
  - `user_budgets`: can set and change a user's budget. LiteLLM holds it on the user; Agentgateway holds it on the
    user's one key.
  - `usage_filters`: the subset of `user`, `session` and `request` it can filter usage on natively. Filters combine
    with AND.
- Requirement 7 is enforced by these declarations:
  - Startup raises `AKConfigError` when a `cost` block is configured on a gateway without `user_keys` (requirement 1
    cannot be met), or when `budget.default` is set on a gateway without `user_budgets`.
  - At run time, an undeclared operation or filter raises `UnsupportedCapabilityError`.
  - Agent Kernel never emulates a missing capability: no client-side filtering, no local budget, no local usage
    records.
- Operations, all on the admin API:
  - `create_user_key(user_id, budget | None, key) -> UserKey`, needs `user_keys`. Creates the user's key, and on a
    gateway that holds budgets per user, the user too, with `budget` (none means unlimited).
    - `key` is the value Agent Kernel generated.
    - It is idempotent for the same `key`: sending a value the gateway already holds for this user succeeds and adds
      no second key.
    - The key's alias is derived from the user id: `ak-` plus a hash of it. User ids hold characters such as `|`, `:`
      and `/` that gateways may not accept in a name.
  - `update_budget(user_id, budget, key)`, needs `user_budgets`. LiteLLM updates the user and ignores `key`;
    Agentgateway rewrites the key's whole record, so it needs the value, which Agent Kernel holds.
  - `revoke_user_key(user_id)`: deletes the user's key by its alias. Used only by the operator's recovery (see User
    keys).
  - `revoke_key_value(user_id, key)`: deletes the user's key only if it is `key`, leaving another under the alias.
    Used by `forget` and by a provisioning whose key was forgotten while it was being created.
  - `fetch_usage(query) -> UsageReport`, needs the filters in `query`. Reads one gateway page of at most
    `query.limit` rows from the query's position, normalises the rows to `ModelUsage`, and returns the next page's cursor
    (decision 11). A failure raises `UsageRetrievalError`. A failure never comes back as an empty or partial result.
  - `attribution_headers(attribution) -> dict[str, str]`: the session, agent and request id in the gateway's own header
    vocabulary. The user is the key and travels as the `Authorization` header, never as a header a client can set.
  - `error_from(exc) -> GatewayError | None`: reads the gateway's status and its own error message out of the client
    exception a gateway error response produced (see Gateway errors).
- `Budget`: `max_budget` (> 0) and `duration`, a string in the gateway's own format. Each adapter validates
  `duration`. An invalid value is a 400 at the route and an `AKConfigError` in config.
- Built-in `litellm`:
  - `user_keys`: yes, in two calls:
    - `/user/new` with `user_id`, `auto_create_key: false`, and `max_budget` and `budget_duration` when there is a
      budget. A 409 "already exists" means the user is already there, and is not an error.
    - `/key/generate` with `user_id`, `key_alias` and `key`. The user's budget covers it.
    - Re-sending the same value: a failed `/key/generate` is checked with `/key/info?key=`. A key that is `active`
      and belongs to this user is an earlier send that went through, so the create succeeds. Anything else raises the
      original error.
    - The proxy must allow custom key values. `disable_custom_api_keys: true` is reported as a provisioning failure
      naming the setting, and documented as an operator requirement.
  - `user_budgets`: yes, `/user/update` (decision 6). Spend is counted on the user, so it survives a replaced key, and
    extra keys never raise the user's limit.
  - `usage_filters`: `user`, `session` (`/spend/logs/v2`). `request` is not supported (decision 3), so a request-id
    query raises `UnsupportedCapabilityError`.
  - headers: `x-litellm-session-id`, plus the agent and request id in `x-litellm-spend-logs-metadata`. Both are
    recorded; only the session is filterable.
  - The session must reach the `session_id` column under either value of `general_settings.missing_session_id` (see
    `research/litellm-admin-api.md`). spec.md verifies how, or documents `omit` as unsupported.
  - Usage windows: `start` defaults to the start of the current UTC month and `end` to now, because every
    `/spend/logs/v2` query needs both.
  - One `/spend/logs/v2` page per call, with `page_size` set to the limit.
  - spec.md pins the minimum LiteLLM Proxy version the adapter supports. The facts here were read in the 1.105.7 SDK
    wheel, and operators run the proxy separately.
  - `httpx` only, behind the `cost` extra
- Built-in `agentgateway` (1.8.x standalone; `research/agentgateway-runtime-keys.md`):
  - `user_keys`: yes. `PUT /api/config/resources/llm.apiKey`, with `metadata.name` set to the
    alias, `metadata.user` set to the user id, and `budgets` when there is a budget.
  - `user_budgets`: yes, on the user's one key (`PUT .../llm.apiKey/{id}`, whole record).
    - `duration` is a rolling window (`720h`, `30d`), aligned to the Unix epoch, not to calendar months.
    - A budget change keeps the budget's name. A changed `duration` changes the window, which starts a fresh count.
      Documented.
  - `usage_filters`: `user`, `session` and `request` (decision 8), through `POST /api/logs/search` on `admin_url`.
    - The filters are `filters.attributes`: `agentgateway.user`, `agentgateway.session` and `ak.request_id`. The window
      is `timeRange`. One page per call: `limit` is the query's, and the gateway's `nextCursor` is the next page's
      cursor.
    - Session and request filters find rows only when the operator maps those headers (below). Without the mapping
      they match nothing; they never error.
    - `cached_input_tokens` is always `None`, because the API does not report it.
    - The gateway must run its request-log store (`config.database`). A gateway without one answers "request log
      storage is not running". At startup the adapter then drops its usage filters with one warning, so `usage()`
      raises `UnsupportedCapabilityError`; it is never an empty report.
    - The API is undocumented, so it may change between versions. The adapter pins the versions it supports. The
      request types reject unknown fields, so a renamed field fails loudly, as `UsageRetrievalError`.
  - user attribution comes from the key itself (`apiKey.user`), not from a header
  - headers: `x-ak-session-id`, `x-ak-agent-id`, `x-ak-request-id`. The operator maps them in the gateway config,
    documented with a ready-made snippet:
    - `config.standardAttributes.session` and `.group` for the session and agent
    - `frontendPolicies.accessLog.database.add` for the request id
  - Startup checks, `AKConfigError` when they read a wrong answer:
    - the admin API answers
    - runtime keys are enabled. A 409 `DB-backed API keys require llm.policies.apiKey`, or a `storage.mode` other than
      `hybrid`, fails the check.
  - A gateway that is unreachable at startup is logged, and checked again on first use.
  - A brand-new key that gets 401 on its first call is retried once after a short wait, because writes apply
    asynchronously. This is the only retry Agent Kernel adds, and only for a key it created in the last few seconds.
  - Budget refusal: 429 `budget_exceeded`. It is charged after the response and flushed every 5 s, so the call that
    crosses the limit completes and the next is refused. A USD budget needs a cost-catalog price for every model, or it
    never blocks. Documented.
  - Standalone mode only. Kubernetes mode has no documented runtime keys and is a non-goal.
  - `httpx` only, behind the `cost` extra. Agent Kernel needs no database credentials or driver: the gateway reads its
    own store, SQLite or Postgres.
- A run against a real LiteLLM Proxy and a real 1.8.x standalone Agentgateway comes first: plan.md iteration 1.1,
  before any adapter or key-manager code. Until it passes, the key-provisioning design (User keys) is provisional, and
  a result that breaks it goes back through design review before key-provisioning code is written. On LiteLLM it
  confirms:
  - `/key/generate` accepts a custom `key`, and the model endpoint accepts that key
  - re-sending the same value, in sequence and concurrently, fails in a way `/key/info?key=` resolves to `active` for
    that user

  On Agentgateway it confirms:
  - the `budgets` field inside the REST `value` (inferred, not shown in the docs)
  - what a collection upsert matches on (by key, by `metadata.name`, or not at all)
  - how long a new key takes to apply
  - `/api/logs/search` returning the `agentgateway.session` and `ak.request_id` attributes with the operator mapping
    in place
  - whether the copy of the admin API served with the UI sits behind the UI's OIDC login
  - the body of a budget refusal, which `error_from` reads
- `LLMGatewayFactory` has the `core/util/factory.py` shape: `if/elif` for the built-ins, `require_extra`,
  `resolve_dotted` for a bring-your-own gateway, `AKConfigError` otherwise.
- `LLMGatewayContract` (`cost/testing.py`) checks each adapter against its declaration:
  - every undeclared operation raises `UnsupportedCapabilityError`
  - a failed fetch raises and never returns zero
  - a page's cursor returns the next page, and the last page's cursor is `None`
  - re-sending `create_user_key` with the same value succeeds and leaves one live key
  - `error_from` returns the gateway's own message for a recorded refusal

### User keys (requirement 1)

- `UserKeyManager` (class, `cost/keys/manager.py`): `key_for(user_id) -> str`, a get-or-create.
  1. Look in a per-process cache.
  2. Look in the `UserKeyStore`.
  3. Otherwise create a key. Agent Kernel generates the value, so the store decides the race before the gateway is
     called (decision 9):
     - Generate a value (`sk-ak-` plus `secrets.token_urlsafe(32)`; LiteLLM requires the `sk-` prefix), then
       `put_if_absent` it as **pending**.
     - A process that loses the race uses the stored value and calls nothing.
     - The winner calls `create_user_key(user_id, budget.default, key=value)`, then marks the record **active**.
     - A record found pending is sent again by the next `key_for` before use. It is left pending when its creator died
       or the gateway call failed. Re-sending is safe because `create_user_key` is idempotent for the same value. On LiteLLM,
       the key insert is a no-op upsert and an alias error is resolved with `/key/info`. On Agentgateway, every
       collection `PUT` creates a new record, so the adapter lists by alias, creates only when there is none, then
       deletes every record for that alias except the oldest, so concurrent senders all end on the same one.
       A sender that dies after another already marked the key active can still leave a duplicate, so each process
       also runs that cleanup once per user, the first time it reads the active key. Verified in iteration 1.1 ([research/gateway-verification.md](research/gateway-verification.md)).
  - A value reaches the gateway only after the store holds it, and is marked active only while the store still holds
    it (a compare-and-swap). A process whose key was forgotten during its create revokes that exact value. So no
    process can lose a key it created, and provisioning never revokes a key it did not just create.
- `UserKeyManager.forget(user_id)` calls `revoke_user_key(user_id)`, deletes the stored key, then revokes the deleted
  value (another process may have activated it in between), so the next call creates a fresh key. Revoking first keeps a failed `forget` repeatable: the stored key stays until the revoke
  succeeds. This is the operator's recovery for a key the gateway rejects. On LiteLLM the user, their budget
  and their spend are kept.
- `UserKeyStore` ABC (`cost/keys/store.py`, backends beside it): `get(user_id)`,
  `put_if_absent(user_id, record) -> stored_record`, `mark_active(user_id, key) -> bool` (a compare-and-swap),
  `delete(user_id) -> removed_record`.
  - A record is the key value plus an `active` flag. It is pending until the gateway has accepted the key.
  - Values are encrypted at rest with the existing `CredentialCipher` (`identity/credential/store.py:26`). A shared
    backend without a cipher is an `AKConfigError`, the `CredentialStore` rule.
  - Keys do not expire. `CredentialStore.put` requires a future expiry (`identity/credential/store.py:148`), so the
    store is a sibling, not a reuse. It shares the cipher, the config shapes and the drivers.
  - Built-ins over the shared drivers: `in_memory` (dev only, warns at startup), `redis` and `valkey` (`SET NX`,
    `core/util/driver/redis_like.py:139`), `dynamodb` (conditional put). BYO via dotted path. `UserKeyStoreContract`.
- When a key is created: on a user's first gateway call. Provisioning is not a budget check and runs on no other path.
  - The first call pays LiteLLM's two admin calls (`/user/new`, `/key/generate`) or Agentgateway's list, create and re-list. A
    process that loses the race pays none.
  - Every later call pays one cache lookup.
- A key the gateway rejects as unknown or deleted is not re-created silently. The error surfaces (see Gateway errors),
  and re-provisioning is the operator action `UserKeyManager.forget(user_id)`.

### Gateway client and request coverage (requirement 3)

- `GatewayLiteLLM` (class, `cost/client.py`) is Agent Kernel's gateway-bound LiteLLM client. On every `completion` and
  `acompletion` it:
  1. resolves the user id from the current run's published principal (see Attribution)
  2. sets `api_key` to `UserKeyManager.key_for(user_id)` and `api_base` to `gateway.base_url`
  3. merges `gateway.attribution_headers(...)` over the caller's `extra_headers`, so Agent Kernel's keys win. The
     user's key, the gateway's address and Agent Kernel's attribution metadata also always replace any the caller
     passed, so a framework's own key can never reach the gateway
  4. turns an error response from the gateway into a `GatewayError`, chained from the original (see Gateway errors)
- Everything is computed per call from context: `Session.current()`, its principal, `Agent.current()` and the run's
  request id. It never comes from a global: `litellm.api_key` and `litellm.headers` are process-wide and shared by
  concurrent runs, so Agent Kernel never sets them.
- A call outside a run (thread naming, before `Runtime`) passes `user_id` and `session_id` explicitly.
- A call with neither run context nor an explicit `user_id` fails closed. It raises `GatewayAttributionError` and is
  not sent. Every call needs a user's key, so no call can be sent unattributed, and falling back to a shared key would
  charge one user's spend to another budget. Known paths without context, documented:
  - CrewAI sync tools run in an executor that drops context (`research/framework-bindings.md`), so a tool's own LLM
    call there must pass `user_id` explicitly
  - `AnalyzeAttachmentsTool` invoked from such a tool
- Agent Kernel's own LiteLLM calls (multimodal description and analysis, thread naming) use `GatewayLiteLLM` when
  `cost` is configured, and unchanged `litellm` otherwise.
- Framework bindings: thin per-framework classes over each framework's own LiteLLM seam, so the key and headers are set
  per call (`research/framework-bindings.md`).
  - Each lives in `framework/<fw>/cost.py` and is exported next to its `*Module`. `framework/` imports `cost/`; `cost/`
    never imports `framework/`.
  - Candidates are openai-agents, google-adk, smolagents, crewai, MAF and LangChain/LangGraph.
  - The research verified per-call **headers** at older locked versions: google-adk 2.8.0, crewai 1.15.18 and MAF
    1.24.0, where `uv.lock` now has 2.13.0, 1.15.28 and 1.26.0.
    - spec.md re-verifies each seam at the locked version, and verifies that it can also set the **API key** per call.
    - A framework whose seam cannot set the key per call gets no binding, and that is documented.
  - Pydantic AI and Claude Agent SDK have no LiteLLM seam. spec.md verifies whether a per-run `Authorization` header
    from a `run_options` factory overrides the key the client was built with. If it does not, these frameworks are
    documented as unsupported.
- Coverage rule, documented and added to the bundled `ak-build` / `ak-add-capabilities` skills: with `cost` configured,
  every LLM call goes through `GatewayLiteLLM` or a binding. A call that bypasses the gateway is not metered or budgeted.
  Realtime voice runs are outside it (see Non-goals).

### Attribution and request id

- User id (decision 1): `{issuer}|{subject}` from the run's published principal, and nothing else.
  - The issuer is `principal.namespace`: the OIDC issuer URL, `static`, a Slack team id. Only the anonymous principal
    has no namespace (`core/model.py:451-454`), and it maps to `anonymous` (below), so a signed-in id always has both
    parts. This keys a user on namespace and subject, as core's ownership checks do.
  - Example: `https://login.example.com/|user-123`.
  - A request body, run options or headers cannot set it, and a `user_id` in a chat body is already a 400 (#603).
  - The same subject under two issuers is two users, with two keys and two budgets.
  - Messaging and realtime principals give `{team or tenant id}|{sender id}`, so each sender gets their own key.
  - The id is passed to the gateway verbatim as the user (LiteLLM `user_id`, Agentgateway `metadata.user`). Only the
    key alias is hashed (see LLM gateway).
- Anonymous runs (decision 2): the anonymous principal maps to the fixed user id `anonymous`. It is one shared user,
  key and budget for all anonymous traffic. It cannot collide with a signed-in user, whose id always contains `|`.
  - With a `cost` block and no `identity` block, every caller is anonymous and shares that one key and budget. Startup
    logs one warning saying so, and nothing else changes.
- Session id: the session id. Agent: `agent.name`, optional (absent outside a run).
- Request id, the only `Runtime` change:
  - `Runtime.run` and `Runtime.stream` gain `request_id: str | None = None`. It is threaded along the principal's path:
    `ChatService.execute*` → `AgentHandler.run*` → `AgentService.run_multi` / `stream_multi` (`core/service.py:268`,
    `:286`).
  - It is published under a reserved `ak.request_id` key and read through `session.get_request_id()`.
  - A run without one gets `uuid4().hex`.

### Budgets (requirements 2, 5 and 6)

- The default budget comes from `cost.budget.default` and is set when a user is created: on the LiteLLM user, or on the
  Agentgateway key. With no default, a user is created without a budget (unlimited) until one is set through the
  route.
- Agent Kernel performs no budget check before, during or after a run: no pre-hook and no `Runtime` check. The gateway
  enforces budgets on each call.
- `CostRESTRequestHandler` (extends `AuthorisedRESTRequestHandler`, `api/handler.py:67`, so it requires an `identity`
  block) serves `PUT /api/v1/cost/budgets` with body `{user_id, max_budget, duration}`.
  - `user_id` is the full `{issuer}|{subject}` form, in the body: it contains `/` and `:`, which a path segment cannot
    hold.
  - Order of checks:
    1. the body shape is validated (400)
    2. `BudgetChangeAuthorizer.authorize(principal, change)` runs (403 on denial, with its message)
    3. `UserKeyManager.key_for(user_id)` provisions the user if they have no key
    4. `gateway.update_budget` writes the new budget
  - Responses:
    - 200 echoes the stored budget. It never contains the key.
    - A gateway admin failure is a 500 `Internal server error`, logged (decision 10, Gateway errors).
    - No `cost` block, or a gateway without `user_budgets`, is a 404.
  - Every change is logged with the acting principal, the user id and the old and new budget. The key is never logged.
- `BudgetChangeAuthorizer` ABC: `authorize(principal, change: BudgetChange) -> Decision`. It reuses the existing
  `Decision(allowed, reason)` from `identity/authz/`, and a denial's `reason` is the 403 message.
  - One method covers both who may change a budget and whether the change is acceptable, such as a ceiling.
  - Selected **only** by dotted path (`budget.authorizer`). There is no built-in rule: requirement 2 leaves the rule to
    the implementer.
  - With no authorizer configured, every change is a 403.

### Gateway errors (requirement 8, decisions 4 and 10)

- A gateway's error on a model call is never pre-empted, retried (except Agentgateway's first-call 401) or rewritten.
  It reaches the caller with its own message, `{"error": "<the gateway's message>"}`.
  - This covers a budget refusal or anything else the gateway answers with an error status.
  - LiteLLM's budget refusal, for example, reads `ExceededBudget: User=<id> over budget. Spend=…, Budget=…`.
- `GatewayLiteLLM` raises `GatewayError(status_code, message)`, chained from the client exception. `message` is the
  gateway's own error text, read by `gateway.error_from`. Any occurrence of the user's key in it is replaced with
  `[redacted]` before it leaves the client.
- One seam carries it through every adapter: `ErrorUtil`. All 14 adapter catch sites already call
  `user_facing_error_message(e)` (see Motivation).
  - `GatewayError` lives in core (`core/util/error_util.py`), so core's error seam and the chat surfaces recognise it
    without importing `cost/`.
  - `ErrorUtil` walks the error's `__cause__` / `__context__` chain, cycle-safe, because frameworks wrap LiteLLM's
    exceptions.
  - If it finds a `GatewayError`, it re-raises that error instead of formatting a message. So no adapter changes.
  - Only `cost/` raises a `GatewayError`. Without a `cost` block nothing is ever found, so `ErrorUtil` behaves as today
    with no config read.
- An admin-API failure is internal, never relayed (decision 10). This covers key provisioning, budget changes and
  usage reads:
  - It raises `GatewayAdminError`, which lives in core beside `GatewayError`. It keeps the gateway's status and text
    for logging, and its message is always `Internal server error`.
  - The component that gives up on it logs it once at ERROR: the operation, the gateway's status and text, and the
    user id. Keys are redacted, as for `GatewayError`.
  - `ErrorUtil` re-raises it as it does a `GatewayError`. Every surface then answers 500 with
    `{"error": "Internal server error"}`: the chat surfaces through their existing `except Exception` branch, and both
    cost routes.
  - Gateway administration details never reach an end user: no admin authentication failure, admin error text or
    admin URL.
- Each surface reports the `GatewayError` with the gateway's status and message:
  - The REST presentation wrappers answer `{"error": message}` with the gateway's status. This uses the existing error
    body (`core/chat_service.py:394`) and a new `GatewayError` branch beside the `ValueError` / `PermissionError` ones.
  - A streamed run yields one `StreamChunk(error=message, done=True)`.
  - The queue pipeline carries the status and body through the response store as it does for any record.
  - Messaging integrations keep their platform rule: `deliver_error` with the adapter's generic message for any status
    of 400 or more. The gateway's text is logged. Documented.

### Usage (requirements 4 and 9, decisions 3, 5 and 11)

- Python API: `CostManager.usage(*, user_id=None, session_id=None, request_id=None, start=None, end=None, limit=None,
  cursor=None) -> UsageReport`, async, with a sync twin `usage_sync`.
  - It needs at least one of the three ids (`ValueError` otherwise). Filters combine with AND.
  - It calls `gateway.fetch_usage` and raises `UnsupportedCapabilityError` for a filter outside
    `capabilities.usage_filters`.
  - It answers for **any** user: it is a server-side API, and the application decides who may call it.
- Paging (decision 11), the house listing convention (`core/util/pagination.py`):
  - Each call reads at most one gateway page. `limit` is clamped to 1–200 rows, default 50 (`clamp_limit`).
  - The report carries `next_cursor`, `None` on the last page. The caller passes it back as `cursor`, with the same
    filters and `limit`.
  - The cursor is Agent Kernel's own and opaque. It pins the window (`start`, `end`) the first page resolved and holds
    the adapter's position in it. With a cursor, `start` and `end` come from it, so every page reads the same window.
    A cursor that does not decode is a `ValueError` (400).
  - The filters are sent again with every page, so a cursor can never widen a query.
  - The totals cover the page's rows. A caller that wants a window's totals sums the pages.
    - Agentgateway pages by a keyset cursor, so the sum is exact.
    - LiteLLM pages by offset and writes spend logs in batches, so a row written late inside the window can shift a
      page. Its sums are best effort. Documented.
- REST: `CostRESTRequestHandler` also serves
  `GET /api/v1/cost/usage?session_id=&request_id=&start=&end=&limit=&cursor=`.
  - It reports **only the caller's own usage**. The user filter is always the caller's id (`{issuer}|{subject}`) and
    cannot be widened:
    - a `user_id` parameter naming anyone else is a 403
    - a session belonging to another user returns none of that user's rows, because the user filter is always applied
  - Anonymous callers get the inherited 401, even though anonymous traffic has a user id.
  - `start` and `end` are ISO 8601, read as UTC without a zone. They default to the start of the current UTC month and
    now. `start` after `end` is a 400.
  - Statuses: 400 for a bad parameter or a filter the gateway does not support (a `request_id` on LiteLLM), 401, 403,
    404 without a `cost` block, 500 when the gateway fails (logged, decision 10). Never a 200 with zero totals in place
    of an error.
- `ModelUsage` (Pydantic), the normalised row:
  - `user_id`, `session_id`, `agent_id` and `request_id`, each `str | None`
  - `model`
  - `input_tokens`, `output_tokens` and `cached_input_tokens`, each `int | None` and never estimated
  - `cost` (`Decimal | None`), `currency`, `timestamp`
- `UsageReport`: the query, `currency`, the totals (`cost`, tokens), the `unpriced_requests` count, the `rows` and
  `next_cursor`.
  - Totals are summed from the page's rows, as the gateway reported them.
  - A missing cost stays `None` and is counted as unpriced, never as 0.
  - The REST route and the Python API return the same shape.
- Nothing is persisted. Agent Kernel holds no usage records.

### Wiring

- `CostManager`, a process-wide singleton:
  - `get()` returns `None` without a `cost` block. `reset()` is for tests.
  - It owns the gateway, the `UserKeyManager` and the authorizer, and serves `usage`.
- `CostRESTRequestHandler` serves both cost routes. It is mounted by the application, the schedule and thread
  convention: `RESTAPI.run(handlers=[AgentRESTRequestHandler(), CostRESTRequestHandler()])`. It is exported lazily,
  because it is the package's only FastAPI module.
- Package: `agentkernel/cost/`, holding:
  - `gateway/`
  - `keys/` (manager, store and backends)
  - `client.py`, `errors.py`, `budget.py`, `model.py`, `manager.py`, `handler.py`, `testing.py`
- Core never imports `cost/`. The errors core must recognise live in core.

| ABC | Factory | Built-ins | Contract suite |
|---|---|---|---|
| `LLMGateway` | `LLMGatewayFactory` | `litellm`, `agentgateway` | `LLMGatewayContract` |
| `UserKeyStore` | `UserKeyStoreFactory` | `in_memory`, `redis`, `valkey`, `dynamodb` | `UserKeyStoreContract` |
| `BudgetChangeAuthorizer` | dotted path only | none | `BudgetChangeAuthorizerContract` |

```mermaid
graph LR
  FW[Framework bindings / AK own calls] --> CL[GatewayLiteLLM]
  CL -->|key_for user| KM[UserKeyManager]
  KM --> KS[(UserKeyStore)]
  KM -->|create / revoke| GW[LLMGateway adapter]
  CL -->|call + user key + headers| GWY[(LLM gateway)]
  GWY -.->|error, preserved| CL
  R[PUT /cost/budgets, GET /cost/usage] -->|authorize| BA[BudgetChangeAuthorizer]
  R --> KM
  R -->|update_budget / fetch_usage| GW
  API[CostManager.usage] -->|fetch_usage| GW
  GW -->|admin API| GWY
```

### Errors

| Condition | Behaviour |
|---|---|
| Budget exceeded, key blocked, or any other gateway error on a model call | `GatewayError`: the gateway's status and `{"error": "<its message>"}`; a stream ends with one error chunk carrying the message (Gateway errors) |
| Key creation fails on a user's first call | `GatewayAdminError`: 500 `Internal server error` on every surface; the gateway's status and text are logged with the user id, never the key. The record stays pending and is sent again on the next call |
| Agentgateway answers 401 to a key created seconds ago | Retried once after a short wait (writes apply asynchronously); a second 401 surfaces |
| Concurrent first calls for one user | One value wins in the store; only the winner calls the gateway; the others use the stored value (User keys) |
| Call with no run context and no explicit user | `GatewayAttributionError`; the call is not sent |
| Key store unreachable | The call fails; no key is created without a store to keep it |
| Usage read fails | `UsageRetrievalError`, a `GatewayAdminError` (500 on the route, logged); never an empty report |
| Unsupported filter or operation | `UnsupportedCapabilityError`: 400 on `GET /cost/usage`, 404 on `PUT /cost/budgets` (a gateway without `user_budgets`); `AKConfigError` at startup when config needs it |
| Usage route asked for another user | 403 |
| Budget change refused by the authorizer | 403 with its message; nothing written |
| Budget change rejected by the gateway | 500 `Internal server error`; the gateway's error is logged; budget unchanged |

### Security

- User keys:
  - encrypted at rest
  - never logged, never in an exception message (redacted from gateway errors), never returned by any API
  - sent only to `gateway.base_url` and, as the record being written, to `gateway.admin_url`
- The admin key is used only for user and key creation, revocation, budget updates and usage reads. Model calls use
  the user's key.
- The user is identified by the key the gateway issued, not by a header, so a client cannot spend under another user.
- Budgets change only through the authorizer. Without one, nobody can change a budget.
- The usage route shows a caller only their own usage. Wider reads are the Python API's, under the application's
  control.
- Agentgateway's admin API has no authentication:
  - The deployment must keep `admin_url` on a private network, documented as an operator requirement.
  - Agent Kernel warns at startup when `admin_url` is plain `http` to a host other than this machine, reusing
    `ServiceHttp.is_plain_to_another_host` (`identity/http.py:44`).
  - The logs API returns every user's rows to whoever reaches the admin port. The usage route always filters to the
    caller, but the port itself must stay private, which the previous point already requires.

### Testing

- Each built-in subclasses its contract:
  - `LLMGatewayContract` for `litellm` and `agentgateway`, over a recorded or mocked admin API
  - `UserKeyStoreContract` for each backend
- Key manager:
  - two workers racing on a first call store one value and make one gateway create
  - the cache is hit after the first call
  - a store failure creates nothing
  - a pending record is sent again before use and ends with one live key: LiteLLM's `/key/info` finds the earlier
    send, and Agentgateway's list-and-converge leaves one record
  - nothing is revoked on any provisioning path
- Attribution:
  - `{issuer}|{subject}` and `anonymous`
  - a client cannot set the user
- Gateway errors:
  - a refusal wrapped by each framework's own exception still reaches the caller with the gateway's status and message
  - the key is redacted from the message
  - streams end with the message
  - without `cost`, messages are unchanged
  - an admin failure (provisioning, budget change, usage read) reaches every surface as 500 `Internal server error`,
    and the gateway's status and text appear only in the log
- Client and bindings:
  - the key and headers are set per call from context, never shared between concurrent runs
  - Agent Kernel's header keys, the user's key, the gateway's address and the attribution metadata win over the
    caller's
  - one context test per binding, at the locked version
- Agentgateway:
  - the startup checks: 409 without `apiKey`, storage not `hybrid`, and the log store not running (usage dropped
    with a warning)
  - the first-call 401 retry happens once, and only for a new key
  - usage over recorded `/api/logs/search` answers: the user, session and request filters, one page per call with
    `nextCursor` as the next cursor, and an unknown-field rejection read as `UsageRetrievalError`
- Routes:
  - budgets: 400, 401, 403 (no authorizer, and a denying one), 404, 500 with no gateway text, plus provisioning on
    first change
  - usage: the caller's own usage only (403 for another user, and another user's session yields nothing), 400 for
    `request_id` on LiteLLM, the default window, `limit` clamped, `next_cursor` round-trip, 401, 404 and 500 with no
    gateway text
- Python usage API: user and session filters, a request filter raising on `litellm` and working on `agentgateway`,
  failures raising, unpriced rows, one gateway page per call.
- `Runtime`: `request_id` is threaded and minted; no budget check exists on any path.

## Non-goals

- Langfuse as a built-in: its gateway keys are created only in its UI, with no API (`research/gateways.md`). It can be
  a bring-your-own `LLMGateway` that declares what it supports.
- Agentgateway in Kubernetes mode: runtime key creation is not documented there.
- Any budget check in Agent Kernel (requirements 5 and 8). The first design's run meter, pre-hook check, fallback
  budget policy, spend ledger and `on_error` policy are removed.
- Any usage store, and any client-side emulation of a filter the gateway lacks (requirement 7).
- Usage by request id on LiteLLM (decision 3).
- Pricing, markup and currency conversion: cost is the gateway's figure.
- A per-user budget map in config. Overrides go through the budget route.
- Reading another user's usage over REST (decision 5). That is the Python API's.
- Building or operating the gateway itself.
- Window-wide usage totals in one call. Totals cover a page (decision 11).
- Realtime voice runs (OpenAI realtime, ADK live). They connect to the model directly, so with `cost` configured they
  are not metered, budgeted or attributed. Documented in the coverage rule; a later change may route them.

## Open questions

- None. All eleven are decided (see Decisions from review). The run against real gateways, listed under LLM gateway,
  comes first in plan.md (iteration 1.1), before the key-provisioning design is final.
