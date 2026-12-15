# #954: Pluggable cost management through an LLM gateway — Implementation Spec

Detailed design for [design.md](design.md), the requirements source. A new `agentkernel/cost/` package provisions one
gateway key per user and holds it encrypted. It sends every LLM call it reaches through the configured gateway with that
key, changes a user's budget behind an implementer-supplied authorizer, and reads usage back from the gateway. Core
changes are limited to three things:

- a request id published on the session
- a `GatewayError` (a model call refused) and a `GatewayAdminError` (an admin call failed) that the shared error seam
  lets through instead of flattening
- one error branch per chat surface

Every gateway-specific behaviour lives behind the `LLMGateway` ABC. LiteLLM Proxy and Agentgateway 1.8.x standalone ship
first.

Line numbers below are from `feature/954-pluggable-cost-management-2` at `ab6842a65`. Paths are under
`ak-py/src/agentkernel/` unless stated. LiteLLM paths are under `ak-py/.venv/lib/python3.13/site-packages/litellm/`
(SDK 1.105.7). Agentgateway paths are under `crates/agentgateway/src/` at tag `v1.8.1` (`b22a72a0`).

**Verified against running gateways** (plan.md iteration 1.1, [research/gateway-verification.md](research/gateway-verification.md)): LiteLLM 1.105.7 and Agentgateway v1.8.1.
One answer contradicted the first draft: Agentgateway's collection `PUT` creates a new record every time. Its
`create_user_key` is therefore made idempotent by listing and converging (`AgentgatewayGateway` below), as decided on
review.

## Design

### Package layout

```
agentkernel/cost/
├── __init__.py          # lazy exports (PEP 562 _LAZY_EXPORTS + TYPE_CHECKING mirror)
├── errors.py            # UnsupportedCapabilityError, UsageRetrievalError (a GatewayAdminError), GatewayAttributionError
├── model.py             # Budget, BudgetChange, UserKey, KeyRecord, UsageQuery, ModelUsage, UsageReport, Attribution
├── attribution.py       # AttributionResolver
├── gateway/
│   ├── __init__.py
│   ├── base.py          # LLMGateway ABC, GatewayCapabilities, LLMGatewayFactory
│   ├── litellm.py       # LiteLLMGateway
│   └── agentgateway.py  # AgentgatewayGateway
├── keys/
│   ├── __init__.py
│   ├── store.py         # UserKeyStore ABC, UserKeyStoreFactory
│   ├── in_memory.py     # InMemoryUserKeyStore
│   ├── redis_like.py    # _RedisLikeUserKeyStore
│   ├── redis.py         # RedisUserKeyStore
│   ├── valkey.py        # ValkeyUserKeyStore
│   ├── dynamodb.py      # DynamoDBUserKeyStore
│   └── manager.py       # UserKeyManager
├── budget.py            # BudgetChangeAuthorizer ABC, BudgetChangeAuthorizerFactory
├── client.py            # GatewayLiteLLM
├── manager.py           # CostManager
├── handler.py           # CostRESTRequestHandler (the package's only FastAPI module; lazily exported)
└── testing.py           # LLMGatewayContract, UserKeyStoreContract, BudgetChangeAuthorizerContract (imports pytest; not exported)
```

Coupling:

- `cost/` imports `core/`, `secret/` and `identity/` (the cipher, `Decision`, `ServiceHttp`, `AuthorisedRESTRequestHandler`'s
  base through `api/handler.py`, in `handler.py` only).
- `core/` imports `cost/` only lazily, at its own LLM calls (the two multimodal call sites), through
  `GatewayLiteLLM.if_enabled()`, which checks for a `cost` block before importing `cost.manager` (and so `httpx`); the
  precedent is `core/tool.py`'s in-method import of `integration/`. `framework/<fw>/cost.py` imports `cost/client.py`
  lazily, so a framework module loads without the `cost` extra.

### Models (`cost/model.py`)

```python
class Budget(BaseModel):              # frozen
    max_budget: float = Field(gt=0)   # in the gateway's currency
    duration: str                     # in the gateway's own format; validated by LLMGateway.validate_duration

class BudgetChange(BaseModel):        # what the authorizer is asked about
    user_id: str
    budget: Budget
    current: Budget | None            # what the gateway holds now, when it can say; None otherwise

class Attribution(BaseModel):         # frozen; built per call
    user_id: str
    session_id: str | None
    agent_id: str | None
    request_id: str | None

class UserKey(BaseModel):             # what create_user_key returns
    key: SecretStr                    # repr/str never show the value
    alias: str

class KeyRecord(BaseModel):           # what UserKeyStore holds per user (encrypted as a whole)
    key: SecretStr
    alias: str
    active: bool                      # False until the gateway has accepted the key
    def to_plaintext(self) -> bytes: ...          # json.dumps({"key": key.get_secret_value(), "alias", "active"})
    @classmethod
    def from_plaintext(cls, data: bytes) -> "KeyRecord": ...

class UsageQuery(BaseModel):
    user_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    start: datetime                   # UTC, inclusive
    end: datetime                     # UTC, exclusive
    limit: int = DEFAULT_PAGE_SIZE    # rows per page; clamp_limit -> 1..MAX_PAGE_SIZE (core/util/pagination.py:13-17, :43)
    position: str | None = None       # the adapter's own place in the window, from UsageCursor; None for the first page

class UsageCursor(BaseModel):         # Agent Kernel's cursor: the window of the first page and the adapter's position
    start: datetime
    end: datetime
    position: str
    def encode(self) -> str: ...      # base64url of the JSON
    @classmethod
    def decode(cls, cursor: str) -> "UsageCursor": ...   # ValueError on anything that does not decode and validate
    # validator: at least one id; start < end; naive datetimes read as UTC

class ModelUsage(BaseModel):          # design.md "Usage"
    user_id: str | None; session_id: str | None; agent_id: str | None; request_id: str | None
    model: str | None
    input_tokens: int | None; output_tokens: int | None; cached_input_tokens: int | None
    cost: Decimal | None
    currency: str
    timestamp: datetime

class UsageReport(BaseModel):
    query: UsageQuery
    currency: str
    cost: Decimal                     # sum of priced rows
    input_tokens: int; output_tokens: int   # sums of reported counts; None counts add nothing
    unpriced_requests: int            # rows whose cost is None
    rows: list[ModelUsage]            # one gateway page
    next_cursor: str | None           # UsageCursor(query.start, query.end, next_position).encode(); None on the last page
    @classmethod
    def from_rows(cls, query: UsageQuery, currency: str, rows: list[ModelUsage], next_position: str | None) -> "UsageReport": ...
```

`UsageReport.from_rows` is the one place totals are summed and the one place a cursor is built. Every adapter returns
rows through it, with its next position or `None`. The totals cover the page (design.md decision 11).

### Attribution (`cost/attribution.py`)

```python
class AttributionResolver:
    ANONYMOUS_USER_ID: ClassVar[str] = "anonymous"

    @staticmethod
    def user_id_of(principal: Principal | None) -> str:
        # None or principal.is_anonymous -> "anonymous"
        # else f"{principal.namespace}|{principal.subject}"   (only the anonymous principal has no namespace)

    @classmethod
    def current(cls, *, user_id: str | None = None, session_id: str | None = None) -> Attribution:
        # Explicit user_id wins (calls outside a run). Else Session.current().get_principal().
        # session_id: explicit, else Session.current().id; agent_id: Agent.current().name if any;
        # request_id: Session.current().get_request_id() if any.
        # No session and no explicit user_id -> GatewayAttributionError (fail closed).
```

- The issuer part is `principal.namespace`. `Principal` has no `issuer` field; `namespace` holds the OIDC issuer
  (fields at `core/model.py:432-467`). `namespace` is `None` only on the anonymous principal (`:451-454`), which maps to
  `anonymous` first, so a signed-in id always has two parts. Namespace plus subject is the key core's ownership checks
  use; `provider` is left out.
- The id is used verbatim as the gateway's user. `LLMGateway.alias_for(user_id)` derives the key alias:
  `"ak-" + sha256(user_id).hexdigest()[:32]`. User ids contain `|`, `:` and `/`.

### Request id on the run (core)

- `core/base.py`:
  - add `REQUEST_ID_CACHE_KEY = "ak.request_id"` beside `PRINCIPAL_CACHE_KEY` (`:33`)
  - `Session._publish_run(principal, tool_filter, request_id: str | None = None)` (`:286`) sets it, or deletes it when
    `None`; `_unpublish_run` deletes it
  - add `Session.get_request_id() -> str | None`
  - the `ak.` prefix makes it unwritable from application code, as for the principal (`KeyValueCache.RESERVED_PREFIX`)
- `core/runtime.py`:
  - `Runtime.run(..., principal=None, request_id: str | None = None)` (`:588`) and `Runtime.stream(...)` (`:647`)
  - `_admit` and `_publish` (`:521`) pass the id down to `session._publish_run`
  - a `None` id becomes `uuid4().hex` there, so every run has one
- `core/service.py`: `run_multi` (`:268`) and `stream_multi` (`:286`) gain `request_id: str | None = None` and forward it.
- `core/chat_service.py`:
  - `AgentHandler.run_sync`, `run_async`, `run_stream_sync` and `run_stream_async` (`:302-339`) gain `request_id` and
    forward it
  - `execute`, `execute_sync`, `execute_stream` and `execute_stream_sync` (`:496-617`) pass
    `getattr(req, "request_id", None)`
  - `BaseChatRequest` is `extra="allow"` (`core/model.py:692`) and `request_id` is already a known field
    (`chat_service.py:153`), so nothing reaches the agent
