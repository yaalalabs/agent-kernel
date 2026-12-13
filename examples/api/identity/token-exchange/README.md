# Open Agent Kernel: calling a downstream API with an exchanged token (Keycloak and Redis)

This demo shows an agent's tool calling another service on the user's behalf without ever holding
the user's token. The user signs in to Keycloak and calls the agent with the token they got. When the
`list_orders` tool needs the orders API, it asks Open Agent Kernel (OAK) for a token for that API,
and Keycloak exchanges the user's token for one issued to the agent's own client, for the orders API
alone. The orders API is a separate service that knows nothing of OAK: it accepts only tokens whose
audience names it, so it would refuse the user's own token.

Between the request and the tool, the user's token is kept in Redis, encrypted, and deleted when the
run ends. Everything runs on your machine: Keycloak and Redis in Docker, the orders API and the app as
two Python processes.

## What it shows

| Piece | Where | What it does |
| --- | --- | --- |
| `ToolContext.get().credentials.token_for("orders-api")` | the `list_orders` tool in [`app.py`](app.py) | Asks for a token for the orders API; a `CredentialError` comes back as the tool's answer |
| `identity.credentials` | [`config.yaml`](config.yaml) | Keeps the token each request came with, encrypted, in Redis, for that request's run only |
| An `rfc8693` exchanger for `orders-api` | [`config.yaml`](config.yaml) | Exchanges the user's token at Keycloak's token endpoint (OAuth 2.0 Token Exchange, RFC 8693) |
| `registry.agents.orders.identity` | [`config.yaml`](config.yaml) | The client the `orders` agent exchanges as, `ak-agent`, with its secret named, never written |
| The orders API | [`orders_api.py`](orders_api.py) | A downstream service: checks the token's signature, issuer, expiry and audience, and serves the user it names |

## The Keycloak setup

[`docker-compose.yaml`](docker-compose.yaml) starts Keycloak 26.2 in development mode on port 8180
and imports [`keycloak/realm.json`](keycloak/realm.json), and starts Redis on port 6379. The realm `ak`
holds:

- the client `ak-api`, which users sign in through. Audience mappers put `ak-api` and `ak-agent` in
  the `aud` claim of its tokens: `ak-api` because the app accepts only tokens for it, and `ak-agent`
  because Keycloak exchanges a token only for a client its audience names;
- the client `ak-agent`, which the agent exchanges as: confidential (its secret is `ak-agent-secret`,
  a development value), with **standard token exchange** enabled, and an audience mapper for
  `orders-api`, which is what makes that audience available to it;
- the client `orders-api`, the audience the orders API checks for;
- the client `ak-console`, another sign-in app whose tokens name `ak-api` but not `ak-agent`: the app
  accepts them and Keycloak refuses to exchange them;
- the users `alice` (password `alice-password`) and `bob` (`bob-password`). Access tokens live
  300 seconds (`accessTokenLifespan`).

Keycloak 26.2 serves standard token exchange (RFC 8693, between two clients of one realm) with no
feature flag. It decides, not OAK, whether an exchange is allowed: the requesting client must be
confidential with standard token exchange on, the user's token must name it in `aud`, and the
audience asked for must be one the requesting client's tokens may carry.

## The configuration

```yaml
identity:
  provider:
    type: oidc
    issuer: http://localhost:8180/realms/ak
    audience: ak-api
  credentials:
    encryption_key: AK_CREDENTIAL_KEY
    store:
      type: redis
      redis:
        url: redis://localhost:6379
    exchangers:
      - audience: orders-api
        type: rfc8693
        rfc8693:
          token_endpoint: http://localhost:8180/realms/ak/protocol/openid-connect/token

registry:
  agents:
    orders:
      identity:
        client_id: ak-agent
        client_secret_key: AK_AGENT_SECRET
```

- **`provider`** validates the user's token, as in the [`oidc-keycloak`](../oidc-keycloak) example.
- **`credentials`** turns the capability on. The token a request is authenticated with is kept in the
  store under a random reference, encrypted with AES-GCM under the key `encryption_key` names, and
  the principal carries only the reference. It is deleted when the run ends, and expires with the
  token, or after `inbound_ttl` (300 seconds by default), whichever comes first. `redis` keeps each
  entry under `ak:cred:`. A store shared between processes (`redis`, `valkey`, `dynamodb`) refuses to
  start without a key.
