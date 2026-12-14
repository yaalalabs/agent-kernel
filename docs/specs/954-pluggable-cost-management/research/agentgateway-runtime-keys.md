# Agentgateway 1.8.x: per-user keys and budgets at run time

**Status:** read from the standalone docs (v1.8.x) on 2026-12-07; **not run** against a gateway. Distilled from the
team's gateway training notes (`llmgateways/01-agentgateway/04-user-session-deep-dive.md` §B4,
`05-requirements-recheck/02-keys-and-users.md` §7–9). **Takeaway:** standalone Agentgateway can create a user's key
with a budget, and change it, through its admin REST API, but only in `hybrid` storage mode and with an unauthenticated
admin port. Usage is readable over the same admin API (`/api/logs/search`), read in the v1.8.1 source. This supersedes `gateways.md:25`, `:100`, which describe keys as static config (read at 1.7.x).

Legend: **D** = documented, **I** = inferred from documented shapes, **U** = unknown.

## Gateway config needed (D)

```yaml
config:
  adminAddr: "127.0.0.1:15000"         # admin API; no authentication
  storage:
    mode: hybrid                       # file (default) | hybrid | readOnly; hybrid keeps runtime keys in the DB
  database:
    url: "sqlite://./agentgateway.db"  # or postgres://…; read at startup only
llm:
  policies:
    apiKey:
      mode: strict
      keys: []                         # without this block, creating a key returns 409
```

- `409 "DB-backed API keys require llm.policies.apiKey"` without the `apiKey` block.
- Kubernetes mode: runtime key creation **U** (not found in the docs).

## Create a key with a budget (D, budget field I)

The caller generates the secret; the gateway stores only a SHA-256 hash.

```bash
KEY="sk-agw-$(openssl rand -hex 24)"
curl -X PUT http://127.0.0.1:15000/api/config/resources/llm.apiKey \
  -H "Content-Type: application/json" \
  -d '{"resources":[{"value":{
        "key":"'"$KEY"'",
        "metadata":{"name":"u-42","user":"u-42"},
        "budgets":[{"name":"monthly-usd","limit":{"unit":"USD","amount":10},
                    "window":{"rolling":"720h"},"onBudgetExceeded":"Block"}]}}]}'
```

- `PUT` on the collection is an upsert (D). Do not send an `id`; the gateway generates one into
  `metadata["agentgateway.dev/id"]` (D). What an upsert matches on (key, `metadata.name`, or nothing) is **U**.
- The `budgets` array inside `value` is the per-key config shape (I): the docs show only `key` + `metadata` in the REST
  example.
- CLI equivalent: `agctl standalone keys create u-42 --budget 10usd/30d --budget-action block` (D), but it cannot set
  `metadata.user`.

## Change, revoke, inspect (D)

```bash
curl -X PUT    .../api/config/resources/llm.apiKey/$ID -d '{"value":{"key":"…","metadata":{…},"budgets":[…]}}'
curl -X DELETE .../api/config/resources/llm.apiKey/$ID
curl           .../api/config/resources/llm.apiKey           # list, to find $ID
curl           ".../api/budgets/status?apiKeyName=u-42"      # usage{used,remaining,exceeded} per budget
```

- An update replaces the **whole** record (metadata is not merged), so the key value is sent each time.
- Keep the budget `name` and `window` to keep the usage counted so far (D); changing them starts a fresh count.

## Budget semantics (D)

- Units USD or Tokens; `onBudgetExceeded: Block` returns HTTP 429, `Audit` only records.
- Windows are rolling and aligned to the Unix epoch, not to calendar months. No window: never resets.
- Charged after the response: the request that crosses the limit completes, the next is refused. Counts are flushed to
  the database every 5 s (read from source, `crates/agentgateway/src/http/budget/database.rs`).
- A USD budget on a model with no cost-catalog price never blocks.
- No default-budget template for new keys **U**: the creator sends the budget every time.

## Gotchas (D unless marked)

- The admin port has no authentication: anyone who can reach it can create, change or delete keys. Whether the
  UI-served copy of the API (on the gateway port) is behind the UI's OIDC login is **U**.
- Writes apply asynchronously: a new key can get 401 on its first request; retry once.

## Usage reads: the logs API (read in source, v1.8.1)

Not in the public docs, but served by the gateway and used by its own UI (`ui/src/api/logsApi.ts`) and `agctl`
(`controller/pkg/cli/standalone/logs.go`, `analytics.go`). Read at tag `v1.8.1`
(`b22a72a024a29699b559ea8df2deb32c7bcb4ccf`). Paths below are under `crates/agentgateway/src/`.

- Routes (`ui.rs:118-124`), on the admin port, and on the gateway port behind the UI's own login when one is configured
  (`types/local.rs:2287-2294`):
  - `POST /api/logs/search`: rows, newest first; `limit` defaults to 100, clamped to 1..500; `cursor` / `nextCursor`
  - `POST /api/logs/get`: one row, optionally with its payload
  - `POST /api/logs/tail`: server-sent events of new rows
  - `POST /api/logs/analytics/summary`: totals per time bucket and per group; `groupBy` an attribute key; the range
    defaults to the last 24 h
  - `GET /api/budgets/status`
- Filters (`telemetry/log_store.rs:442-467`): `httpStatus`, `provider`, `requestModel`, `responseModel`, `traceId`,
  `hasPayload`, and `attributes`, a map of attribute key to a value or a list of values. Every filter that is set must
  match. `timeRange` is `{from, to}` on completion time, `to` exclusive.
- Attribute filters read `attributes_json` (`telemetry/log_store/sqlite.rs:386-400`, `postgres.rs:493-506`).
  `agentgateway.user` is promoted to the indexed `agentgateway_user` column (`log_store.rs:970`).
- Row (`LogEntry`, `log_store.rs:783`): `id`, `startedAt`, `completedAt`, `httpStatus`, `error`, `genAi` (model,
  provider), `usage` (`inputTokens`, `outputTokens`, `totalTokens`: no cached-token count), `cost`, and `attributes`
  when `includeAttributes` is set.
- All request types are `deny_unknown_fields`.
- Without a request-log store the API answers `request log storage is not running (disabled, or no database
  configured)` (`log_store.rs:85`).

## Sources

- https://agentgateway.dev/docs/standalone/latest/documentation/operations/config-resources/
- https://agentgateway.dev/docs/standalone/latest/documentation/llm/cost-controls/virtual-keys/
- https://agentgateway.dev/docs/standalone/latest/documentation/llm/cost-controls/budget-limits/per-key/
- https://agentgateway.dev/docs/standalone/latest/documentation/setup/storage/
- https://agentgateway.dev/docs/standalone/latest/reference/agctl/agctl-standalone-keys-create/
- https://agentgateway.dev/docs/standalone/latest/documentation/observability/access-logs/database/