- `pipeline/agent_runner.py`: `_resolve_request_metadata` (`:366-390`) resolves the id from the attribute or the body.
  When the body has none, the runner now also sets it on the body, so the run gets the id the queue carries.
- The realtime pool keeps calling `_publish_run(principal, filter)` without one. A realtime call has no request id, and
  realtime calls are outside the gateway path (design.md, Non-goals: realtime voice runs).

### `GatewayError`, `GatewayAdminError` and the error seam (core)

Both live in core, because core's error seam and the chat surfaces must recognise them without importing `cost/`:

```python
# core/util/error_util.py
class GatewayError(Exception):
    """An error the LLM gateway answered a model call with: its HTTP status and its own message (design.md decision 4)."""
    def __init__(self, status_code: int, message: str): ...
    def __str__(self) -> str: return self.message

class GatewayAdminError(Exception):
    """An admin-API call that failed (design.md decision 10). The detail is for logs only; users see the message."""
    MESSAGE: ClassVar[str] = "Internal server error"
    def __init__(self, operation: str, status_code: int | None, detail: str):
        super().__init__(self.MESSAGE)           # args hold only MESSAGE: repr, tracebacks and wrappers never carry the detail
        self.operation, self.status_code, self.detail = operation, status_code, detail   # public; detail has keys redacted
    def __str__(self) -> str: return self.MESSAGE

class ErrorUtil:
    @staticmethod
    def gateway_error(error: BaseException) -> GatewayError | GatewayAdminError | None:
        # Walk error, error.__cause__, error.__context__ breadth-first, with a seen-set (cycle-safe), at most 20 links.
```

- `GatewayAdminError` is not a `GatewayError`, so nothing ever relays its status or detail. Application code that
  catches one, `UsageRetrievalError` included, reads `.operation`, `.status_code` and `.detail`.
- `user_facing_error_message(e)` (`error_util.py:76`) gains one step before formatting: if
  `ErrorUtil.gateway_error(e)` finds either, it is re-raised (`raise found from e`).
  - All 14 adapter catch sites call this function (for example `framework/openai/openai.py:280`), so a gateway error
    leaves every adapter's `run` and `resume` without any adapter change.
  - The adapters' `finally` blocks (`context.reset()`) still run.
  - Only `cost/` raises either error, so without a `cost` block nothing is ever found and behaviour is unchanged
    without a config read.
- A `GatewayAdminError` needs no new status branch on any surface:
  - On a non-streamed run, the adapter's `user_facing_error_message` re-raises the `GatewayAdminError` itself, so the
    existing `except Exception` branches answer 500 `{"error": "Internal server error"}` (`chat_service.py:837-839`,
    `:861-863`).
  - On the stream paths, AG-UI and the streaming route, `error_text` gives the same text whatever wraps it, and the
    streaming route answers 500 (`api/handler.py:198-199`).
- `ErrorUtil.error_text(e) -> str` returns, from anywhere in the chain, a `GatewayError`'s message or
  `GatewayAdminError.MESSAGE`; else `str(e)`. It never formats the outer exception when either is found, because a
  framework's wrapper may print its cause. The streaming error paths use it in place of `str(e)`:
  - `execute_stream` and `execute_stream_sync` (`chat_service.py:575`, `:610`)
  - `process_stream_chat_async` and `process_stream_chat_sync` (`:890`, `:926`)
  - AG-UI's `RunErrorEvent(message=str(e))` (`integration/agui/handler.py:381`)
  - the streaming route's `Streaming failed: {str(e)}` (`api/handler.py:199`)
- A `GatewayError` branch, `status = e.status_code`, body `{"error": e.message}` through the existing
  `ResponseBuilder.build_response(..., error=e)` (`chat_service.py:394`), goes before `except Exception` in:
  - `process_chat_request` and `process_async_chat_request` (`chat_service.py:826-840`, `:852-864`)
  - `AgentThreadRequestHandler._run_with_recording` (`integration/thread/thread_chat.py:141-155`)
  - the streaming route mapping in `api/handler.py:193-200` (an `HTTPException` with the gateway's status, for a
    refusal raised before the stream opens)

  The status is clamped to the 400–599 range; anything else becomes 502.

### LLM gateway (`cost/gateway/base.py`)

```python
class GatewayCapabilities(BaseModel):          # frozen
    user_keys: bool = False                    # creates a per-user key with a value Agent Kernel generates
    user_budgets: bool = False
    usage_filters: frozenset[Literal["user", "session", "request"]] = frozenset()
    def derive(self, **update) -> "GatewayCapabilities": ...   # the SandboxCapabilities pattern

class LLMGateway(ABC):
    capabilities: ClassVar[GatewayCapabilities]
    def __init__(self, config: "_CostGatewayConfig"): ...      # explicit settings; never reads AKConfig in methods
    @property
    def instance_capabilities(self) -> GatewayCapabilities: ...  # class value, possibly narrowed at startup

    # model calls
    @abstractmethod
    def route(self, model: str) -> tuple[str, str]: ...         # (LiteLLM model string, api_base)
    @abstractmethod
    def attribution_headers(self, attribution: Attribution) -> dict[str, str]: ...
    def attribution_body(self, attribution: Attribution) -> dict[str, Any]: return {}   # extra completion kwargs
    @abstractmethod
    def error_from(self, error: BaseException) -> GatewayError | None: ...

    # admin: synchronous; a coroutine calls them through asyncio.to_thread
    def startup_check(self) -> None: ...                        # default no-op
    def alias_for(self, user_id: str) -> str: ...               # concrete, shared
    def validate_duration(self, duration: str) -> None: ...      # raises ValueError
    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey: raise UnsupportedCapabilityError   # idempotent for the same key
    def converge_user_key(self, user_id: str, key: str) -> None: ...   # default no-op; removes duplicate records of an active key
    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget: raise UnsupportedCapabilityError
    def current_budget(self, user_id: str, key: str) -> Budget | None: return None
    def revoke_user_key(self, user_id: str) -> None: raise UnsupportedCapabilityError
    def revoke_key_value(self, user_id: str, key: str) -> None: raise UnsupportedCapabilityError   # only that key; another under the alias stays
    def fetch_usage(self, query: UsageQuery) -> UsageReport: raise UnsupportedCapabilityError
    def close(self) -> None: ...
```

- Admin calls are synchronous and go through one `httpx.Client` per gateway instance, kept for its life. This is the
  pattern `AuthZENAuthorizer` and `RFC8693TokenExchanger` use. A coroutine reaches the admin calls through
  `asyncio.to_thread`. A synchronous core keeps them usable from sync code that runs while an event loop is running:
  `run_async_sync` calls `loop.run_until_complete` (`core/util/async_bridge.py:42`), which raises there. The client
  settings:
  - `base_url=admin_url or base_url`, `timeout=10.0`, `follow_redirects=False`
  - `cookies=ServiceHttp.no_cookies()` (`identity/http.py:18`)
  - the admin key, when set, as `Authorization: Bearer`. A gateway whose admin API takes no credential sets
    `takes_admin_key = False` (Agentgateway): no admin key is read or sent, the secret `admin_key_key` names is never
    read, and an explicit `admin_key` is ignored with a warning, so a key left from another gateway goes nowhere
  - A non-2xx answer, or no answer, becomes `GatewayAdminError(operation, status, detail)` through a shared
    `_raise_for_status` on the base. The detail is read from `{"error": {"message": ...}}`, `{"error": "..."}` or
    `{"detail": ...}`; a body that is not JSON as its text (Agentgateway answers its errors in plain text); else the
    HTTP reason phrase.
  - The admin key and any user key are redacted from the detail, which is then cut at 500 characters, so a cut never
    leaves part of a key. Every key's spans are found in the original text and overlapping spans are redacted as one,
    so a key inside another key leaves no part of either.
  - A 2xx answer that does not parse into the shape the adapter reads (not JSON, a missing field) becomes the same
    error, through `_reading`, with `unreadable answer: ...` as its detail. It is never left a `ValueError`, which the
    routes answer as the caller's 400.
  - An adapter may handle an expected answer itself, such as LiteLLM's 409 "already exists".
  - **Logging:** the component that gives up on the error logs it once at ERROR: `UserKeyManager` for provisioning,
    `CostManager` for budget changes and usage. It logs the operation, the status, the detail and the user id.
    `_raise_for_status` does not log, so an answer the adapter handles is never logged as an error.
- `LLMGatewayFactory.create(config) -> LLMGateway` has the `core/util/factory.py` shape:
  - `litellm` and `agentgateway` behind `require_extra("cost", ...)`
  - else `resolve_dotted(type, base=LLMGateway)` handed the whole `gateway` block (its own settings in `model_extra`)
  - else `AKConfigError`
- The factory checks, at construction:
  - the configuration against `instance_capabilities`: no `user_keys` → `AKConfigError`; `budget.default` set without
    `user_budgets` → `AKConfigError`
  - `budget.default.duration` through `validate_duration`, as an `AKConfigError` naming `cost.budget.default.duration`
  - `admin_url` through `ServiceHttp.is_plain_to_another_host`, warning once (`identity/http.py:31`)

#### `LiteLLMGateway` (`cost/gateway/litellm.py`)

```python
capabilities = GatewayCapabilities(user_keys=True, user_budgets=True,
                                   usage_filters=frozenset({"user", "session"}))
```

