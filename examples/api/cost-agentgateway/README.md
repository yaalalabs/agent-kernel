# Open Agent Kernel: cost management through Agentgateway

Every model call the agent makes goes through [Agentgateway](https://agentgateway.dev) as the caller's own
gateway user, with that user's own key and budget. Open Agent Kernel (OAK) creates each user's key through
Agentgateway's admin API and keeps it; nobody else ever holds it. The app holds no provider key either:
`OPENAI_API_KEY` goes to Agentgateway only, and Agentgateway calls OpenAI.

It needs the `cost` extra (`agentkernel[cost]`) and Agentgateway 1.8, which `docker-compose.yaml` runs with
a mock upstream for the `ak-mock` model.

## What it shows

| Piece | Where |
| --- | --- |
| Model calls through the gateway, charged to the caller | `GatewayLitellmModel` in `app.py` |
| A default budget for every new user | `cost.budget.default` in `config.yaml` |
| Who may change budgets | `budget_rules.OpsCanSetBudgets`, named in `cost.budget.authorizer` |
| The budget and usage routes | `CostRESTRequestHandler`, mounted in `app.py` |
| An app sending its own end users' questions | `on_behalf.OnBehalfProvider`, the identity provider |

### Who is charged as whom

| Caller | Charged as | May change budgets |
| --- | --- | --- |
| `ALICE_TOKEN` (alice, the admin, group `ops`) | `static\|alice` | yes, up to 10 USD |
| `BOB_TOKEN` (bob) / `CAROL_TOKEN` (carol) | `static\|bob` / `static\|carol` | no |
| `APP_TOKEN` (support-app, group `apps`) with `X-On-Behalf-Of: emma` | `end-users\|emma` | no |

Emma is not in `config.yaml`. She is one of the support app's own users: the admin creates her key with
a budget change, and when she comes to chat, through the app, her run uses that key.

`on_behalf.py` is the example's own bring-your-own identity provider: the static provider plus the
`X-On-Behalf-Of` header, honoured only for a caller in the `apps` group, and only for ids in the
`end-users` namespace, so the app can never act as alice or bob. In production, validate real tokens
(`oidc`, `cognito`, `entra`, `firebase`), or let your users sign in themselves.

## Run it

```bash
# Agentgateway and the mock upstream. Set OPENAI_API_KEY for the real model; without it, use ak-mock (below).
export OPENAI_API_KEY=sk-...
docker compose up -d

./build.sh            # or `./build.sh local` against ../../../ak-py/dist

export ALICE_TOKEN=alice-token BOB_TOKEN=bob-token CAROL_TOKEN=carol-token APP_TOKEN=app-token
# export COST_EXAMPLE_MODEL=ak-mock          # a priced fixed reply: no OpenAI call, no provider key
uv run python app.py
```

Agentgateway's admin API takes no credential, so there is no admin key to set. Then:

```bash
# A chat, charged to bob
curl -s localhost:8000/api/v1/chat -H "Authorization: Bearer bob-token" \
  -H "Content-Type: application/json" -d '{"prompt": "Say hi", "session_id": "s1", "agent": "assistant"}'

# Bob's own usage (this month by default; ?session_id=, ?request_id=, ?start=, ?end=, ?limit=, ?cursor= narrow it)
curl -s localhost:8000/api/v1/cost/usage -H "Authorization: Bearer bob-token"

# The admin creates Emma's key with a 2 USD budget for a rolling 30 days
curl -s -X PUT localhost:8000/api/v1/cost/budgets -H "Authorization: Bearer alice-token" \
  -H "Content-Type: application/json" -d '{"user_id": "end-users|emma", "max_budget": 2, "duration": "30d"}'

# Emma comes to chat, through the app, and reads her usage
curl -s localhost:8000/api/v1/chat -H "Authorization: Bearer app-token" -H "X-On-Behalf-Of: emma" \
  -H "Content-Type: application/json" -d '{"prompt": "Say hi", "session_id": "e1", "agent": "assistant"}'
curl -s localhost:8000/api/v1/cost/usage -H "Authorization: Bearer app-token" -H "X-On-Behalf-Of: emma"
```

- A budget change the rule refuses answers `403` with the rule's reason (bob changing a budget, or more
  than 10 USD).
- Asking for another user's usage answers `403`.
- A call over the user's budget answers with Agentgateway's own status and message: `429` and
  `budget exceeded`. The chat route answers it as `{"detail": {"error": ..., "session_id": ...}}`.

## Test it

```bash
uv run pytest app_test.py -v
```

The tests start Agentgateway with Docker Compose, run the agent on `ak-mock` (no provider key needed), and
remove the containers afterwards. They cover:
- a call;
- the usage route;
- an admin's budget change and refused changes;
- Emma's key created by the admin and used for her chat;
- a tiny budget exhausted, with the gateway's error reaching the caller.

## What Agentgateway needs

`agentgateway.yaml` carries these:

- **Hybrid storage** (`config.storage.mode: hybrid`) and a database (`config.database.url`): the admin API
  can then create keys at run time, and the request log is kept for the usage route. SQLite suits one
  instance; use Postgres for several.
- **The `apiKey` policy** (`llm.policies.apiKey`): every call then needs one of those keys, and is charged
  to the key's user. Without it, creating a key fails, and OAK refuses to start.
- **The header mapping:**
  - OAK sends `x-ak-agent-id`, `x-ak-session-id` and `x-ak-request-id` on every call;
  - `config.standardAttributes` maps the first two onto the log's agent (group) and session;
  - `frontendPolicies.accessLog.database.add` stores the request id as `ak.request_id`.
  - The user comes from the key itself, so it needs no header.
- **A private admin port:** `config.adminAddr` serves the admin API with no authentication. Anyone who can
  reach it can create or delete keys, so keep it off any network untrusted callers can reach.
  `docker-compose.yaml` binds every port to loopback.
- **Prices:** a USD budget only counts priced calls. Agentgateway prices a call from its model catalog, so
  a model it has no price for never uses up a budget. `ak-mock` asks its upstream for `gpt-4o-mini` so it
  is priced.

## Before production

- **Use a shared key store** (`redis`, `valkey` or `dynamodb`) when more than one process serves users,
  and set `cost.key_store.encryption_key` to the name of the secret holding a 32-byte key
  (base64url-encoded). The default `in_memory` store keeps keys only while the process runs.
- **Run Agentgateway behind TLS**, with the admin port on a private network and the provider key in a
  secret store.
- **Write your own budget rule:** `budget_rules.py` is a sample.