- **`exchangers`** maps an audience to the way a token for it is made. `rfc8693` posts the user's
  token to the token endpoint and receives a token for the audience. That token is cached in the
  store, encrypted, for that user, agent, audience, scopes and inbound token, and served again until
  30 seconds before it expires, so a second request with the same token is not exchanged again.
- **`registry.agents.orders.identity`** gives the agent its own client. Keycloak then sees which agent
  acts for the user, and records `ak-agent` as the party the token was issued to (`azp`). An agent can
  declare the same in code with `Module.describe(agent, identity={...})`, and an exchanger can name a
  default client (`client_id`, `client_secret_key` in its `rfc8693` block) for agents that declare
  none.

`AK_CREDENTIAL_KEY` and `AK_AGENT_SECRET` name secrets, read through the secret capability: from the
environment first, then from the secret provider, if you configure one. The key is a base64url-encoded
32-byte value.

The tool itself handles no credential:

```python
async def list_orders() -> str:
    try:
        token = await ToolContext.get().credentials.token_for("orders-api")
    except CredentialError as error:
        return f"Cannot reach the orders API: {error}"
    ...  # GET /orders with Authorization: Bearer <token>
```

A request without a token runs as the anonymous principal, with no credential, so its tool gets
`no inbound credential for this run`. A refused exchange reaches the tool as the error code Keycloak
answered, `access_denied` for an `ak-console` token. Deciding which callers may run the agent at all
is the job of an `authorization` block, which this demo does not configure.

The `oidc` provider, the encryption and the exchanger need the `auth` extra, and the Redis store the
`redis` extra (`agentkernel[auth,redis]`), which `pyproject.toml` declares.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start Keycloak and Redis, then the orders API and the app, each in its own shell:

    docker compose up --detach      # the realm is ready when the next command answers
    curl -s http://localhost:8180/realms/ak/.well-known/openid-configuration

    python orders_api.py            # answers on localhost:8090

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export AK_AGENT_SECRET=ak-agent-secret
    export AK_CREDENTIAL_KEY=$(python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())")
    python app.py

From another shell, sign in as alice and ask the agent for her orders:

    TOKEN=$(curl -s http://localhost:8180/realms/ak/protocol/openid-connect/token \
      -d grant_type=password -d client_id=ak-api -d username=alice -d password=alice-password \
      | python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')

    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H "Authorization: Bearer $TOKEN" \
      -d '{"prompt": "What are my orders?", "session_id": "s1", "agent": "orders"}'

The answer lists `ORD-1001` and `ORD-1002`, for `alice`, requested by `ak-agent`. The same token sent
to the orders API directly is refused:

    curl -s localhost:8090/orders -H "Authorization: Bearer $TOKEN"
    # {"detail":"token refused: InvalidAudienceError"}

To watch what the store holds, run `docker compose exec redis redis-cli monitor` before the request:
the token is written under `ak:cred:<reference>` as ciphertext, read once when the tool asks, and
deleted when the run ends; the exchanged token is written under another `ak:cred:` key, also
encrypted, and expires with the token. Stop Keycloak and Redis with `docker compose down --volumes`.

The password grant is used here because it needs no browser. A real client signs users in with the
authorization code flow; the token it ends up with is handled in exactly the same way.

## Tests

    uv run pytest -s

The suite starts Keycloak and Redis with `docker compose`, waits for both, starts `orders_api.py` and
`app.py`, and takes tokens from the realm's token endpoint. It asserts:

- that the tool reaches the orders API with a token Keycloak exchanged: the orders API serves alice's
  orders and reports `ak-agent` as the client that asked, while it refuses alice's own token;
- from what Redis receives during a run (its `MONITOR` stream), that bob's token is written encrypted
  under `ak:cred:`, read once, and deleted when the run ends;
- that the exchanged token is kept, encrypted, for as long as it lives, and that a second run with the
  same token reads it from the store instead of exchanging again;
- that Keycloak's refusal to exchange an `ak-console` token reaches the tool as `access_denied`, and
  that an anonymous run's tool reports it has no credential.

It needs `OPENAI_API_KEY` exported and a running Docker daemon, and is skipped without Docker. If a
Keycloak already serves the realm on `localhost:8180` and a Redis answers on `localhost:6379`, the
suite uses them and leaves them running.
