---
sidebar_position: 7.6
---

# Cost Management

Open Agent Kernel (OAK) can **track what every model call costs, bill it to the user who caused it, and cap
each user's spend**. Model calls go through an LLM gateway (a LiteLLM proxy, Agentgateway, or Langfuse) with
headers naming the user, the agent, the session and the request. The gateway records the call and its cost;
OAK reads that record back to report usage and to enforce per-user budgets.

## Overview

| Concern | What it means |
| --- | --- |
| **Enablement** | A `cost` block in `config.yaml`, installed with the `cost` extra. Without the block nothing changes. |
| **Gateway** | Where the calls go and where usage is read from: `litellm`, `agentgateway` or `langfuse`, or your own by dotted path. The gateway itself is your infrastructure. |
| **Coverage** | Only calls sent through the gateway are tracked: framework bindings, `GatewayLiteLLM`, or `attribution_headers()`. OAK's own model calls follow the rule on their own. |
| **Attribution** | A run is billed to its principal's subject (an identity-provider subject, a messaging sender id, or `anonymous`). |
| **Budgets** | Per-user limits per day, week or month (UTC). The gateway enforces them where it can (native); OAK checks them before each run otherwise (fallback). |
| **Usage** | `GET /api/v1/usage` serves a signed-in caller their own usage and cost, grouped by agent. |

### Key Design Decisions

- **The gateway is the meter.** OAK never counts tokens itself. Costs come from the gateway's records, so they
  match what the provider charged, and a call made outside OAK through the same gateway counts too.
- **The budget check runs once, before the run starts.** It runs after the caller is authenticated and
  authorized and before the pre-hooks, so a refused run starts no agent, runs no hook and stores no session.
  The thread handler (`AgentThreadRequestHandler`) is the exception: it has already recorded the user's message
  in the thread, and it records the refusal as the reply. A run already in progress is never cut off by OAK; a
  gateway that enforces budgets natively can still refuse a later model call in it.
- **One user id everywhere.** The same id is sent to the gateway, keys the budget and scopes the usage route,
  so a caller can only ever see and spend their own.
- **Pluggable at every seam.** The gateway, the attributor, the pricing, the budget policy, the spend ledger
  and the usage view are each replaceable by a dotted path.

## Enabling Cost Management

Install the extra (`cost-agentgateway` for Agentgateway on Postgres):

```bash
pip install "agentkernel[cost]"
```

Add a `cost` block. This one sends calls to a LiteLLM proxy and gives every user 5 USD a month:

```yaml
cost:
  gateway:
    type: litellm                 # litellm | agentgateway | langfuse, or a dotted path to an LLMGateway
    base_url: http://litellm:4000
    # api_key: ...                # empty -> the secret COST_GATEWAY_API_KEY
  budgets:
    default:
      amount: 5
      currency: USD
      period: monthly             # daily | weekly | monthly (UTC; weeks start on Monday)
```