| Operation | Call | Source |
|---|---|---|
| `route(model)` | `("litellm_proxy/" + model, base_url)` | LiteLLM's proxy provider |
| `create_user_key` | `POST /user/new` `{user_id, auto_create_key: false, max_budget?, budget_duration?}`; a 409 `User with id <id> already exists` is accepted (`internal_user_endpoints.py:288-291`). Then `POST /key/generate` `{user_id, key_alias, key}` | `proxy/_types.py:1939`, `:1299`, `:1341`; `internal_user_endpoints.py:220-223`, `:290`, `:309`; `key_management_endpoints.py:1489-1502` |
| re-sent key | the key row is an upsert with an empty `update` (`proxy/utils.py:5666-5674`), so a re-send never fails on the token: it answers 200 (a no-op, also when concurrent senders pass the alias check together, and a token another user holds is left as it is) or 400 alias taken (`:7802`). On either → `GET /key/info?key=<sha256 hex of the value>` (the hash keeps the key out of URLs and logs, `:4352`). `info.status == "active"` (one of `active`, `revoked`, `expired`, `deleted`, `:4456`, `:6476-6483`) and `info.user_id == user_id` is success; anything else re-raises the 400's error, or on a 200 raises `GatewayAdminError` saying LiteLLM does not hold the key active for the alias, the key redacted. Verified ([research/gateway-verification.md](research/gateway-verification.md) 4–6) | `key_management_endpoints.py:4346`, `:4456`; `proxy/schema.prisma:487` |
| custom keys disabled | a 403 `Custom API key values are disabled ...` → `GatewayAdminError` whose logged detail names `general_settings.disable_custom_api_keys` | `key_management_endpoints.py:490-503` |
| `update_budget` | `POST /user/update` `{user_id, max_budget, budget_duration}` | `internal_user_endpoints.py:1667`; `proxy/_types.py:2007` |
| `current_budget` | `GET /user/info?user_id=` → `user_info.max_budget`, `budget_duration` | `internal_user_endpoints.py:928` |
| `revoke_user_key` | `POST /key/delete` `{key_aliases: [alias]}` | `proxy/_types.py:1514` |
| `revoke_key_value` | `POST /key/delete` `{keys: [sha256(key)]}`: `keys` takes a key or its hash, so the value is in no request; 404 accepted | `key_management_endpoints.py` `delete_key_fn` |
| `fetch_usage` | `GET /spend/logs/v2?user_id=&session_id=&start_date=&end_date=&page=&page_size=<limit>&sort_by=startTime&sort_order=asc`. Dates `YYYY-MM-DD HH:MM:SS` UTC. One page per call: `page` is `int(position)`, 1 when `None`; the next position is `str(page + 1)` while `page < total_pages`, else `None`. `data` must be a list and `total_pages` a nonnegative integer, else the answer is unreadable. LiteLLM's bounds are inclusive and whole seconds, so rows outside `[start, end)` are dropped (a `startTime` without an offset is UTC); `data` and `total_pages` are required. Offset paging over batched spend-log writes, so page sums are best effort (design.md) | `spend_management_endpoints.py:2459`, `:2514`, `:2548-2556`, `:2661-2668`, `:3059` |
| `attribution_headers` | `x-litellm-session-id: <session>`, `x-litellm-spend-logs-metadata: {"ak_agent_id","ak_request_id"}` (JSON) | `litellm_pre_call_utils.py:84`, `:1322-1330` |
| `attribution_body` | not overridden (`{}`). The `x-litellm-session-id` header alone sets the session under both `missing_session_id` values. The SDK's `metadata=` kwarg never reaches the proxy ([research/gateway-verification.md](research/gateway-verification.md) 1–3) | |
| `error_from` | `error.body["message"]`, the envelope's `error` object as the SDK keeps it, with the status from `error.status_code`. No body (a connection error, an answer that is not the envelope) → `None`, so the error keeps its existing handling. Not `.response.json()`: LiteLLM's exceptions carry a synthetic response with no body, and `.message` is prefixed `litellm.<Type>: Litellm_proxyException -` (verified, [research/gateway-verification.md](research/gateway-verification.md) 14) | the OpenAI error envelope, `proxy_server.py:1919-1927` |
| `validate_duration` | `^\d+(s\|m\|h\|d\|w\|mo)$` | LiteLLM's `duration_parser` |
| `__init__` | an empty admin key (neither `admin_key` nor the secret `admin_key_key` names) → `AKConfigError`: every admin route needs the master key | |

- **Row mapping:**
  - `user` → `user_id`, `session_id` → `session_id`
  - `metadata.spend_logs_metadata.ak_agent_id` / `.ak_request_id` → `agent_id` / `request_id` (where the verification
    run found them, [research/gateway-verification.md](research/gateway-verification.md) 1–3)
  - `model_group or model` → `model`
  - `prompt_tokens` / `completion_tokens` → `input_tokens` / `output_tokens`
  - `cached_input_tokens` is `None`
  - `spend` → `cost`, in USD; a `spend` of 0 on a failed call stays `0`, not `None`
  - `startTime` → `timestamp`
  - Columns: `proxy/schema.prisma:703-731`.
- **Request filter:** a `request_id` in the query raises `UnsupportedCapabilityError` before any call (decision 3).
- **Forwarding (verified):** LiteLLM forwards `extra_headers` to the proxy for the `litellm_proxy/` provider. It does
  not forward the `metadata=` kwarg, so nothing relies on it.

#### `AgentgatewayGateway` (`cost/gateway/agentgateway.py`)

```python
capabilities = GatewayCapabilities(user_keys=True, user_budgets=True,
                                   usage_filters=frozenset({"user", "session", "request"}))
```

| Operation | Call | Source |
|---|---|---|
| `route(model)` | `("openai/" + model, base_url.rstrip("/") + "/v1")` | OpenAI-compatible LLM listener |
| `create_user_key` | `PUT /api/config/resources/llm.apiKey` `{"resources":[{"value":{"key", "metadata":{"name": alias, "user": user_id}, "budgets":[...]?}}]}` Made idempotent here, because the collection `PUT` matches on nothing: every call creates a new record, even with the same key, the same `metadata.name` or a sent `id`, and duplicate records split the budget counter. 1) `GET` the collection; if a record with `metadata.name == alias` exists, skip the create. 2) Else `PUT` the collection. 3) Always (also when step 1 skipped the create), `converge_user_key`. `budgets` in `value` is accepted and enforced ([research/gateway-verification.md](research/gateway-verification.md) 7–8) | `ui.rs:106-116`; `research/agentgateway-runtime-keys.md` |
| `converge_user_key` | `GET` the collection. If the oldest record for the alias (`createdAt`, then `id`) does not hold `key`, raise `GatewayAdminError` before deleting anything. Else `DELETE .../{id}` every other record for the alias holding the same `key`, so concurrent senders converge on one. A record holding another key is left for `revoke_user_key`. A `DELETE` answered 404 is success: two senders may delete the same duplicate. Deleting a duplicate of the same value is not a revoke: the key stays live | `ui.rs:108-116` |
| `update_budget` | find the id by listing `GET /api/config/resources/llm.apiKey` and matching `metadata.name == alias`, then `PUT .../llm.apiKey/{id}` with the whole record (key value, metadata, one budget named `ak-budget`). If the kept record holds another key than `key`, raise `GatewayAdminError` ("holds a different key") instead: the key was rotated since the caller read it, and the `PUT` would write the old key over the new one. A rotation after the `GET` deletes the id, so the `PUT` gets a 404 | `ui.rs:108-116` |
| `current_budget` | the kept record's `ak-budget` from the list: `limit.amount` and `window.rolling`, exactly as set. Not `/api/budgets/status`, which gives the window in milliseconds, amounts as strings, and one entry per duplicate record (verified) | `ui.rs:108-116` |
| `revoke_user_key` | list, match by alias, `DELETE .../llm.apiKey/{id}` | `ui.rs:112` |
| `revoke_key_value` | list, match by alias and `value.key == key`, `DELETE .../llm.apiKey/{id}`; 404 accepted | `ui.rs:112` |
| `fetch_usage` | `POST /api/logs/search` `{"timeRange":{"from","to"}` (RFC 3339 strings), "filters":{"attributes":{...}}, "includeAttributes": true, "limit": <limit>, "cursor": <position>}`. One page per call; the gateway's `nextCursor` is the next position. A `nextCursor` that is neither a string nor null makes the answer unreadable | `ui.rs:118`; `telemetry/log_store.rs:442-505`, `:617-622` |
| `attribution_headers` | `x-ak-session-id`, `x-ak-agent-id`, `x-ak-request-id` (each only when set) | operator mapping, design.md |
| `error_from` | as LiteLLM: `error.body["message"]`, no body → `None` (the same SDK path, verified for `openai/`, [research/gateway-verification.md](research/gateway-verification.md) 14); the status from `error.status_code`. A budget refusal is `429 {"error":{"message":"budget exceeded","type":"rate_limit_error","code":"budget_exceeded"}}`, the OpenAI envelope (verified) | |
| `validate_duration` | `^\d+(s\|m\|h\|d)$`, sent as `{"rolling": duration}` | per-key budgets |
| `__init__` | an empty `admin_url` → `AKConfigError`: `base_url`'s port serves the admin routes only behind the UI login ([research/gateway-verification.md](research/gateway-verification.md) 12) | |
| `startup_check` | see below | |

- **Budget record:** `{"name": "ak-budget", "limit": {"unit": "USD", "amount": max_budget}, "window": {"rolling":
  duration}, "onBudgetExceeded": "Block"}`. Keeping the name `ak-budget` keeps the usage counted so far.
- **Attribute filters:**
  - `agentgateway.user` matches an indexed column (`log_store.rs:970`)
  - `agentgateway.session`
  - `ak.request_id`, added by the operator's `accessLog.database.add` (`research/agentgateway-session-attribute.md`)
- **Row mapping:**
  - `attributes["agentgateway.user"]`, `["agentgateway.session"]`, `["agentgateway.group"]` and `["ak.request_id"]`
    → user, session, agent and request
  - `genAi.requestModel` → `model`
  - `usage.inputTokens` / `outputTokens` → tokens
  - `cached_input_tokens` is `None`: `UsageEntry` has no cached count (`log_store.rs:917-925`)
  - `cost` → `cost` (USD), `completedAt` → `timestamp`
- **`startup_check`:**
  1. `GET /api/config/resources/llm.apiKey`. A 409 whose body names `llm.policies.apiKey` → `AKConfigError`.
  2. `POST /api/logs/search {"limit": 1}`. A body containing `request log storage is not running` (`log_store.rs:85`)
     narrows `instance_capabilities` to no usage filters, with one warning. Any other HTTP error is logged as a
     warning and does not stop key provisioning; a later usage read reports a failure only if that read fails too.
     No answer at all is handled as in step 3.
  3. An unreachable gateway logs an error and is checked again on the first admin call.
- **First-call 401:** `GatewayLiteLLM` retries a call once after 2 s when the gateway answers 401 and
  `UserKeyManager.created_within(user_id, seconds=10)` is true: this process created the key, or found another
  process creating it, in that window. Writes apply asynchronously. Nothing else retries.
- **Version pin:** the logs API is undocumented. A new minor version is added after the contract suite passes against
  it. A 422 naming an unknown field (the request types are `deny_unknown_fields`, `log_store.rs:470`) is a
  `UsageRetrievalError` naming the gateway version.

### User keys (`cost/keys/`)

```python
class UserKeyStore(ABC):
    shared: ClassVar[bool] = True
    def __init__(self, cipher: CredentialCipher | None): ...   # shared store without a cipher -> AKConfigError
    def get(self, user_id: str) -> KeyRecord | None: ...         # decrypts; CredentialError on a tampered value
    def put_if_absent(self, user_id: str, record: KeyRecord) -> KeyRecord: ...   # returns what is stored; CredentialError if the winner is gone when read back
    def mark_active(self, user_id: str, key: str) -> bool: ...  # compare-and-swap; True when the store holds `key` active
    def delete(self, user_id: str) -> KeyRecord | None: ...     # read and removed in one step; returns what it removed
    # backends implement _read(key) -> bytes | None, _write_if_absent(key, bytes) -> bool,
    # _replace_if(key, expected, bytes) -> bool, _remove(key) -> bytes | None
