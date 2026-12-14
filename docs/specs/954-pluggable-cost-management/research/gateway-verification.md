# Gateway verification run (plan.md iteration 1.1)

Run on 2026-12-08 against real gateways in Docker:

- LiteLLM Proxy `ghcr.io/berriai/litellm:v1.105.7` with Postgres 16, twice: once with the default `missing_session_id`
  and once with `missing_session_id: omit`. The SDK on the client side was litellm 1.105.7 (`ak-py/.venv`).
- Agentgateway `ghcr.io/agentgateway/agentgateway:v1.8.1` standalone, `storage.mode: hybrid`, SQLite, and an
  `llm.policies.apiKey` block. It was run twice: once plain, and once with `ui.policies.basicAuth`. Its upstream was the
  LiteLLM proxy with `mock_response`. Agentgateway priced `gpt-4o-mini` itself at $0.0000135 per call (10 in, 20 out).

Every exchange was logged request and response in full. The excerpts below are trimmed and the key values shortened.

## Verdicts

| # | Question (spec.md **[verify]**) | Verdict |
|---|---|---|
| 1 | LiteLLM forwards `extra_headers` through `litellm_proxy/` | **Confirmed** |
| 2 | LiteLLM forwards `metadata` through `litellm_proxy/` | **Contradicted**: the SDK's `metadata=` kwarg never reaches the proxy; `extra_body={"metadata": …}` does |
| 3 | `session_id` lands under both `missing_session_id` values | **Confirmed for the header**: `x-litellm-session-id` alone sets `session_id` under default and `omit`. No body field is needed |
| 4 | `/user/new` with `auto_create_key: false`, then `/key/generate` with a custom `key`, makes a usable key | **Confirmed** |
| 5 | An existing user on `/user/new` | **Corrected**: it answers **409**, not 400 |
| 6 | Re-sending the same custom key on LiteLLM | **Corrected**: it never fails on the token. It answers either 200 (a no-op) or 400 (alias taken). `/key/info?key=` resolves it to its owner |
| 7 | `budgets` inside the Agentgateway REST `value` | **Confirmed**: stored and enforced |
| 8 | What the Agentgateway collection upsert matches on | **Contradicted: nothing.** Every collection `PUT` creates a new record |
| 9 | How long a new Agentgateway key takes to apply | 0.2 s. It was accepted on its first call, and the 401 was not reproduced |
| 10 | The Agentgateway budget refusal body | 429, in the OpenAI error envelope |
| 11 | `/api/logs/search` returns `agentgateway.session` and `ak.request_id`, with filters | **Confirmed**, and `nextCursor` paging works |
| 12 | Whether the admin API served with the UI sits behind its login | **Yes**, on the gateway port. The admin port itself has no authentication |
| 13 | LiteLLM's 403 with `general_settings.disable_custom_api_keys` | **Not run.** The spec row rests on the source only (`key_management_endpoints.py:490-503`) |
| 14 | What the SDK raises for a gateway refusal, which `error_from` reads | **Corrected**: the message is in `error.body["message"]`, not `error.response.json()` |
| 15 | LiteLLM's refusal for a call over a **user's** budget, the budget Agent Kernel sets | **422** `ExceededBudget: User=<id> over budget. …`, not the 400 `Budget has been exceeded!` of a key's own budget (14) |

## LiteLLM

### 1–3: forwarding and the session id

The script sent ten calls per proxy through `litellm.completion(model="litellm_proxy/gpt-4o-mini", api_base=…,
api_key=<custom key>)`. Every call carried `extra_headers={"x-litellm-spend-logs-metadata": {"ak_agent_id",
"ak_request_id"}}`. Each call sent the session id one of five ways: the header `x-litellm-session-id`, `metadata=`,
both, neither, or `extra_body={"metadata": {"session_id"}}`.

The `/spend/logs/v2?user_id=` rows came back as follows. They were identical under the default and `omit`, apart from
the "neither" rows.

| Variant | `session_id` column (default) | `session_id` column (`omit`) |
|---|---|---|
| header | `s1` | `s1` |
| `metadata=` | a random UUID | `None` |
| both | `s1` | `s1` |
| neither | a random UUID | `None` |
| `extra_body.metadata` | `s1` | `s1` |

- `spend_logs_metadata` carried `ak_agent_id` and `ak_request_id` on every row, so header forwarding works.
- The `/spend/logs/v2?session_id=s1` filter returned exactly the three rows that carry `s1`.
- **Consequence:** `LiteLLMGateway.attribution_body` is not needed. The header already sets the session under both
  modes. If a body field were ever wanted, it would have to go in `extra_body`, not `metadata`.

### 4–6: custom keys

- `/user/new {"user_id": "issuer.example|user-…", "auto_create_key": false, "max_budget": 5, "budget_duration":
  "30d"}` returned 200 with `"key": ""`.