Then point the agents' models at the gateway with the framework's binding (see
[The Coverage Rule](#the-coverage-rule)):

```python
from agentkernel.openai import GatewayLitellmModel, OpenAIModule
from agents import Agent

agent = Agent(name="assistant", instructions="...", model=GatewayLitellmModel("openai/gpt-4.1-mini"))
OpenAIModule([agent])
```

The block is validated when the app starts: a missing `gateway.type` or `gateway.base_url` is an error, and so
is a budget the gateway cannot enforce or read. A `cost` block also appears when any `AK_COST__*` environment
variable is set, so an incomplete one fails loudly rather than silently.

## Gateways

| | LiteLLM `end_user` | LiteLLM `customer_management` | Agentgateway | Langfuse |
| --- | --- | --- | --- | --- |
| Usage reads | yes (`/spend/logs/v2`) | no | yes (request-log database) | yes (v2 observations) |
| Budgets enforced by the gateway | yes | no | no | no |
| Spend over a window read directly | no (OAK keeps a spend ledger) | no | yes | no (OAK keeps a spend ledger) |
| Usage filters | user, time, model | none | all | user, session, time, model |

### LiteLLM

`litellm.api: end_user` (the default) bills the proxy's end user, sent as `x-litellm-customer-id`, with the agent
in `x-litellm-tags` and the session and request ids in `x-litellm-spend-logs-metadata`. The proxy needs:

- a **database**: spend logs, customers and budgets live there;
- a key that may call `/budget/*` and `/customer/*` (`admin_key`, falling back to `api_key`): OAK writes each
  budget to the proxy;
- `litellm_settings.always_include_stream_usage: true`, so streamed replies are billed;
- budgets in **UTC**: leave `litellm_settings.timezone` unset.

`litellm.api: customer_management` (LiteLLM 1.111 or later, checked at startup) bills a member of a customer
organization (`customer_org_alias` is required). It attributes calls only: no usage reads and no budgets, so
a `budgets` block is refused with it.

### Agentgateway

Calls carry `x-ak-user-id`, `x-ak-agent-id`, `x-ak-session-id` and `x-ak-request-id`. Agentgateway records them
only when its config maps them:

```yaml
config:
  standardAttributes:
    user: request.headers["x-ak-user-id"]
    group: request.headers["x-ak-agent-id"]
    session: request.headers["x-ak-session-id"]
```

Add the request id to the log with `frontendPolicies.accessLog.database.add` under the key `ak.request_id`.
OAK reads usage straight from the gateway's request-log database (`cost.gateway.database.url`, Postgres or a
SQLite path), read-only: give it a read-only role. Agentgateway has no budgets of its own, so OAK checks budgets
itself, from the windowed spend the database answers directly. It supports request-log migrations of
Agentgateway 1.7.x, checked at startup.

```yaml
cost:
  gateway:
    type: agentgateway
    base_url: http://agentgateway:4000/v1   # the llm listener; the OpenAI API is under /v1
    database:
      url_key: AGW_DB_URL         # the secret holding the database URL (or set url directly)
```

### Langfuse

Calls go to the Langfuse gateway (self-hosted 4.75.0 or later, or Langfuse Cloud) with `langfuse-user-id`,
`langfuse-session-id`, `langfuse-tags` and `langfuse-metadata`. `api_key` must be a **service-account key**, or
Langfuse ignores the user id. Usage reads use `admin_key`, written as `<public_key>:<secret_key>`; its shape is
checked at startup. OAK checks budgets itself, through the spend ledger.

## The Coverage Rule

A call is tracked only when it reaches the gateway with OAK's headers. Use one of:

| Framework | Use |
| --- | --- |
| OpenAI Agents SDK | `agentkernel.openai.GatewayLitellmModel("openai/gpt-4.1-mini")` as the agent's model |
| Google ADK | `LiteLlm(model=..., llm_client=agentkernel.adk.GatewayLiteLLMClient())` |
| smolagents | `agentkernel.smolagents.GatewayLiteLLMModel(...)` |
| CrewAI | `agentkernel.crewai.GatewayCrewLLM(...)` |
| LangGraph | `agentkernel.langgraph.GatewayChatLiteLLM(...)` |
| Microsoft Agent Framework | `agentkernel.maf.GatewayChatClient(...)` |
| Claude Agent SDK | nothing: the runner points the SDK at the gateway (API-key authentication only; Bedrock, Vertex and Foundry are refused) |
| Your own model client | `agentkernel.cost.CostRunOptions.wrap()` as the run options factory (OpenAI, Pydantic AI and ADK runners), with the client pointed at the gateway |

For a direct LiteLLM call, `agentkernel.cost.GatewayLiteLLM().completion(...)` / `acompletion(...)` sends it to
the gateway with the current run's attribution. For any other client, add
`CostManager.require().attribution_headers()` to its request inside a run.

OAK's own model calls are covered too: [multimodal](multimodal.md) descriptions and `analyze_attachments` are billed to the run's
user, OpenAI guardrails go through the gateway, and thread naming is billed to the requester (or to the reserved
user `ak-system` when there is none, which no budget ever limits).

Outside the tracked path: any client not built through the above, Claude subscription logins, and calls a
library makes on its own clients, such as ADK's file uploads for OpenAI models. `GatewayCrewLLM` refuses structured
output, because CrewAI makes those calls through instructor, which would bypass the gateway. A call made outside
any run is sent unattributed, with one warning per process.

## User Ids

- A run is billed to `principal.subject`. Every anonymous caller is the one user `anonymous`, sharing one
  budget.
- A messaging sender is billed under the platform's sender id.
- The same subject under two identity providers, or a sender id equal to an identity-provider subject, is **one
  user**: one budget and one usage report. To keep them apart, configure an attributor that prefixes
  `principal.provider` (`cost.attribution.type: my_app.attribution.ProviderPrefixedAttributor`).
- Ids that are not printable ASCII, or contain a comma, are sent to the gateway encoded as `ak~` plus the
  percent-quoted id. Write `budgets.users` keys as the raw subject.
- `ak-system` is reserved for OAK's own calls made with no principal. It cannot carry a budget, and a principal
  whose subject is `ak-system` is refused.

## Budgets

```yaml
cost:
  budgets:
    on_error: block               # block | allow: what to do when spend cannot be read
    default:                      # everyone without an entry in users; omit for no default
      amount: 5
      period: monthly
    users:
      alice:
        amount: 50
        period: monthly
        action: block             # block | warn (warn only logs)
        message: "You have used this month's allowance."
    ledger:
      type: in_memory             # in_memory | redis | valkey | dynamodb | cosmosdb | firestore, or a dotted path
```

A user's limit is their `users` entry, else `default`, else none. A run is allowed while the spend for the
current period is below `amount`. At the limit, `block` refuses the run with the budget's `message`, by default
"Your usage budget for this period has been reached."; `warn` logs and lets the run go. A refused `run` returns
the message as the reply; a refused stream ends with a single error chunk carrying it.

### Native and fallback enforcement

On LiteLLM `end_user`, with pass-through pricing, a `block` budget is **native**: OAK writes it to the proxy as
a LiteLLM budget and customer, and the proxy refuses the over-budget user's model calls. The reply is then "Error:
The usage budget for this request has been reached."

- Budget definitions are written when the app starts; a rejected key or shape fails startup.
- `users` entries are written in the background (the `ak-cost-budget-sync` thread), and each `default` user on
  their first run. Until a user's budget is on the proxy, OAK checks it itself.
- Removed users are never deleted from the proxy.

Every other budget is checked by OAK before the run (the **fallback**). Agentgateway answers spend over a window
directly. LiteLLM `end_user` and Langfuse do not, so OAK keeps a **spend ledger**: per-user totals it builds from
the gateway's usage rows.

- Rows older than 10 minutes are settled into the ledger; newer rows are re-read on each check, since gateways
  write spend in batches. A late row older than that is missed: the fallback is best effort.
- After a cold start, a heavy user's first check may not catch up within its 5-second allowance; that check is
  treated as a read failure (below) and the next one continues where it stopped.
- `in_memory` suits one process and is lost on restart. Use `redis`, `valkey`, `dynamodb`, `cosmosdb` or
  `firestore` (each with its own block, as for the other stores) when several processes serve the same users.
  Without a `ledger` block OAK uses `in_memory` and logs a warning.

### When spend cannot be read

With `on_error: block` (the default) the run is refused with "Your usage budget could not be verified. Please try
again later." and the error is logged; with `allow` the run goes ahead and a warning is logged. This covers an
unreachable or failing gateway, a truncated read, a ledger error, and a read that takes more than 10 seconds.

Usage the gateway could not price counts as zero, with a warning logged once per user and model.

## Pricing

`pricing.type: passthrough` (the default) bills what the gateway recorded. `static` bills your own rates, in USD
per million tokens, with an optional markup:

```yaml
cost:
  pricing:
    type: static
    static:
      markup: 1.2
      models:
        openai/gpt-4.1-mini: {input: 0.4, output: 1.6, cached_input: 0.1}
```

A model with no rate is billed at the gateway's cost times `markup`. Static rates or a markup other than 1 turn
LiteLLM's native budgets off: OAK then checks every budget itself, against its own prices.

## Reading Usage

Mount `UsageRESTRequestHandler` beside the chat handler. The route serves signed-in callers only, so the app
needs an [`identity`](identity-and-access.md) block.

```python
from agentkernel.api import RESTAPI, AgentRESTRequestHandler
from agentkernel.cost import UsageRESTRequestHandler

RESTAPI.run(handlers=[AgentRESTRequestHandler(), UsageRESTRequestHandler()])
```

`GET /api/v1/usage` returns the caller's usage over a window: by default the current UTC month, at most 93 days.

| Parameter | Meaning |
| --- | --- |
| `start`, `end` | ISO 8601 timestamps; a time with no zone is UTC |
| `agent_id`, `session_id`, `model`, `provider` | filters; `agent_id` or `session_id` adds a per-session breakdown |
| `user_id` | allowed only as the caller's own id |

The response holds `user_id`, `currency`, `window`, `total_cost`, `total_provider_cost`, the token totals,
`unpriced_requests` and `agents` (each with `requests`, `cost` and token counts). Amounts are strings.

| Status | When |
| --- | --- |
| 400 | a bad timestamp, `start` not before `end`, a window over 93 days, or a filter the gateway cannot apply |
| 401 | no credential |
| 403 | another user's `user_id` |
| 404 | no `cost` block |
| 422 | the window holds more rows than the gateway returns: narrow it |
| 502 | the gateway cannot be read |

## Secrets

The gateway keys resolve through the [secret capability](secrets.md) when the config leaves them empty:

| Field | Secret key | SSM parameter (`aws_ssm`) |
| --- | --- | --- |
| `cost.gateway.api_key` | `COST_GATEWAY_API_KEY` | `/ak/<prefix>/cost_gateway_api_key` |
| `cost.gateway.admin_key` | `COST_GATEWAY_ADMIN_KEY` (falls back to the api key) | `/ak/<prefix>/cost_gateway_admin_key` |
| `cost.gateway.database.url` | `AGW_DB_URL` | `/ak/<prefix>/agw_db_url` |

Each key name is configurable (`api_key_key`, `admin_key_key`, `database.url_key`).

## Deploying the Spend Ledger

On AWS, the serverless and containerized Terraform modules create a DynamoDB ledger table with
`create_dynamodb_cost_ledger_table = true` and inject its name as `AK_COST__BUDGETS__LEDGER__DYNAMODB__TABLE_NAME`
into every tier that runs agents. Terraform never selects the ledger: `config.yaml` still declares
`cost.budgets.ledger.type: dynamodb`. See [AWS Serverless](../deployment/aws-serverless.md#cost-management-spend-ledger)
and [AWS Containerized](../deployment/aws-containerized.md#cost-management-spend-ledger).

## Examples

- [`examples/api/cost-litellm`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/cost-litellm):
  an OpenAI Agents SDK agent behind a LiteLLM proxy in Docker Compose, with two signed-in users, the usage route
  and a tiny budget that is exceeded.
- [`examples/api/cost-agentgateway`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/cost-agentgateway):
  the same agent behind Agentgateway, with its request log in Postgres read through a read-only role, and the budget
  checked by Agent Kernel from the spend the database totals.