```

- **Storage format:** the store key is `sha256(user_id)`. The value is `KeyRecord.to_plaintext()` encrypted with
  `CredentialCipher.encrypt(value, store_key)` (`identity/credential/store.py:85`). The store key is the associated
  data, so a value copied under another user does not decrypt. `to_plaintext` exists because Pydantic writes a
  `SecretStr` out as `**********`, so `model_dump_json()` would store the mask in place of the key.
- **Activation is a compare-and-swap.** `mark_active(user_id, key)` reads the stored bytes, checks the record holds
  `key`, and writes it back active only if the store still holds exactly those bytes (`_replace_if`); every seal takes a
  fresh nonce, so equal bytes are the same record. A `forget` or a new key written by another process between the read
  and the write is never undone. It returns True when the record is already active with the same key (another sender
  activated it), False when the record is gone or holds another key.
- **Cipher:** `CredentialCipher.from_config` (`:50`) reads `config.encryption_key` and names
  `identity.credentials.encryption_key` in its errors. It gains a sibling,
  `CredentialCipher.from_secret(name: str | None, field: str)`, which holds the body; `from_config` calls it with its
  own field. `UserKeyStoreFactory` calls `from_secret(config.encryption_key, "cost.key_store.encryption_key")`.
- **Backends:**
  - `InMemoryUserKeyStore` (`shared = False`): a class-level dict under a lock. Keyless it warns once.
  - `RedisUserKeyStore` and `ValkeyUserKeyStore` over `_RedisLikeUserKeyStore`:
    - `_write_if_absent` is `driver.set(key, value, nx=True)` (`core/util/driver/redis_like.py:139`)
    - `_replace_if` is a new `_RedisLikeDriver.set_if_equal(key, expected, value)`: one Lua script, `GET`, compare, `SET`
    - `_remove` is a new `_RedisLikeDriver.getdel(key)` (`GETDEL`, Redis 6.2 or later; the deployment modules ship
      Redis 7 and Valkey 8)
    - no TTL
  - `DynamoDBUserKeyStore`: partition key `user_key` (S), attribute `value` (B). `_write_if_absent` is a new
    `DynamoDBDriver.put_if_absent(item) -> bool`: `put_item` with `ConditionExpression=attribute_not_exists(<partition key>)`,
    returning `False` on `ConditionalCheckFailedException`. It goes beside `put` (`core/util/driver/dynamodb.py:137`).
    Reads use `get(..., consistent=True)`. `_replace_if` is a new `DynamoDBDriver.put_if_equal(item, "value", expected)`
    (`ConditionExpression=Attr("value").eq(expected)`), and `_remove` is `delete(key, return_old=True)`
    (`ReturnValues="ALL_OLD"`).
- **`UserKeyStoreFactory.create(key_store_config)`:** the `core/util/factory.py` shape, `in_memory` by default, dotted
  path for a bring-your-own store, a missing backend block an `AKConfigError`.

```python
class UserKeyManager:
    def __init__(self, gateway: LLMGateway, store: UserKeyStore, default_budget: Budget | None): ...
    def key_for(self, user_id: str, *, created: bool = False) -> str: ...   # sync; may make admin and store calls
    async def akey_for(self, user_id: str, *, created: bool = False) -> str: ...   # cache hit inline, else to_thread(key_for)
    # created=True returns only a key at the gateway: a lost race sends the stored value too (idempotent) instead of
    # returning a key another process may still be creating. CostManager.change_budget uses it.
    def forget(self, user_id: str) -> None: ...
    def created_within(self, user_id: str, seconds: float) -> bool: ...
    def known_key(self, user_id: str) -> str | None: ...   # cached, else stored; never provisions or calls the gateway
```

- **Cache:** a per-instance `dict[user_id, str]`, plus `dict[user_id, float]` creation times for `created_within`
  (set on a create, and on a lost race, whose key may not be at the gateway yet).
  One `threading.Lock` per user id (a `WeakValueDictionary` behind a guard lock) serialises a process's own concurrent
  first calls, from any thread or event loop. It is instance state, not a module global. A cache hit takes no lock.
- **Provisioning** (design.md decision 9, the same on every gateway):
  1. Generate `"sk-ak-" + secrets.token_urlsafe(32)` (LiteLLM requires `sk-` and at least 16 characters).
  2. `put_if_absent(KeyRecord(active=False))`.
  3. If the stored value differs, use it and stop: another process owns the create. It is not cached, so the next
     call reads the store again and sends the record if its creator died leaving it pending. The time is kept for
     `created_within`, so this process's first call gets the first-call 401 retry too.
  4. Else `create_user_key(..., key=value)`, then `mark_active(user_id, value)`. If that returns False, a `forget` in
     another process landed during the create: `revoke_key_value(user_id, value)`, cache nothing, and raise
     `GatewayAdminError` ("forgotten while it was being created"). Only this exact value is revoked, so a key another
     process created meanwhile stays.
  - A record read back with `active=False` is sent again (`create_user_key` with its value), then marked active,
    before use. `create_user_key` is idempotent for the same value on LiteLLM, so this never adds a second key there.
    On Agentgateway, the adapter lists by alias, creates only when there is none, and converges on the oldest
    record (see `AgentgatewayGateway`).
  - **A duplicate made after the key went active:** two senders can both list an empty collection, one creates,
    converges and marks the record active, and the other creates afterwards and dies before it converges. Nothing
    pending is left to send again. So `key_for` calls `gateway.converge_user_key(user_id, key)` once per user per
    process, on the first cache miss that reads an **active** record. The duplicate is removed the next time a process
    without the key cached serves that user. The cost is one admin `GET` per user per process, on Agentgateway only;
    LiteLLM keeps the no-op, because its key insert never duplicates. **Remaining gap:** a process that already cached
    the key does not look again, so the duplicate lasts until a process without the cache serves that user.
  - Provisioning never revokes a key it did not just create. A value reaches the gateway only after the store holds
    it, and is activated only while the store still holds it.
- **`forget`:** under the user's lock, `gateway.revoke_user_key`, then `removed = store.delete`, then
  `gateway.revoke_key_value(user_id, removed.key)` when it removed a record; the cache entry is dropped whatever happens.
  The lock keeps a `key_for` of this process part-way through a create from caching the revoked key.
  - The revoke by value removes a key another process created and activated between the first revoke and the delete.
    A create that lands after the delete fails its activation and revokes its own key (provisioning step 4). A create
    that raises (the gateway may have kept the key, as Agentgateway does when its re-list after the `PUT` fails) checks
    the store: a key it no longer holds is revoked by value, best effort, before the error is raised; a key it still
    holds stays pending and is sent again. So no interleaving leaves a key at the gateway the store has lost, without
    a lock across processes, unless the compensation itself fails or never starts (below).
  - **Remaining gap:** the compensation is best effort. If it cannot run to the end, the key can stay at the gateway
    with no stored record, and every later key for that user fails until an operator runs `forget` again, which clears
    it by alias. Three cases:
    - the compensating `revoke_key_value` fails (after a failed activation, or after a failed create);
    - after a failed create, the store read that decides whether the key was forgotten fails too, so nothing is
      revoked (the gateway may have kept the key, for example Agentgateway's `PUT` landed and its re-list failed);
    - after a successful create, `mark_active` raises on its store read (a `forget` may have finished before the create
      landed), so the revoke after a failed activation never starts and the gateway keeps a key the store may no
      longer hold.
    - The first two are logged: through `key_for`'s error path, or as the warning "Could not clean up the forgotten
      gateway key". The third is logged by `key_for` only when the store raises a `CredentialError`; any other store
      error reaches the caller as it is.
  - Revoke comes first so a failed `forget` can be run again until it completes: the stored key is kept until the
    revoke succeeds, and a revoke of keys already gone is a no-op (404 on both gateways). Deleting first would leave
    the old key at the gateway with nothing to revoke it by; every new key would then clash with it (a different key
    on Agentgateway, a taken alias on LiteLLM) and lock the user out.
  - **Remaining gap:** other processes keep a key they cached until they restart.
- **Thread safety:** the per-user lock settles races within a process. The store's put-if-absent settles them
  between processes.

### Gateway client (`cost/client.py`)

```python
class GatewayLiteLLM:
    def __init__(self, manager: "CostManager | None" = None): ...   # None -> CostManager.get(); AKConfigError if still None
    async def acompletion(self, model: str, messages: list, *, user_id: str | None = None,
                          session_id: str | None = None, **kwargs) -> Any: ...
    def completion(self, model: str, messages: list, *, user_id: str | None = None,
                   session_id: str | None = None, **kwargs) -> Any: ...
    def call_kwargs(self, model: str, *, user_id=None, session_id=None, **kwargs) -> dict[str, Any]: ...
    async def acall_kwargs(self, model: str, *, user_id=None, session_id=None, **kwargs) -> dict[str, Any]: ...
