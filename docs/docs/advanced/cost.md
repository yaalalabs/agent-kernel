---
sidebar_position: 5
---

# Cost Management

Open Agent Kernel (OAK) can send every model call through an **LLM gateway** as the user who asked for it. Each user
gets a key of their own at the gateway, with their own budget, and their spend can be read back per user, session or
request. The gateway enforces the budget: a call over it is refused, and the refusal reaches the caller with the
gateway's own status and message.

Two gateways are built in, [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy) and
[Agentgateway](https://agentgateway.dev); another is a dotted path to your own `LLMGateway`.

## Overview

| Concern | What it means |
| --- | --- |
| **Enablement** | A `cost` block in `config.yaml` turns it on. Without the block nothing changes: no gateway, no keys, no routes. Needs the `cost` extra (`pip install "agentkernel[cost]"`). |
| **Users** | Every call is charged to the run's principal, as `{issuer}\|{subject}` (`static\|alice` for the static provider). Anonymous callers share one user. |
| **Keys** | OAK creates each user's key at the gateway on their first call (or first budget change), keeps it encrypted in a key store, and sends it on their calls. Nobody else ever holds it. |
| **Budgets** | Every new user gets `cost.budget.default`. Changing a budget goes through a `BudgetChangeAuthorizer` you write; without one, every change is refused. |
| **Usage** | Read back from the gateway, per user, session or request, one page at a time. |
| **Routes** | `PUT /api/v1/cost/budgets` and `GET /api/v1/cost/usage`, mounted by the app with `CostRESTRequestHandler`. |

## Enabling Cost Management

```yaml
cost:
  gateway:
    type: litellm                       # litellm | agentgateway | a dotted path to an LLMGateway subclass
    base_url: http://litellm:4000       # the gateway's model endpoint
    # admin_url: http://agentgateway:15000   # required for Agentgateway: its admin port
    # admin_key left empty: read from the secret admin_key_key names (LLM_GATEWAY_ADMIN_KEY by default)
  budget:
    default:                            # given to each new user; absent = new users have no budget
      max_budget: 5                     # in the gateway's currency (USD for both built-ins)
      duration: 30d                     # LiteLLM: 30d, 1mo, ...; Agentgateway: 720h, 30d, ...
    authorizer: myapp.budgets.OpsOnly   # a BudgetChangeAuthorizer; absent = every change is refused
  key_store:
    type: dynamodb                      # in_memory (default) | redis | valkey | dynamodb | a dotted path
    encryption_key: COST_KEY_ENCRYPTION_KEY   # names a secret: a base64url-encoded 32-byte key
    dynamodb:
      table_name: ak-cost-keys          # partition key user_key (S), no sort key, no TTL
```

| Field | Environment variable | Default | Description |
| --- | --- | --- | --- |
| `cost.gateway.type` | `AK_COST__GATEWAY__TYPE` | (required) | `litellm`, `agentgateway`, or a dotted path to an `LLMGateway` subclass. |
| `cost.gateway.base_url` | `AK_COST__GATEWAY__BASE_URL` | (required) | The gateway's model endpoint. |
| `cost.gateway.admin_url` | `AK_COST__GATEWAY__ADMIN_URL` | `""` | The admin API; empty uses `base_url` (LiteLLM). Required for Agentgateway. |
| `cost.gateway.admin_key` | `AK_COST__GATEWAY__ADMIN_KEY` | `""` | The admin credential. Empty reads the secret `admin_key_key` names. Agentgateway takes none. |
| `cost.gateway.admin_key_key` | `AK_COST__GATEWAY__ADMIN_KEY_KEY` | `LLM_GATEWAY_ADMIN_KEY` | The secret the admin credential is read from. |
| `cost.budget.default.max_budget` / `duration` | `AK_COST__BUDGET__DEFAULT__MAX_BUDGET` / `__DURATION` | none | Each new user's budget. |
| `cost.budget.authorizer` | `AK_COST__BUDGET__AUTHORIZER` | none | Dotted path to a `BudgetChangeAuthorizer`. |
| `cost.key_store.type` | `AK_COST__KEY_STORE__TYPE` | `in_memory` | Where users' keys are kept. |
| `cost.key_store.encryption_key` | `AK_COST__KEY_STORE__ENCRYPTION_KEY` | none | The secret holding the encryption key. Required by every store but `in_memory`, which warns without it. |
| `cost.key_store.redis` / `valkey` | `AK_COST__KEY_STORE__REDIS__URL`, ... | prefix `ak:cost:key:` | The shared store's connection. |
| `cost.key_store.dynamodb.table_name` | `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME` | `ak-cost-keys` | The DynamoDB table. |

- **A `cost` block that cannot be built stops the process at startup**, in `RESTAPI.build_app` and `AgentRunner`, not
  on the first call. Elsewhere (the CLI, your own process) it is built on first use.
- A user's key never expires, so the key stores take no `ttl`.
- **Generate an encryption key** with
  `python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`.
- **Every `AK_COST__*` variable creates a `cost` block.** Setting only `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME`
  (which the AWS Terraform modules inject) without a `cost` block in `config.yaml` fails config loading with
  `cost.gateway Field required`.

## What Goes Through the Gateway

With a `cost` block, every model call OAK can reach is charged to the run's user:

- **OAK's own calls:** attachment descriptions, the `analyze_attachments` tool and thread naming.
- **Your agents' calls, through a binding.** Build the agent's model with the binding for its framework:

| Framework | Binding | Use |
| --- | --- | --- |
| OpenAI Agents SDK | `agentkernel.openai.GatewayLitellmModel` | `Agent(model=GatewayLitellmModel("gpt-4o-mini"))` |
| Google ADK | `agentkernel.adk.GatewayLiteLLMClient` | `LiteLlm(model="gpt-4o-mini", llm_client=GatewayLiteLLMClient())` |
| Microsoft Agent Framework | `agentkernel.maf.GatewayChatClient` | `Agent(GatewayChatClient("gpt-4o-mini"), ...)` |
| smolagents | `agentkernel.smolagents.GatewayLiteLLMModel` | `GatewayLiteLLMModel(model_id="gpt-4o-mini")` |
| CrewAI | `agentkernel.crewai.GatewayCrewLLM` | `CrewAgent(llm=GatewayCrewLLM(model="gpt-4o-mini"), ...)` |
| LangChain / LangGraph | `agentkernel.langgraph.GatewayChatLiteLLM` | `GatewayChatLiteLLM(model="gpt-4o-mini")` (`langchain-litellm`, in the `langgraph` extra) |
| Your own code | `agentkernel.cost.GatewayLiteLLM` | `GatewayLiteLLM().completion(model, messages)` / `acompletion(...)` |

- A binding holds no key: each call takes the user of the run in progress, so one model instance serves every user.
- **OAK's values always win.** The user's key, the gateway's route and API base replace whatever the framework
  passes. A caller's `custom_llm_provider` is dropped, as is a caller's `Authorization`, `api-key` or `x-api-key`
  header, or one named like OAK's attribution headers, in any case.
- `client`, `fallbacks` and `model_list` are refused with `ValueError`: each would send the call around the gateway.
  `GatewayLiteLLMModel(client=...)` is refused for the same reason.
- **A call outside any run, with no explicit `user_id`, is not sent** (`GatewayAttributionError`): no call goes
  unattributed. Thread naming then falls back to the prompt prefix.
- Streamed calls ask the gateway for usage, so they are priced.

### Not covered

| Case | What happens |
| --- | --- |
| CrewAI structured output (`output_pydantic`, `output_json`, a `response_model` call) | **Refused** with cost on: CrewAI sends it through instructor over `litellm.completion` itself, around the gateway. Parse the text reply instead. |
| Pydantic AI | No binding. It works through run options, by hand: a run-options factory returning `model_settings={"extra_headers": {"Authorization": f"Bearer {key}"}}` overrides the client's key. Only for OpenAI-compatible providers pointed at the gateway; your factory finds the user's key, and refusals stay `openai.APIStatusError`. |
| Claude Agent SDK | Unsupported: the CLI that would send the key is a compiled binary, and its errors are not converted. |
| Google ADK file uploads for OpenAI and Azure models | Use the provider's or the environment's key. |
| Calls your code makes with `litellm` directly | Not seen. Use `GatewayLiteLLM`. |

Some frameworks retry a refusal before it reaches the caller: smolagents retries an error whose text says 429 or
rate limit, and CrewAI repeats a failed task (9 refused calls at its defaults, none of them spent).

## Gateways

### LiteLLM Proxy

- **A database:** users, keys, budgets and spend logs live in it.
- **The master key** as OAK's admin key: it creates users and keys and reads usage.
- `litellm_settings.always_include_stream_usage: true`, so streamed calls are priced.
- Budgets in UTC: leave `litellm_settings.timezone` unset.
- Custom keys allowed: leave `general_settings.disable_custom_api_keys` unset. OAK generates each key itself.
- **A call over a user's budget is refused with `422`** and `ExceededBudget: User=<id> over budget. ...`.
- Usage filters: user and session (not request).

### Agentgateway

```yaml
config:
  adminAddr: "0.0.0.0:15000"   # the admin API: no authentication, keep it on a private network
  storage:
    mode: hybrid               # runtime keys in the database
  database:
    url: "sqlite:///home/nonroot/agentgateway.db?mode=rwc"   # Postgres for several instances
  standardAttributes:
    group: request.headers["x-ak-agent-id"]
    session: request.headers["x-ak-session-id"]
frontendPolicies:
  accessLog:
    database:
      add:
        ak.request_id: request.headers["x-ak-request-id"]
llm:
  port: 4000
  policies:
    apiKey:                    # without it, creating a key fails and OAK refuses to start
      mode: strict
      keys: []
  models:
    - name: gpt-4o-mini
      provider: openAI
      params:
        apiKey: $OPENAI_API_KEY
```

- **Hybrid storage and a database:** the admin API can then create keys at run time, and the request log is kept for
  usage. Without the request log, usage is unavailable and OAK warns at startup. The image runs as uid 65532, so
  the SQLite file's directory must be writable by it: mount the volume at `/home/nonroot`, as the example does.
- **The `apiKey` policy:** every call needs a key, and is charged to its owner. The user comes from the key, so it
  needs no header.
- **The header mapping:** OAK sends `x-ak-agent-id`, `x-ak-session-id` and `x-ak-request-id`; the snippet stores them
  as the agent, the session and `ak.request_id`.
- **A private admin port:** anyone who can reach it can create or delete keys. It takes no credential: OAK sends none, and
  ignores `cost.gateway.admin_key` with a warning, so leave it empty.
- **Prices:** a USD budget counts only priced calls. Agentgateway prices from its model catalog, so a model it has no
  price for never uses up a budget.
- **A call over a key's budget is refused with `429`** and `budget exceeded`. The budget window is rolling and aligned
  to fixed buckets.
- Usage filters: user, session and request.

### Your own gateway

Subclass `agentkernel.cost.LLMGateway`, name it by dotted path in `cost.gateway.type`, and check it with
`LLMGatewayContract` from `agentkernel.cost.testing`.

## Routes

The app mounts them; nothing mounts them implicitly. Both need an `identity` block.

```python
from agentkernel.api import RESTAPI, AgentRESTRequestHandler
from agentkernel.cost import CostRESTRequestHandler

RESTAPI.run(handlers=[AgentRESTRequestHandler(), CostRESTRequestHandler()])
```

```bash
# Change a user's budget: through your BudgetChangeAuthorizer; creates the user's key if they have none
curl -X PUT http://localhost:8000/api/v1/cost/budgets -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"user_id": "static|bob", "max_budget": 5, "duration": "30d"}'
# {"user_id": "static|bob", "max_budget": 5.0, "duration": "30d"}

# The caller's own usage: this month by default; session_id, request_id, start, end, limit (1-200, default 50), cursor
curl "http://localhost:8000/api/v1/cost/usage?session_id=s1" -H "Authorization: Bearer $TOKEN"
```

The usage answer holds the query, the totals (`cost`, `input_tokens`, `output_tokens`, `unpriced_requests`), one row
per call (user, session, agent, request, model, tokens, cost, timestamp) and `next_cursor` for the next page. Every
page is filtered to the caller, so a cursor never reaches another user's rows.

| Status | When |
| --- | --- |
| `401` | No credential. |
| `403` | The authorizer refused the change (its reason is the detail), or another user's usage was asked for. |
| `404` | The gateway has no budgets, or cost management is not configured. |
| `400` | A bad duration, date, limit, cursor or a filter the gateway cannot apply. |
| `500` | A gateway admin call failed: `{"error": "Internal server error"}`. The detail is logged, never shown. |

## Who May Change Budgets

```python
from agentkernel.core.model import Principal
from agentkernel.cost import BudgetChange, BudgetChangeAuthorizer
from agentkernel.identity import Decision


class OpsOnly(BudgetChangeAuthorizer):
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        if "ops" not in principal.groups:
            return Decision(allowed=False, reason="Only the ops group may change budgets")
        if change.budget.max_budget > 10:
            return Decision(allowed=False, reason="Budgets above 10 need a finance approval")
        return Decision(allowed=True)
```

- `change` holds the user, the budget asked for and `current`, the gateway's budget now (or `None`).
- A refusal's `reason` is shown to the caller. A raising authorizer is a refusal: "Budget change could not be
  authorized". A refusal creates no key.
- Check your own with `BudgetChangeAuthorizerContract` from `agentkernel.cost.testing`.

## Python API

| Name | Use |
| --- | --- |
| `CostManager.get()` | The process's manager, or `None` without a `cost` block. `usage(...)` and `change_budget(principal, user_id, budget)` are what the routes call. |
| `GatewayLiteLLM` | `completion` / `acompletion` through the gateway, as the run's user (or an explicit `user_id` / `session_id`). `GatewayLiteLLM.if_enabled()` returns `None` without a `cost` block. |
| `GatewayLiteLLMModule` | Stands in for the `litellm` module in a binding of your own. |
| `BudgetChangeAuthorizer` | Who may change budgets. |
| `UserKeyStore`, `LLMGateway` | Bring your own store or gateway. |
| `agentkernel.cost.testing` | `LLMGatewayContract`, `UserKeyStoreContract`, `BudgetChangeAuthorizerContract`. |

## Errors

| Failure | What the caller sees |
| --- | --- |
| The gateway refuses a model call (a budget, a bad key) | **The gateway's status and message**: REST answers with that status and `{"error": ...}`; a stream ends with one error chunk; AG-UI sends `RunErrorEvent`; a queued run records the status; messaging integrations reply with their generic text. The key in a message is shown as `[redacted]`. |
| The gateway refuses `analyze_attachments` | The tool's result names the gateway's status and message, so the model can say why. Attachment descriptions keep their generic fallback. |
| The gateway is unreachable | The existing connection message. |
| Creating a user's key fails, or another admin call | `500 Internal server error`; the detail is logged. The key is created again on the next call. |
| A stored key that no longer decrypts (a wrong or rotated encryption key) | The call fails; on the budget route a generic 500. Logged with the user id. |
| A brand-new key answered 401 | Retried once after 2 seconds: Agentgateway applies new keys a moment later. |

## Deploying

- **AWS:** both Terraform stacks take `create_dynamodb_cost_key_table = true`, which creates the key table, grants the
  tiers that run agents and serve the routes `DescribeTable`, `GetItem`, `PutItem` and `DeleteItem` on it, and injects
  `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME`. Turn it on only with a `cost` block in `config.yaml`. See
  [AWS serverless](../deployment/aws-serverless.md) and [AWS containerized](../deployment/aws-containerized.md).
- **Secrets:** the admin key and the encryption key resolve through the [secret capability](secrets.md): with
  `aws_ssm`, `/ak/<prefix>/llm_gateway_admin_key` and the parameter for the name `encryption_key` gives.
- **Shared key store:** use `redis`, `valkey` or `dynamodb` when more than one process serves users. `in_memory` keeps
  keys only while the process runs, so each restart creates new keys.
- Deleting the key store loses every key: each user then gets a new key, and a new budget counter, on their next call.

## Examples

- [`examples/api/cost-litellm`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/cost-litellm) and
  [`examples/api/cost-agentgateway`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/cost-agentgateway):
  each gateway in Docker Compose, an OpenAI Agents SDK agent on `GatewayLitellmModel`, a sample budget rule, the
  routes, and an app acting for its own end users. Each runs with no provider key on a priced mock model.
