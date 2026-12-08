# LiteLLM Proxy: per-user keys, budgets and usage through the admin API

**Status:** read in the `litellm` 1.105.7 source in `ak-py/.venv` (`ak-py/uv.lock` pins 1.103.11; plan.md iteration 1.1
re-checks against a running proxy). **Not run** against a proxy yet. Paths are relative to `site-packages/litellm/`.
**Takeaway:** LiteLLM Proxy can do everything design.md asks for: users with budgets, keys with a value the caller
chooses, budget changes, and usage filtered by user and session. It cannot filter usage by Agent Kernel's request id.

## Users with budgets

- `/user/new` creates a user with `max_budget` and `budget_duration`, and returns a key for it unless
  `auto_create_key` is false (`proxy/_types.py:1939`; `proxy/management_endpoints/internal_user_endpoints.py:220-223`,
  `:476`).
- A second `/user/new` for the same `user_id` is a 400 "already exists" (`internal_user_endpoints.py:290`, `:309`).
- `/user/update` changes the budget (`internal_user_endpoints.py:1667`; `proxy/_types.py:2007`).
- **The user's budget covers every key the user owns.** Each call checks the key owner's spend against the user's
  `max_budget`. It raises `ExceededBudget: User=<id> over budget. Spend=…, Budget=…`, which names the user and never
  the key (`proxy/auth/auth_checks.py:1141-1180`). It applies to every key the user owns, unless the key belongs to a
  team.

## Keys

- **A value the caller chooses:** `/key/generate` takes `user_id`, `key_alias` and `key` (`proxy/_types.py:1299`,
  `:1341`).
  - The value must start with `sk-` and be at least 16 characters long (`MINIMUM_CUSTOM_KEY_LENGTH`,
    `constants.py:1888`; `proxy/management_endpoints/key_management_endpoints.py:1489-1502`).
  - `general_settings.disable_custom_api_keys: true` refuses it with 403 (`key_management_endpoints.py:490-503`).
  - It refuses an alias that already exists (`key_management_endpoints.py:7776`, `:7802`). That check reads before it
    inserts, but the stored token, the key's hash, is the table's primary key (`proxy/schema.prisma:487`), so one value
    is stored at most once.
- **Status:** `/key/info?key=` reports a key as `active`, `expired`, `revoked` or `deleted`, or answers 404
  (`key_management_endpoints.py:4346`, `:4456`, `:6476-6483`).
- **Delete by alias:** `/key/delete` accepts `key_aliases` (`proxy/_types.py:1514`).

## Attribution

- The `x-litellm-session-id` header (`proxy/litellm_pre_call_utils.py:84`) fills the `session_id` column of
  `LiteLLM_SpendLogs`, which is indexed (`proxy/schema.prisma:731`, `:743`).
- Under the proxy setting `general_settings.missing_session_id: omit`, only `metadata.session_id` counts
  (`proxy/spend_tracking/spend_tracking_utils.py:889`).
- `x-litellm-spend-logs-metadata` (JSON) is recorded in the row's `metadata` (`litellm_pre_call_utils.py:1322-1330`).

## Usage reads

- `/spend/logs/v2` filters on `user_id` and on `session_id`
  (`proxy/spend_tracking/spend_management_endpoints.py:2459`).
  - `user_id` matches the `user` column, which is filled from the calling key's `user_id`
    (`proxy/spend_tracking/spend_tracking_utils.py:792`).
  - Every query needs `start_date` and `end_date`, with second resolution in UTC (`spend_management_endpoints.py:2661-2668`).
  - Paged by `page` and `page_size` (1 to 1000, default 50); the answer carries `total_pages`
    (`spend_management_endpoints.py:2514`, `:3059`).
- **No filter on Agent Kernel's request id.** LiteLLM's `request_id` is the primary key, one per LLM call
  (`proxy/schema.prisma:704`), set from `x-litellm-call-id` (`proxy/common_request_processing.py:2178`). An Agent
  Kernel request makes many calls.