```

`call_kwargs`, the one place per-call settings are built:

1. A non-empty `client`, `fallbacks` or `model_list` raises `ValueError` before anything is resolved: each would send
   the call around the gateway (a provider SDK client of the caller's, another deployment's base and key, or a direct
   fallback after a gateway refusal). `None` and empty values are left out of the call (LiteLLM dispatches even
   `model_list=[]`), so a framework forwarding defaults works. No key is looked up or created for a refused call.
2. `attribution = AttributionResolver.current(user_id=user_id, session_id=session_id)`
3. `api_key = manager.keys.key_for(attribution.user_id)`; `acall_kwargs` uses `akey_for`
4. `model_str, api_base = gateway.route(model)`
5. `extra_headers = {**kwargs.pop("extra_headers", {}), **gateway.attribution_headers(attribution)}`. Agent Kernel's
   keys are written last. A caller's `Authorization`, `api-key` and `x-api-key` (any case) are dropped from
   `extra_headers` and `headers` first: LiteLLM's request headers override the SDK's, so they would win over `api_key`.
   A caller's header named like one of `attribution_headers`, in any case, is dropped from both too: the SDK sends
   differently cased entries side by side, so only Agent Kernel's value may reach the gateway.
6. `kwargs` is deep-merged with `gateway.attribution_body(attribution)`, Agent Kernel's keys written last.
7. `stream_options.include_usage = True` when `stream=True`.
8. `model`, `api_key` and `api_base` are set last, over anything the caller passed, and `base_url` and
   `custom_llm_provider` are dropped from the caller's kwargs: the route names the provider, and an explicit one would
   send the route's prefix as part of the model name.

**Agent Kernel's values always win.** Bindings forward the framework's own kwargs. openai-agents 0.20.0, for example,
passes `api_key=self.api_key, base_url=self.base_url` (`agents/extensions/models/litellm_model.py:671-672`). If the
caller's `api_key` survived, the call would go out under the framework's key: a 401 at best, or spend charged to
another key's budget. A caller's `base_url` is dropped rather than relied on: LiteLLM prefers `api_base` today
(`litellm/main.py:546`, `:642`), but that is its choice, not a contract.

- `acompletion` and `completion` call `litellm.acompletion` and `litellm.completion` with those kwargs. **This is the
  only place a gateway call is made**: every binding routes its call through these two methods (below), never through
  `litellm` directly, so the error conversion and the retry apply to every call.
  - A LiteLLM exception goes through `gateway.error_from`. A found error is raised as `GatewayError` (`from` the
    original), with the user's key replaced by `[redacted]` in the message.
  - Agentgateway's first-call 401 retry happens here.
- Nothing is set on the `litellm` module: no `litellm.api_key`, no `litellm.headers`.

**Agent Kernel's own calls**, switched by `GatewayLiteLLM.if_enabled()`: the client on `CostManager.get()` with a `cost`
block, else `None` and the existing `litellm` call:

- `core/multimodal/hooks.py:74`, `:98`: `await GatewayLiteLLM().acompletion(...)`. These run inside a run, so attribution
  comes from context.
- `core/multimodal/tools.py:78`: `GatewayLiteLLM().completion(...)`. It runs inside a tool, in context; a CrewAI sync
  tool loses context (design.md).
- `integration/thread/naming.py:122`: `ThreadNamingStrategy._complete` runs before `Runtime`.
  - `ThreadRecorder.pre_run` wraps thread creation in
    `ThreadNamingStrategy.attributed(AttributionResolver.user_id_of(principal), session_id)`, a context manager over a
    module `ContextVar`. Passing the user through `generate_name` instead would break the documented custom strategies
    that override `generate_name(prompt)` and call `self._complete(instruction)`; with the context they are attributed
    with no change.
  - `_complete` gains `user_id` and `session_id` keyword arguments, default `None`; given, they win over the context.
    A bring-your-own strategy that overrides `_complete` itself keeps working without cost (its own call is not routed).
    With cost and no user, the call fails closed (`GatewayAttributionError`), which falls back to the prompt-prefix
    name (`naming.py`'s existing fallback).

**Framework bindings** (`framework/<fw>/cost.py`), exported lazily from `agentkernel.<fw>`.

- Each binding replaces the place where its framework **makes** the LiteLLM call, not only where it builds the
  arguments. The call itself goes through `GatewayLiteLLM.completion` / `acompletion`, so every binding gets the
  gateway's status and message, the redacted key and Agentgateway's first-call retry.
- `GatewayLiteLLMModule` (`cost/client.py`) stands in for the `litellm` module: its `completion` / `acompletion` go
  through `GatewayLiteLLM()`, resolved per call, and any other attribute is litellm's own.
  - Where a framework keeps the module on a client attribute, the binding hands it an instance (smolagents,
    LangChain).
  - Where a framework calls the module global inside a method, the binding's method is that installed method rebuilt
    over a copy of its globals with `litellm` replaced (`GatewayLiteLLMModule.rebound`; openai-agents, CrewAI). A
    binding follows the framework's patch releases instead of a copy of its code.
  - `rebound` refuses, at import, a method that no longer reads a `litellm` global or has a closure.
  - The globals are copied once. None of the rebuilt methods assigns an attribute of `litellm` (checked in their
    bytecode), so the module state they set elsewhere still reaches the real module.
- Every seam was re-verified at the `uv.lock` version in plan.md's bindings iterations (4.4 and 4.5); the older
  research is `research/framework-bindings.md`.

| Framework (locked) | Binding | Where the call is made |
|---|---|---|
| openai-agents 0.20.0 | `GatewayLitellmModel(LitellmModel)` | `_fetch_response` calls the module global `litellm.acompletion` (`agents/extensions/models/litellm_model.py:654`) with the framework's `api_key` / `base_url` (`:671-672`); `get_response` and `stream_response` both go through it. The binding's `_fetch_response` is the installed method rebuilt over a `litellm` whose `acompletion` is `GatewayLiteLLM.acompletion`, so it follows 0.20.x patches instead of a copy; importing it fails if the method stops calling the module's `litellm` |
| google-adk 2.13.0 | `GatewayLiteLLMClient(LiteLLMClient)`, passed as `LiteLlm(model=..., llm_client=GatewayLiteLLMClient())` | `LiteLLMClient.acompletion` / `completion` (`google/adk/models/lite_llm.py:1165-1222`), called at `:4363` (stream) and `:4631`, delegating to `GatewayLiteLLM` |
| smolagents 1.26.0 | `GatewayLiteLLMModel(LiteLLMModel)` | `ApiModel` sets `self.client = create_client()`, which returns `GatewayLiteLLMModule()` instead of `litellm` (`smolagents/models.py:1255`); `generate` (`:1287`) and `generate_stream` (`:1330`) call `self.client.completion` |
| crewai 1.15.28 | `GatewayCrewLLM(LLM)`, always `is_litellm=True`, so a model CrewAI would hand to a native SDK still goes through the gateway; CrewAI's `llm_overlay` remap (applied only when `cls is LLM`) does not apply to it | `_handle_streaming_response` (`crewai/llm.py:819`), `_handle_non_streaming_response` (`:1260`), `_ahandle_non_streaming_response` (`:1415`) and `_ahandle_streaming_response` (`:1554`) call the module global `litellm`, rebuilt after `_ensure_litellm()` (`:129`) has loaded it. `__copy__` / `__deepcopy__` keep the class (CrewAI's rebuild a plain `LLM`, `:2564`, `:2625`) |
| agent-framework-core 1.26.0 | `GatewayChatClient(FunctionInvocationLayer, ChatMiddlewareLayer, ChatTelemetryLayer, BaseChatClient)`: core has no LiteLLM client and `agent-framework-openai` is not locked | `_inner_get_response` (`agent_framework/_clients.py:498`), over `GatewayLiteLLM.acompletion` as a Chat Completions call: the instructions as a system message, text, images (data or URI), function calls and results; tools, `tool_choice` and the sampling options; a streamed tool call is reassembled and yielded whole. Any other content raises `ValueError` rather than being dropped |
| langchain-litellm 0.11.1 (added to the `langgraph` extra, `>=0.3.5,<0.12`) | `GatewayChatLiteLLM(ChatLiteLLM)` | its validator sets `client = litellm` (`langchain_litellm/chat_models/litellm.py:1832`); the binding's after-validator sets `GatewayLiteLLMModule()`, which `completion_with_retry` / `acompletion_with_retry` call (`:1773`, `:1785`). Its retry is on LiteLLM's own errors, so a `GatewayError` is not retried. 0.3.5 has the same seam; its `stream()` sends one non-streaming call |

- A framework whose seam cannot route the call through `GatewayLiteLLM` per call gets no binding, and that is
  documented.
- Pydantic AI and Claude Agent SDK have no LiteLLM seam, and no binding ships for them.
  - **Pydantic AI 2.13.0 works through run options, by hand.**
    - A run-options factory returning `model_settings={"extra_headers": {"Authorization": f"Bearer {key}"}}`
      overrides the client's key: pydantic-ai passes the headers to the OpenAI SDK (`pydantic_ai/models/openai.py:983`,
      `:2391`), which merges them over its own `Authorization` (`openai/_base_client.py:470`).
    - Checked live: a client built with one key sent the per-run one.
    - Limits: only an OpenAI-compatible provider whose `base_url` is the gateway. The factory resolves the user's key
      and attribution itself. A gateway refusal arrives as `openai.APIStatusError`, not converted to `GatewayError`.
  - **Claude Agent SDK 0.2.189 is unsupported.** Per-run `options.env` overrides the CLI subprocess's environment
    (`claude_agent_sdk/_internal/transport/subprocess_cli.py:764-768`), but the CLI that reads `ANTHROPIC_AUTH_TOKEN` /
    `ANTHROPIC_BASE_URL` is a compiled binary (`_bundled/claude`), so the header it sends cannot be verified in source,
    and its errors are not converted.
- A binding never stores a key on `self`, and resolves `GatewayLiteLLM()` per call: bound models are shared across
  runs and built before cost management is.
- Gaps, where a framework calls LiteLLM outside the bound seam (those calls bypass the gateway and the user's budget):
  - ADK's file uploads for OpenAI and Azure models (`_get_upload_params`, `lite_llm.py:4091`) use the provider's or the
    environment's key.
- Refused, where a framework would call LiteLLM outside the bound seam:
  - CrewAI's structured output goes through `InternalInstructor`, which builds `instructor.from_litellm(completion)`
    from `from litellm import completion` (`crewai/utilities/internal_instructor.py:70-72`; reached from `llm.py:1016`,
    `:1221`, `:1380` and `utilities/converter.py:167`), so it cannot be rebound. `GatewayCrewLLM.call` / `acall` raise
    `ValueError` for a `response_model` call before any request (this covers `Converter.to_pydantic`), and with a
    `cost` block `CrewAIRunner._build_crew` raises it for `CrewAIModule(output_pydantic=..., output_json=...)` (this
    covers `Converter.to_json`, which builds `InternalInstructor` itself). The run fails with the refusal's text.
- smolagents' `GatewayLiteLLMModel(client=...)` raises `ValueError`: smolagents uses a given client instead of
  `create_client()`.
- A framework's own retry still applies to a refusal:
  - smolagents retries an error whose text says "429" or "rate limit", up to 3 attempts from a 60 s wait
    (`smolagents/models.py:1194`).
  - CrewAI retries a failed task unless the error is LiteLLM's own (`crewai/agent/core.py:884`), so a refusal is repeated
    before it reaches the caller: 9 refused calls at 1.15.28's defaults, none spent.

### Budgets (`cost/budget.py`)

```python
class BudgetChangeAuthorizer(ABC):
    @abstractmethod
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision: ...