- Sending the same user again returned
  `409 {"error":{"message":"{'error': 'User with id … already exists'}","type":"internal_server_error","code":"409"}}`.
  The source is `internal_user_endpoints.py:288-291`, `status_code=409`.
- `/key/generate {user_id, key_alias, key}` returned 200. The model endpoint then accepted the key.
- Re-sending the same key and alias in sequence returned `400 {"error":{"message":"Key with alias '…' already exists.
  Unique key aliases across all keys are required.","type":"bad_request_error","param":"key_alias","code":"400"}}`.
- Five concurrent sends of a new key and alias: **two got 200 and three got the 400 alias error**. The database held
  **one** row.
- The same key under a different alias returned 200. The database row was unchanged: the alias stayed the original,
  and no second row appeared.
- Why: `proxy/utils.py:5666-5674` inserts the key row as `upsert(where={"token": hashed}, data={"create": …, "update":
  {}})`, so an existing token is a silent no-op. The alias check runs before it and is not atomic, which is why
  concurrent senders can pass it.
- `/key/info?key=<value>` returned 200 with `info.user_id` (the owner) and `info.key_alias`. The logged excerpts were
  cut short, so the `status` field was confirmed from the source instead: `info.status` is set to `deleted`, `revoked`,
  `expired` or `active` (`key_management_endpoints.py:4456`, `:6476-6483`). The same route accepts the key's sha256 hex
  in place of the raw value (`:4352`). An unknown key returned
  `404 {"error":{"message":"Key not found in database",…}}`.
- **Consequence:** a re-send is safe. A 200 is success. A 400 alias error is resolved with `/key/info`, by checking that
  the key is active and owned by this user. The "token primary key on a concurrent insert" error in spec.md never
  happens.
  - One caveat: a 200 echoes the request rather than the stored row. It does not prove that the stored key belongs to
    this user. A collision would need Agent Kernel's 256-bit random value to match another key, so it is ignored.

## Agentgateway

### 7–9: runtime keys

`PUT /api/config/resources/llm.apiKey` with
`{"resources":[{"value":{"key":"sk-ak-…","metadata":{"name":"ak-agw-…","user":"issuer.example|agw-…"},
"budgets":[{"name":"ak-budget","limit":{"unit":"USD","amount":0.0001},"window":{"rolling":"720h"},
"onBudgetExceeded":"Block"}]}}]}` returned 200 with `"result":"created"` and a generated `id`. The budget was echoed
back and enforced (see 10).

The collection `PUT` was then repeated in several ways. **Every one created a new record:**

| Repeated with | Result |
|---|---|
| the same key and same `metadata.name` (user changed) | `"result":"created"`, new id. The list then held two records with the same key value |
| the same `metadata.name` and a new key | `"result":"created"`, new id. Three records |
| a caller-chosen `"id"` in the resource, sent twice | the `id` was ignored. Two new records with generated ids |
| `PUT /llm.apiKey/{id}` on an id that does not exist | `404 "config resource not found: llm.apiKey/<id>"`. That route only updates |

`GET /api/budgets/status?apiKeyName=<alias>` then listed **two `ak-budget` entries for the same alias, each with its own
`usage`**: one had `used 0.0000135`, the other `used 0`. Duplicate records therefore split a user's budget counter.

- **Consequence:** `create_user_key` on Agentgateway is **not** idempotent for the same value. Re-sending a pending
  record would add a record with a separate budget. This contradicts design.md decision 9 and spec.md, User keys
  ("Agentgateway's create is an upsert").
- Apply latency: the new key was accepted on the first model call, 0.20 s after the `PUT`. The first-call 401 did not
  happen in this run.
- The budget window is aligned to fixed buckets, not to the key's creation time. For `720h` it ran from
  2026-12-03T00:00Z to 2027-01-02T00:00Z (`window.start`/`end`).

### 10: the budget refusal

With a $0.00004 budget, three calls passed and the fourth answered:

```
429 application/json
{"error":{"message":"budget exceeded","type":"rate_limit_error","code":"budget_exceeded"}}
```

- This is the OpenAI envelope, so `error_from` reads `error.message` the same way as on LiteLLM.
- The budget is checked before a call, so the call that crosses it is still served: $0.0000405 was spent on a $0.00004
  budget.

### 11: the logs API

`POST /api/logs/search` returned 200 `{"logs":[…],"nextCursor":…}` for each of these filters:

- `{"timeRange":{"from":"<RFC 3339>","to":"<RFC 3339>"},"filters":{"attributes":{"agentgateway.user": uid}},
  "includeAttributes":true,"limit":5}`
- the same with `{"agentgateway.session":"sess-agw3"}`
- the same with `{"ak.request_id":"req-agw3-1"}`, which returned exactly one row

Each row carries:

