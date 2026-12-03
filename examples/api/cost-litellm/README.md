# Open Agent Kernel Cost Management with a LiteLLM Proxy

This package contains a demo of Open Agent Kernel cost management with an agent built using the OpenAI Agents
SDK. Every model call the agent makes goes through a LiteLLM proxy, billed to the user who made the request. The
app then serves that user's usage and cost over REST and enforces a per-user budget.

What it shows:

- **Usage capture through a gateway.** The agent's model is `GatewayLitellmModel` (see `app.py`). It sends each
  call to the gateway named in the `cost` block of `config.yaml`, with headers that name the caller, the agent,
  the session and the request. The proxy records the call and its cost in its database.
- **Who pays.** The `identity` block maps two bearer tokens to two principals, `alice` and `bob`. A run is billed
  to its principal's subject. Every route needs a token.
- **The usage route.** `UsageRESTRequestHandler` serves `GET /api/v1/usage`: the caller's own usage over a window
  (by default the current UTC month), totalled and grouped by agent. A caller can read only their own.
- **Per-user budgets.** Everyone gets 1 USD a month (`budgets.default`). alice gets a tiny budget
  (`budgets.users.alice`), so one call takes her over it. Her later runs are refused, with a normal reply, once the
  proxy has written that call's spend.

The refusal comes from one of two places, both answered as HTTP 200:

1. **The proxy.** Agent Kernel writes each budget to the proxy as a LiteLLM budget and customer, so the proxy
   refuses an over-budget user's model call. The reply is `Error: The usage budget for this request has been
   reached.` Budgets in `users` are written in the background after startup; the `default` budget is written
   for each user on their first run.
2. **Agent Kernel's own check**, used until the proxy holds the user's budget. It reads the user's spend for
   the period from the proxy (through the spend ledger in `budgets.ledger`), and refuses the run before the
   agent starts. The reply is the budget's `message`, by default `Your usage budget for this period has been
   reached.`

The ledger here is `in_memory`, which suits one process. Use `redis`, `valkey`, `dynamodb`, `cosmosdb` or
`firestore` when several processes serve the same users.

## The proxy

`docker-compose.yaml` runs the LiteLLM proxy (pinned to v1.105.7) and its Postgres. `litellm_config.yaml` holds
the settings cost management relies on:

- a database (`database_url`): spend logs, customers and budgets live there;
- a key that may call `/budget/*` and `/customer/*`: here the development master key `sk-ak-example`, which Agent
  Kernel reads from the secret `COST_GATEWAY_API_KEY`;
- `always_include_stream_usage: true`, so streamed replies are billed too;
- budgets in UTC (`litellm_settings.timezone` left unset).

`proxy_batch_write_at: 1` is for the demo only: the proxy writes spend every second, so a call shows up in the
usage report at once. Leave the default in production. A model `ak-mock` answers without calling OpenAI; the
live gateway test in `ak-py/tests/test_cost_litellm_live.py` uses it.

## Run it

`OPENAI_API_KEY` must be set in the environment. It is passed to the proxy, not used by the app:

    export OPENAI_API_KEY=sk-...

Start the proxy and its database (the first start runs the proxy's database migrations, so give it a minute):

    docker compose up -d --wait

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Run the REST API with the two tokens and the proxy key:

    ALICE_TOKEN=alice-token BOB_TOKEN=bob-token COST_GATEWAY_API_KEY=sk-ak-example uv run python app.py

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

Stop the proxy and delete its data:

    docker compose down -v

## Test it

`app_test.py` starts the proxy with Docker Compose and the app with the values above, then checks one call in
bob's usage report and alice's refusal. It skips itself without Docker or `OPENAI_API_KEY`. Stop a manual run
first: the test needs port 8000, and it removes the proxy's data when it finishes (`docker compose down -v`).

    uv run pytest app_test.py

## In production

- The gateway key resolves through the secret capability: with `secret.provider.type: aws_ssm` it is read from
  `/ak/<prefix>/cost_gateway_api_key`. A separate key for usage reads and budget writes can be set as
  `cost_gateway_admin_key`.
- On AWS, the Terraform modules can create a DynamoDB table for the spend ledger
  (`create_dynamodb_cost_ledger_table`); see the [serverless](../../../ak-deployment/ak-aws/serverless/README.md)
  and [containerized](../../../ak-deployment/ak-aws/containerized/README.md) READMEs.
- See the [cost management guide](https://kernel.yaala.ai/docs/advanced/cost) for the other gateways
  (Agentgateway, Langfuse), the coverage rule and the budget semantics.