class BudgetChangeAuthorizerFactory:
    @staticmethod
    def create(path: str | None) -> BudgetChangeAuthorizer | None: ...   # resolve_dotted(path, base=BudgetChangeAuthorizer)()
```

- `Decision` is `identity/authz/base.py:15`, reused (`allowed`, `reason`).
- No built-in authorizer exists. `None` means every change is a 403 with "Budget changes are not enabled".
- A raising authorizer is a 403 with "Budget change could not be authorized"; the exception is logged.

### Cost manager (`cost/manager.py`)

```python
class CostManager:
    _instance: ClassVar["CostManager | None"]; _lock: ClassVar[RLock]
    @classmethod
    def get(cls) -> "CostManager | None": ...    # None without AKConfig.get().cost
    @classmethod
    def reset(cls) -> None: ...
    gateway: LLMGateway; keys: UserKeyManager; authorizer: BudgetChangeAuthorizer | None
    def usage_sync(self, *, user_id=None, session_id=None, request_id=None, start=None, end=None, limit=None, cursor=None) -> UsageReport: ...
    async def usage(self, **kwargs) -> UsageReport: ...      # asyncio.to_thread(usage_sync, ...)
    def change_budget_sync(self, principal: Principal, user_id: str, budget: Budget) -> Budget: ...
    async def change_budget(self, principal: Principal, user_id: str, budget: Budget) -> Budget: ...  # awaits the authorizer, the rest through to_thread
```

- **Where it is built at startup.** "Fails at startup" (design.md) is made true by building `CostManager` in the
  processes that serve traffic, before the first request. This is the schedule precedent (`schedule/handler.py:79-87`):
  - `RESTAPI.build_app()`, inside `if AKConfig.get().cost is not None`, with a lazy import (`api/` may import `cost/`)
  - `AgentRunner.run()`, through `AgentRunner._build_cost()` beside `_build_credentials()`, with a lazy in-method
    import (the pipeline rule for optional capabilities). `IOHandler.run()` serves `RESTAPI.build_app()`, so it is
    covered there, and so is `CostRESTRequestHandler`, which `RESTAPI.build_app()` mounts.
  - Elsewhere (the CLI, an application's own process) it is built on first use, so a configuration error surfaces on
    the first LLM call there. Documented.
- `get()` builds everything once, under the lock:
  - the gateway through the factory
  - the store and the cipher
  - `UserKeyManager`
  - the authorizer
  - `gateway.startup_check()`, synchronous
  - one warning when `budget.default` is absent: "users are created without a budget"
  - one warning when `AKConfig.get().identity` is `None`: "no identity block: every caller is anonymous and shares one
    gateway key and budget"
- **`usage`:**
  1. Default window: the start of the current UTC month to now.
  2. With a `cursor`, `UsageCursor.decode(cursor)` (`ValueError` on a bad one). Its `start`, `end` and `position`
     replace any passed in, so every page reads the window of the first.
  3. Build a `UsageQuery`, with `limit` through `clamp_limit(limit, DEFAULT_PAGE_SIZE)` (`ValueError` on a bad one).
  4. Check its filters against `instance_capabilities.usage_filters` (`UnsupportedCapabilityError`).
  5. Call `gateway.fetch_usage`, which reads one gateway page. A `GatewayAdminError` is logged here and re-raised.
- **`change_budget`:**
  1. The gateway declares `user_budgets` (`UnsupportedCapabilityError`), so nothing is authorized or created otherwise.
  2. `validate_duration` (`ValueError`).
  3. The current budget, best effort: when `keys.known_key(user_id)` finds a key, `gateway.current_budget(user_id, key)`
     through `to_thread`, `None` on any failure (a stored key that does not decrypt included); `None` without a key,
     since a user never provisioned has no budget at the gateway. `current_budget` takes the key, and authorizing
     comes before provisioning, so a refused change creates no key.
  4. The authorizer (`PermissionError` with the reason).
  5. `akey_for(user_id, created=True)`: the update needs a key that is at the gateway.
  6. `update_budget`. A `GatewayAdminError` is logged here (operation, status, detail) and re-raised.
  7. Log the principal's id, the user id, and the old and new budget at INFO.
- **The two routes reach the gateway through `CostManager`**, so the business logic stays out of the FastAPI module.

### REST routes (`cost/handler.py`)

```python
class CostRESTRequestHandler(AuthorisedRESTRequestHandler):
    BUDGETS_PATH = "/api/v1/cost/budgets"
    USAGE_PATH = "/api/v1/cost/usage"
    def get_router(self) -> APIRouter: ...