- `startedAt` and `completedAt` (RFC 3339) and `httpStatus`
- `genAi.requestModel` and `usage.inputTokens` / `outputTokens`
- `cost` (USD, `null` on a refused call)
- `attributes` containing `agentgateway.user`, `agentgateway.session`, `agentgateway.group` (the agent),
  `ak.request_id` and `agw.api_key.name`, plus a cost breakdown (`agw.ai.usage.cost.cacheRead`, …)
- no cached-token count

Other behaviour:

- **Paging:** `limit: 1` returned `nextCursor: "<completedAt>|<id>"`. Sending it back as `cursor` returned the next
  row.
- **`timeRange` must be RFC 3339 strings.** Epoch milliseconds returned `422 Failed to deserialize the JSON body …
  expected an RFC 3339 formatted date and time string`.
- **An unknown field returns 422, not 400:** `422 Failed to deserialize the JSON body into the target type: bogus:
  unknown field 'bogus', expected one of 'limit', 'cursor', 'timeRange', 'filters', 'includeAttributes'`.
- `limit: 501` was accepted (200).

### 12: the UI's copy of the admin API

With `ui.policies.basicAuth` (htpasswd, `mode: strict`), the UI is served on the **gateway** port (`serving UI at
http://localhost:4000/ui`).

- On that port, `/ui/`, `/api/config/resources/llm.apiKey` and `/api/logs/search` all return 401 without valid
  credentials.
- The admin port (15000) answers the same `/api/…` routes with no credentials, with or without the UI block.
- The operator must keep the admin port off any network that untrusted callers can reach, as design.md already says.

## 14: what the SDK raises for a gateway refusal

Run on 2026-12-08 with the litellm 1.103.11 SDK in `ak-py/.venv`. `litellm.completion(model="litellm_proxy/gpt-4o-mini",
api_base=<stub>, num_retries=0)` was sent to a local stub. The stub answered 400, 429 and 401, each time with LiteLLM's
budget body `{"error":{"message":"Budget has been exceeded! …","type":"budget_exceeded","param":null,"code":"400"}}`.
That body is a key's own budget. Agent Kernel puts the budget on the user, which the real proxy refuses with 422 (15).

| Status | Raised | `status_code` | `.message` | `.response.json()` | `.body` |
|---|---|---|---|---|---|
| 400 | `litellm.BadRequestError` (an `openai.APIStatusError`) | 400 | `litellm.BadRequestError: Litellm_proxyException - Budget has been exceeded! …` | `JSONDecodeError`: a synthetic response with no body | the envelope's `error` object |
| 429 | `litellm.RateLimitError` | 429 | `litellm.RateLimitError: RateLimitError: Litellm_proxyException - …` | `JSONDecodeError` | the envelope's `error` object |
| 401 | `litellm.AuthenticationError` | 401 | `litellm.AuthenticationError: AuthenticationError: Litellm_proxyException - …` | `JSONDecodeError` | `None` |

- **Consequence:** `error_from` reads `error.body["message"]` and the status from `error.status_code`. It returns `None`
  when there is no body: the 401 above, and `litellm.APIConnectionError`, which has `status_code` 500 and no body.
- The prefix on `.message` changes with the exception type, so it is not parsed.
- The same run through the `openai/` provider (Agentgateway's route), against a stub answering Agentgateway's
  `429 {"error":{"message":"budget exceeded","type":"rate_limit_error","code":"budget_exceeded"}}`, raised
  `litellm.RateLimitError` with `status_code` 429, `.message` `litellm.RateLimitError: RateLimitError: OpenAIException -
  budget exceeded` and `.body` the envelope's `error` object. Both gateways share the rule.

## 15: LiteLLM's refusal for a user's budget

Run on 2026-12-14 against the real proxy, `ghcr.io/berriai/litellm-database:v1.105.7` with Postgres 16 (the
`examples/api/cost-litellm` stack), with no Agent Kernel in between. `/user/new {"user_id": "probe",
"auto_create_key": false, "max_budget": 0.000001, "budget_duration": "30d"}`, then `/key/generate` for that user. The
first call through the key was served; every later one answered:

```
422 application/json
{"error":{"message":"ExceededBudget: User=probe over budget. Spend=1.3199999999999265e-05, Budget=1e-06","type":"budget_exceeded","param":null,"code":"422"}}
```

- This is the budget Agent Kernel sets (`create_user_key` and `update_budget` write `max_budget` on the user), so a
  user over budget gets **422**. The 400 `Budget has been exceeded!` in 14 is a key's own budget, which Agent Kernel
  never sets.
- The message names the user id and the spend, never the key.
- Through Agent Kernel the same refusal reached the caller as 422 with that message
  (`examples/api/cost-litellm/app_test.py`, the exhausted-budget test). `error_from` reads it from the envelope as in
  14, so nothing in the gateway depends on the status.
- As on Agentgateway (10), the call that crosses the budget is served: the spend is checked before a call.

