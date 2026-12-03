# Open Agent Kernel Cost Management with Agentgateway

This package contains a demo of Open Agent Kernel cost management with an agent built using the OpenAI Agents
SDK. Every model call the agent makes goes through [Agentgateway](https://agentgateway.dev), billed to the user
who made the request. The app then serves that user's usage and cost over REST and enforces a per-user budget.

What it shows:

- **Usage capture through a gateway.** The agent's model is `GatewayLitellmModel` (see `app.py`). It sends each
  call to the gateway named in the `cost` block of `config.yaml`, with headers that name the caller, the agent,
  the session and the request. Agentgateway logs the call, its tokens and its cost to its request-log database.
- **Who pays.** The `identity` block maps two bearer tokens to two principals, `alice` and `bob`. A run is billed
  to its principal's subject. Every route needs a token.
- **The usage route.** `UsageRESTRequestHandler` serves `GET /api/v1/usage`: the caller's own usage over a window
  (by default the current UTC month), totalled and grouped by agent. A caller can read only their own. Agent
  Kernel reads it straight from Agentgateway's database, as a read-only role.
- **Per-user budgets.** Everyone gets 1 USD a month (`budgets.default`). alice gets a tiny budget
  (`budgets.users.alice`), so one call takes her over it. Her later runs are refused, with a normal reply (HTTP
  200), once that call's spend appears in the gateway's request log: `Your usage budget for this period has been
  reached.`

Agentgateway has no per-user budgets of its own, so the refusal always comes from Agent Kernel: before each run
it totals the user's spend for the period in the gateway's database and refuses the run before the agent
starts. The database answers that total directly, so no spend ledger (`budgets.ledger`) is needed.

## The gateway

`docker-compose.yaml` runs Agentgateway (pinned to v1.7.0) and the Postgres it logs to. `agentgateway.yaml` holds
the settings cost management relies on:

- a request-log database (`config.logging.database.url`). Agentgateway creates its tables there on startup;
- the attribution mapping (`config.standardAttributes`): `x-ak-user-id` as the user, `x-ak-agent-id` as the
  group and `x-ak-session-id` as the session. Without it, calls are logged but belong to no one;
- the request id (`frontendPolicies.accessLog.database.add`, under the key `ak.request_id`);
- the model, `gpt-4.1-mini`, which Agentgateway prices from its built-in model catalogue.

`init.sql` creates `ak_reader`, the role Agent Kernel reads with. It can `SELECT` every table the gateway creates
and change nothing. Agent Kernel reads the database URL from the secret `AGW_DB_URL`. A Postgres URL needs the
`cost-agentgateway` extra (see `pyproject.toml`).

This gateway authenticates no client, so the key Agent Kernel sends on model calls (the secret
`COST_GATEWAY_API_KEY`, which must be set) is not checked here. The OpenAI key lives in the gateway, never in
the app.

## Run it

`OPENAI_API_KEY` must be set in the environment. It is passed to the gateway, not used by the app:

    export OPENAI_API_KEY=sk-...

Start the gateway and its database:

    docker compose up -d --wait

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Run the REST API with the two tokens, the read-only database URL and a gateway key:

    ALICE_TOKEN=alice-token BOB_TOKEN=bob-token \
      AGW_DB_URL=postgresql://ak_reader:ak_reader@localhost:5433/agentgateway \
      COST_GATEWAY_API_KEY=not-checked uv run python app.py

At startup the app checks that the gateway's request log is at a schema version it can read (Agentgateway
1.7.x), and fails to start otherwise.

Chat as bob:

    curl -X POST http://localhost:8000/api/v1/chat \
      -H "Authorization: Bearer bob-token" \
      -H "Content-Type: application/json" \
      -d '{"prompt": "What is the capital of France?", "session_id": "ses-1", "agent": "assistant"}'

Read bob's usage for this month (add `start`, `end`, `agent_id`, `session_id`, `model` or `provider` as query
parameters to narrow it):

    curl http://localhost:8000/api/v1/usage -H "Authorization: Bearer bob-token"

Chat as alice a couple of times: the first call goes through, then she is refused.

    curl -X POST http://localhost:8000/api/v1/chat \
      -H "Authorization: Bearer alice-token" \
      -H "Content-Type: application/json" \
      -d '{"prompt": "Say hello.", "session_id": "ses-2", "agent": "assistant"}'

Stop the gateway and delete its data:

    docker compose down -v

## Test it

`app_test.py` starts the gateway with Docker Compose and the app with the values above, then checks one call in
bob's usage report and alice's refusal. It skips itself without Docker or `OPENAI_API_KEY`. Stop a manual run
first: the test needs ports 8000, 4000, 5433 and 15021, and it removes the gateway's data when it finishes
(`docker compose down -v`).

    uv run pytest app_test.py

## In production

- Require a key from clients on the gateway, and give Agent Kernel its own as `COST_GATEWAY_API_KEY`.
- Both secrets resolve through the secret capability: with `secret.provider.type: aws_ssm` they are read from
  `/ak/<prefix>/cost_gateway_api_key` and `/ak/<prefix>/agw_db_url`.
- Keep the database role read-only, and let the agent tiers reach both the gateway and the database.
- See the [cost management guide](https://kernel.yaala.ai/docs/advanced/cost) for the other gateways (LiteLLM,
  Langfuse), the coverage rule and the budget semantics.