```

- `AuthorisedRESTRequestHandler.__init__` (`api/handler.py:77-86`) refuses construction without an `identity` block.
  `_resolve_user` (`:88`) answers 401 to the anonymous principal.
- **`PUT /api/v1/cost/budgets`:**
  - Body: `BudgetChangeRequest{user_id: str (min 1), max_budget: float (> 0), duration: str}`.
  - `CostManager.get() is None` → 404 "Cost management is not configured". A gateway without `user_budgets` → 404.
  - Errors:
    - `ValueError` → 400
    - `PermissionError` → 403 with the reason
    - `GatewayAdminError` → 500 `{"error": "Internal server error"}`; the detail is only in the log
    - `UnsupportedCapabilityError` → 404
  - 200 body: `{"user_id", "max_budget", "duration"}`.
  - A body that fails its own schema (a missing field, `max_budget <= 0`) gets FastAPI's 422, as the schedule
    handler's body does. The 500 body is a `JSONResponse` with exactly `{"error": "Internal server error"}`.
- **`GET /api/v1/cost/usage` query values** are taken as strings and parsed by `UsageQuery`, so a bad date, limit or
  cursor is a `ValueError` → 400 rather than FastAPI's 422.
- **`GET /api/v1/cost/usage`:**
  - Query: `session_id`, `request_id`, `start`, `end`, `user_id`, `limit`, `cursor`.
  - `user_id` defaults to the caller's. A value different from `AttributionResolver.user_id_of(principal)` → 403
    (decision 5). The user filter is always applied.
  - Errors: `ValueError` and `UnsupportedCapabilityError` → 400; `GatewayAdminError`, `UsageRetrievalError` included
    → 500 `{"error": "Internal server error"}`; no `cost` block → 404.
  - 200 body: `UsageReport.model_dump(mode="json")`, one page with its `next_cursor`.
  - The caller's user filter is sent again with every page, so a cursor never reaches another user's rows.
- Both routes call `CostManager.get()` per request, as the schedule handler does.

## Consumer changes

| File | Change | Unchanged |
|---|---|---|
| `core/util/error_util.py` | `GatewayError`, `GatewayAdminError`; `ErrorUtil.gateway_error`, `error_text`; the re-raise in `user_facing_error_message` | category messages for every other error |
| `core/base.py` | `REQUEST_ID_CACHE_KEY`, `get_request_id`, `_publish_run(..., request_id=None)` | principal, tool filter and owner keys |
| `core/runtime.py` | `request_id` on `run` / `stream` / `_admit` / `_publish` | hook order, admission, storing |
| `core/service.py` | `request_id` on `run_multi` / `stream_multi` | selection |
| `core/chat_service.py` | `request_id` threaded; `GatewayError` branch in both `process_*`; `ErrorUtil.error_text` in four stream error paths | other status mapping |
| `api/handler.py` | `GatewayError` branch in the streaming route mapping (`:193-200`); `ErrorUtil.error_text` in its `Streaming failed` text | other branches |
| `integration/thread/thread_chat.py` | `GatewayError` branch in `_run_with_recording` | recording rules |
| `integration/thread/naming.py`, `recorder.py` | `_complete(..., user_id, session_id)`; `pre_run` passes them; `GatewayLiteLLM` when cost is on | the fallback name |
| `integration/agui/handler.py` | `ErrorUtil.error_text(e)` in `RunErrorEvent` (`:381`) | the event shapes |
| `core/multimodal/hooks.py`, `tools.py` | `GatewayLiteLLM` when cost is on | descriptions and analysis without cost |
| `pipeline/agent_runner.py` | the resolved request id set on the body; `CostManager` built in `run()` | attributes, output forwarding |
| `pipeline/io_handler.py` | `CostManager` built in `run()` | topology checks |
| `api/http.py` | `RESTAPI.build_app()` builds `CostManager` when a `cost` block exists | everything else |
| `core/config.py` | `_CostConfig` and its models; `SECTION` / `TTL_REASON` on `_CredentialStoreBackendConfig` | the credential store's own error text |
| `identity/credential/store.py` | `CredentialCipher.from_secret`; `from_config` delegates | its errors' text |
| `core/util/driver/dynamodb.py` | `DynamoDBDriver.put_if_absent`, `put_if_equal`; `delete(..., return_old=False)` | `put` |
| `core/util/driver/redis_like.py` | `_RedisLikeDriver.set_if_equal` (Lua compare-and-swap), `getdel` | `set` |
| `framework/<fw>/__init__.py` | lazy export of the binding | the adapters |

- **Messaging integrations:** `IntegrationDelivery.deliver` keeps sending the adapter's generic `ERROR_MESSAGE` for
  statuses of 400 or more (`pipeline/integration_delivery.py`). The status a `GatewayError` produced reaches it through
  `process_chat_request`, and the gateway's text is logged there at WARNING.
- **No adapter in `framework/` changes** for gateway errors.

## Config changes

New `AKConfig` field after `registry` (`core/config.py:2354`):

```python
cost: _CostConfig | None = Field(default=None, description="Cost management through an LLM gateway: per-user gateway keys, budgets, usage. Absent = the capability is disabled.")
```

```python
class _CostGatewayConfig(BaseModel):
    model_config = ConfigDict(extra="allow")      # a dotted-path gateway reads its own settings
    type: str = Field(description="LLM gateway: litellm, agentgateway, or a dotted path to an LLMGateway subclass")
    base_url: str = Field(description="The gateway's model endpoint")
    admin_url: str = Field(default="", description="The gateway's admin API; empty uses base_url (LiteLLM). Required for Agentgateway: its admin port, e.g. http://agentgateway:15000")
    admin_key: str = Field(default="", description="Admin credential; empty reads the secret named by admin_key_key. Agentgateway takes none")
    admin_key_key: str = Field(default="LLM_GATEWAY_ADMIN_KEY", description="Secret name the admin credential is read from when admin_key is empty")

class _CostBudgetDefaultConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_budget: float = Field(gt=0, description="Spend limit in the gateway's currency (USD for both built-ins)")
    duration: str = Field(description="Budget period in the gateway's own format (LiteLLM: 30d, 1mo; Agentgateway: 720h, 30d)")

class _CostBudgetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default: _CostBudgetDefaultConfig | None = Field(default=None, description="Budget given to each new user; absent = new users have no budget")
    authorizer: str | None = Field(default=None, description="Dotted path to a BudgetChangeAuthorizer; absent = every budget change is refused")

class _CostKeyRedisConfig(_CredentialRedisConfig):      # defaults only
    prefix: str = Field(default="ak:cost:key:", description="Key prefix for Redis user-key storage")
class _CostKeyValkeyConfig(_CredentialValkeyConfig):
    prefix: str = Field(default="ak:cost:key:", description="Key prefix for Valkey user-key storage")
class _CostKeyDynamoDBConfig(_CredentialDynamoDBConfig):
    table_name: str = Field(default="ak-cost-keys", description="DynamoDB table for user keys: partition key 'user_key' (S), no sort key")

class _CostKeyStoreConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str = Field(default="in_memory", description="User-key store: in_memory, redis, valkey, dynamodb, or a dotted path to a UserKeyStore")
    encryption_key: str | None = Field(default=None, description="Secret name holding the base64url 32-byte key user keys are encrypted with; required by shared stores")
    redis: _CostKeyRedisConfig | None = None
    valkey: _CostKeyValkeyConfig | None = None
    dynamodb: _CostKeyDynamoDBConfig | None = None

class _CostConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gateway: _CostGatewayConfig
    budget: _CostBudgetConfig = Field(default_factory=_CostBudgetConfig, description="Default budget and who may change budgets")
    key_store: _CostKeyStoreConfig = Field(default_factory=_CostKeyStoreConfig, description="Where per-user gateway keys are kept, encrypted")
```

- **Reuse:**
  - the credential-store backend models, subclassed for defaults only, with their `ttl` refusal kept: keys do not
    expire.
    - `_CredentialStoreBackendConfig._reject_ttl` (`core/config.py:1599-1609`) names
      `identity.credentials.store.<backend>.ttl` and points at `inbound_ttl`. It gains two class variables, `SECTION`
      (default `"identity.credentials.store"`) and `TTL_REASON` (today's sentence).
    - The cost subclasses set `SECTION = "cost.key_store"` and `TTL_REASON = "a user's gateway key does not expire"`,
      so the error names the right field.
  - the house secret-field shape (`admin_key` / `admin_key_key`)
  - `CredentialCipher`
- **Existing YAML:** unaffected. Every new field sits under the new optional block, which only YAML or `AK_COST__*` env
  vars can create. An `AK_COST__*` variable materialises the block, so `gateway.type` and `gateway.base_url` are required
  fields: a stray variable fails loudly rather than enabling the capability half-configured.
- **Extras** (`ak-py/pyproject.toml`): a new `cost` extra holding `httpx>=0.27.0,<0.29.0`,
  `litellm>=1.100.3,<2.0.0` and `cryptography>=42.0,<51.0.0` (the bounds the `auth`, `thread` and `multimodal` extras
  already use). `langgraph` gains `langchain-litellm>=0.3.5,<0.12` for its binding (the lower bound keeps the examples
  that already pin `<0.4.0` resolvable).

## Behavioural changes

1. **With a `cost` block, a gateway error reaches the caller with the gateway's status and message.** Today a 429
   becomes "Too many requests" in a 200 text reply. Intentional (decision 4). Applies to REST, SSE, the queue pipeline,
   threads and AG-UI.
2. **With a `cost` block, an LLM call with no run context and no explicit user is not sent**
   (`GatewayAttributionError`). Intentional: no call is unattributed.
3. **With a `cost` block, Agent Kernel's own multimodal and thread-naming calls go to the gateway, under the caller's
   key and budget.** Intentional (requirement 3).
4. **Every run publishes a request id** (`ak.request_id`), minted when the request carried none. It is a new reserved
   key, invisible to application code that never reads it. Intentional.
5. **A queued run's body gets the request id from its attribute** when it had none. Internal.
6. **`ErrorUtil.error_text` in the stream error paths** returns `str(e)` exactly as before when no `GatewayError` is in
   the chain. No change without cost.
7. **With a `cost` block, a failed admin call reaches the user as 500 `Internal server error`**, on the chat surfaces
   and both cost routes. The gateway's status and text are only logged. Intentional (decision 10): admin details are
   internal.

**Non-changes:**

- the category messages for non-gateway errors
- `Runtime.run` / `stream` positional signatures (`request_id` is a trailing keyword)
- `Session` stored data: the request id lives in the volatile cache, never stored
- the adapters
- the `ResponseBuilder` body shape
- every existing config field
- the messaging integrations' generic error text

## Error handling

| Failure | Where | Surfaces as |
|---|---|---|
| Gateway error on a model call | `GatewayLiteLLM` → `GatewayError` → adapter's `user_facing_error_message` re-raises | REST: gateway status + `{"error": msg}`; SSE/stream: one error chunk with `msg`; AG-UI: `RunErrorEvent(msg)`; queue: the status on the record; messaging: generic text |
| Gateway unreachable on a model call | LiteLLM `APIConnectionError`, no gateway body | unchanged: `ErrorUtil`'s CONNECTION message (no `GatewayError` is made without a gateway answer) |
| Key creation fails | `UserKeyManager` → `GatewayAdminError`, logged with the user id | 500 `Internal server error` on every surface; the record is left pending and sent again on the next call |
| Key store down | backend raises the driver's error | the call fails (500 path); nothing created |
| Tampered stored key | `CredentialError` from the cipher | the call fails; logged with the user id. On `PUT /api/v1/cost/budgets`: 500 `Internal server error`, logged by the handler |
| Gateway refuses `analyze_attachments` | `GatewayError` caught in the tool | the tool's result names the gateway's status and message, so the model can say why; the attachment description hook keeps its generic fallback |
| Caller passes `client`, `fallbacks` or `model_list` | `GatewayLiteLLM._build` | `ValueError`, nothing sent |
| No context, no user | `GatewayAttributionError` | the call fails; thread naming falls back |
| Missing `cost` extra | `require_extra("cost", ...)` | `ImportError` naming `pip install agentkernel[cost]` at `CostManager.get()` |
| Bad config | factory and validators | `AKConfigError` at startup |
| Agentgateway: no `apiKey` policy | `startup_check` | `AKConfigError` |
| Agentgateway: log store off | `startup_check` | warning; usage `UnsupportedCapabilityError` |
| Usage fetch fails / undocumented API changed | adapter → `UsageRetrievalError`, logged by `CostManager` | route 500 `Internal server error` |
| Budget change rejected by the gateway | adapter → `GatewayAdminError`, logged by `CostManager` | route 500 `Internal server error`; budget unchanged |
| Authorizer raises | `CostManager.change_budget` | 403, logged |

- **Exception scope:** the re-raise catches nothing new. It only finds a `GatewayError` or `GatewayAdminError` that
  `cost/` raised.
- **Concurrency:** gateways and stores are shared across threads. A gateway's `httpx.Client` is thread-safe and has no
  event loop to belong to. The drivers are already thread-safe (`core/util/driver/`). `UserKeyManager` locks per user
  id.

## Testing

New files:

| File | Asserts |
|---|---|
| `tests/test_cost_config.py` | the block is absent by default; YAML and `AK_COST__*` parsing; required gateway fields; the defaults; a `ttl` refused on key-store blocks; unknown keys refused |
| `tests/test_cost_models.py` | `Budget` and `UsageQuery` validation (at least one id, `start` before `end`, naive datetimes as UTC, `limit` clamped); `KeyRecord.to_plaintext` / `from_plaintext` round-trip keeping the real key, never the `SecretStr` mask; `UsageReport.from_rows` totals, unpriced rows and `next_cursor`; `UsageCursor` encode/decode and a bad cursor raising `ValueError` |
| `tests/test_cost_attribution.py` | `issuer\|subject`; `anonymous`; explicit wins; the session, agent and request id read from context; fail-closed |
| `tests/test_cost_gateway_base.py` | `LLMGatewayContract` over an in-test fake gateway; `LLMGatewayFactory` built-ins, dotted path, `require_extra` and `AKConfigError`; the construction checks (no `user_keys`, `budget.default` without `user_budgets`, a bad `duration`, the plain-HTTP admin warning); `_raise_for_status` turning a non-2xx answer into `GatewayAdminError` with keys redacted from the detail |
| `tests/test_cost_gateway_litellm.py` | `LLMGatewayContract` over an `httpx.MockTransport` replaying the 1.105.7 shapes: `/user/new` with `auto_create_key: false` and an existing user accepted, `/key/generate` with `key`, a re-sent key resolved through `/key/info` (alias taken, and a concurrent insert), a `revoked` or another user's key re-raising, the `disable_custom_api_keys` 403 as a `GatewayAdminError` whose detail names the setting, `/user/update`, `/key/delete` by alias, `/spend/logs/v2` one page per call with `page_size` = limit and the cursor round-trip, the date format, the row mapping, a request filter raising before any call, `error_from` on the OpenAI error envelope, `validate_duration` |
| `tests/test_cost_gateway_agentgateway.py` | `LLMGatewayContract` over a mock of the v1.8.1 routes: create skipped when the alias exists, `converge_user_key` on its own (duplicates converged on the oldest, a 404 on delete as success, a different kept key raising), `error_from` reading `error.message` from the 429 envelope, update by id, revoke by alias, `/api/logs/search` filters, one page per call with `nextCursor` passed through, row mapping, the `startup_check` 409 and log-store narrowing, an unknown-field 422 as `UsageRetrievalError`, the first-call 401 retry happening once |
| `tests/test_cost_key_store.py` | `UserKeyStoreContract` over in-memory, Redis/Valkey (a fake client at `store._driver._client`) and DynamoDB (a fake driver with conditional put): `get` after `put_if_absent` returning the same key value (never the `SecretStr` mask), the stored bytes not containing the key, put-if-absent wins once, encryption bound to the user, a tampered value raising `CredentialError`, a shared store refusing a missing key; the factory (`DynamoDBDriver.put_if_absent` is in `tests/test_shared_drivers.py`) |
| `tests/test_cost_key_manager.py` | two workers racing (one value stored, one gateway create); a pending record sent again and marked active; `converge_user_key` called once per user per process, only for an active record read on a cache miss; a gateway failure leaving the record pending; no revoke on any provisioning path; `forget`; the cache; `created_within` |
| `tests/test_cost_client.py` | `call_kwargs` per call from context; two concurrent runs never sharing a key; Agent Kernel's headers winning; a caller passing its own `api_key`, `base_url` and `metadata.session_id` still sending the user's key, the gateway's `api_base` and Agent Kernel's session; `include_usage`; `litellm` module globals untouched; `GatewayError` raised with the key redacted |
| `tests/test_cost_errors.py` | a `GatewayError` wrapped by each framework's own exception type (openai-agents, crewai, langchain shapes) reaching `process_chat_request` as the gateway status and `{"error": msg}`, through a real adapter `run` over a fake model raising; SSE and stream chunks carrying the message; AG-UI's `RunErrorEvent`; thread recording nothing on it; a `GatewayAdminError` reaching REST, SSE, AG-UI and the queue as 500 `Internal server error`, with the detail only in the log; a framework-wrapped `GatewayAdminError` on the stream path whose detail is in neither the chunk nor `repr` of the wrapper; without cost `user_facing_error_message` unchanged (`test_error_util.py` stays green unchanged) |
| `tests/test_cost_routes.py` | through `RESTAPI.build_app` with `static_identity`: budgets 400/401/403 (no authorizer, a denying one, a raising one)/404/500, provisioning on first change, the key never in a response; usage scoped to the caller, 403 for another user, another user's session yielding nothing, 400 for `request_id` on LiteLLM, the default window, `limit` clamped, a malformed cursor 400, `next_cursor` round-trip with the user filter re-applied and the first page's window kept when `start`/`end` change, 404 and 500; every 500 body exactly `{"error": "Internal server error"}` |
| `tests/test_cost_manager.py` | `get()` once and `None` without the block; built by `RESTAPI.build_app()` and `AgentRunner.run()`, so a bad block fails there; the startup warnings without a default budget and without an `identity` block; `usage` validation; `change_budget` order and logging; `key_for` called from inside a running event loop (a sync tool on the loop thread) working |
| `tests/test_cost_budget.py` | `BudgetChangeAuthorizerContract` over a sample allow-with-ceiling authorizer and a deny-all one: a `Decision` for every change, a ceiling refusal carrying its reason, the principal and the current budget handed in; the factory resolving a dotted path and refusing a class that is not an authorizer |
| `tests/test_cost_litellm_live.py`, `tests/test_cost_agentgateway_live.py` | env-gated, skipped otherwise: `LLMGatewayContract` against a real LiteLLM Proxy and a real Agentgateway |
| `tests/test_cost_bindings_<fw>.py` | one per binding, at the locked version (skipped when the framework extra is absent): the key and headers reach the call per call, from context; a recorded gateway 429 raised inside the framework's call reaches `process_chat_request` as the gateway's status and message |

Existing files that change:

- `tests/test_runtime.py` and `tests/test_session_identity.py`:
  - `ak.request_id` published for a run, minted when absent, unwritable from application code, unpublished after
  - the realtime pool's `_publish_run` call is unchanged
- `tests/test_chat_service_core.py`: the request id threaded from the body to `Runtime`.
- `tests/test_pipeline_agent_runner.py`: the attribute's request id set on the body.
- `tests/test_thread_manager.py` / `test_thread_integration.py`: naming passes the user and session; a
  `GatewayAttributionError` falls back to the prefix name.
- `tests/test_identity_credentials.py`: `from_secret` beside `from_config`, with the errors naming the given field.
- `tests/test_packaging_extras.py`: the `cost` extra's contents.
- `tests/test_secret_consumers.py`: rows for `cost.gateway.admin_key` and `cost.key_store.encryption_key`.
- Patch targets: tests that patch `litellm.acompletion` in `core.multimodal.hooks` keep working. Without a `cost` block
  the module-level `litellm` call is unchanged.

Run:

```bash
cd ak-py && uv run pytest tests/test_cost_*.py tests/test_runtime.py tests/test_session_identity.py \
  tests/test_chat_service_core.py tests/test_pipeline_agent_runner.py tests/test_error_util.py
```
