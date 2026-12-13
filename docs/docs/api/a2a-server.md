---
sidebar_position: 3
---

# A2A Server

Enable Agent-to-Agent (A2A) communication for agent collaboration.

## What is A2A?

A2A is a protocol for agents to discover and communicate with each other across different systems.

## Enabling A2A

```bash
export AK_A2A__ENABLED=true
export AK_A2A__URL=https://your-domain.com/a2a
export AK_A2A__TASK_STORE_TYPE=in_memory  # 'in_memory' or 'redis'
```

or

```yaml
a2a:
  enabled: true
  url: https://your-domain.com/a2a
  task_store_type: in_memory
```

The A2A routes are mounted on the main REST API server under `/a2a`; use `api.port` (or `AK_API__PORT`) to change the port.

### Choosing which agents are served

Every agent is served over A2A unless its descriptor says otherwise. An agent's `surfaces` lists the
surfaces it is on (`rest`, `a2a`, `mcp`, `agui`); leave it unset and the agent is on all of them. Set it
in configuration, per agent id:

```yaml
registry:
  agents:
    math:
      surfaces: [rest]          # reachable through the REST API only
    triage:
      surfaces: [rest, a2a]     # also served over A2A
```

or in code, where the agent is loaded:

```python
OpenAIModule([triage, math]).describe(math, surfaces=["rest"])
```

The `a2a.agents` list (and `AK_A2A__AGENTS`) no longer exists. A configuration that still sets it stops
the application at startup with a message pointing at `registry.agents.<id>.surfaces`. If A2A is enabled
and no agent is exposed on it, a warning at startup says so; the catalog is then empty and every agent
route answers 404.

The list named the agents A2A served, and every other agent was left out. `surfaces` works the other way
round: an agent with none set is served. To keep what a list did, give **every agent the list left out** a
`surfaces` value without `a2a` before you remove the list. Adding `a2a` to the agents it named is not
enough, since the others are then served too. The same goes for every agent you add later: with no
`surfaces` it is served over A2A, where the list would have kept it out.

In a split deployment the process that mounts the A2A routes applies its own `registry.agents` block to the
agents it serves, so set `surfaces` in that process's configuration (or in one file both processes read).

## Starting A2A Server

```python
from agentkernel.api import RESTAPI

if __name__ == "__main__":
    RESTAPI.run()
```

### How A2A requests run

A2A always goes through the [queue pipeline](../advanced/queue-mode-guide.md), like a REST chat
request: each message is put on the input queue, the agent runner executes it, and the reply is
read back from the response store. The agent never runs on the HTTP request thread; it runs in a
separate process only in split deployments.

| How the app starts | A2A |
|---|---|
| `RESTAPI.run()` with no `execution.queues` block (the laptop default) | ✅ one process, in-memory queue |
| `IOHandler.run(handlers=[...])`, any transport | ✅ through the queue |
| `CloudRun.run()` on GCP, any transport | ✅ through the queue (it starts `IOHandler`) |
| `LambdaProtocolHost` in the AWS Lambda request handler (REST modes, `sqs` transport) | ✅ through the queue, see [On AWS Lambda](#on-aws-lambda) |
| `RESTAPI.run(handlers=[...])`, `RESTAPI.run()` on SQS/Kafka/NATS/Pub/Sub/Service Bus, `AWSWebsocketAPI` with no queue (with one it starts `IOHandler`) | ❌ refuses to start (`AKConfigError`): these start no agent runner |

- **Split deployments** (SQS, Kafka, NATS, Pub/Sub or Service Bus, with the agent runner in its own process): agent
  cards are built from the [agent registry](../core-concepts/configuration.md#agent-registry), so the IO process has
  to know the agents. Either import the same agent modules in the IO process as in the runner, or share the registry
  (`registry.type: redis`, `valkey` or `dynamodb`) so the IO process reads the descriptors the runner registered. Cards
  are built once, when the IO process starts: start the runner first and let it finish loading its agents, and restart
  the IO process after adding an agent or when it started before the runner had registered. An IO process whose
  registry knows no agent logs a warning and serves an empty catalog.
  A message goes to whichever agent runner takes it from the input queue, so every runner on that queue has to host
  every agent served here: a card for an agent only some of them load answers with an error whenever another takes
  the message.
  The response store must be shared (`redis`, `valkey` or `dynamodb`) in every execution mode.
- **Latency**: the reply is picked up by polling the response store, so it takes at least one
  `execution.response_store.delay` (1 s without a `response_store` block), and the wait gives up
  after `retry_count` reads (about 59 s without a block).
- **Execution mode**: A2A ignores `execution.mode` and always waits for one whole reply.

### On AWS Lambda

The request-handler Lambda serves A2A through `LambdaProtocolHost`, in `rest` or `rest_polling` with
`queue_mode = true`. The host runs the same A2A routes the pipeline's `IOHandler` serves and hands each call to the
unchanged queue workers. Set up the host, the Terraform flag (`enable_a2a_server`) and the authentication (the request handler's own `identity` block, no authorizer) as in
[A2A and MCP on Lambda](../deployment/aws-serverless.md#a2a-and-mcp-on-lambda). On Lambda:

- **29 seconds.** API Gateway stops waiting at 29 s, so the whole call (queue time plus the agent run) has to fit. The host
  refuses to start when `(retry_count - 1) x delay` is above 27 s (2 s are kept for the enqueue and the last store read).
- **Task store.** `tasks/get` across instances is not supported, on Lambda or ECS: both `a2a.task_store_type` values (`in_memory`, `redis`) keep tasks in the memory of one process.
- **No streaming.** `message:stream` is not supported on Lambda.
- **Public URL.** `a2a.url` has to be the API's public URL, stage and base path included: it is what the agent card advertises.
- **WebSocket modes** (`websocket`, `websocket_streaming`) are not supported; it is tracked in #985.

### Authentication

The A2A routes are mounted on the REST server, so the identity dependency applies to them as to every
other route. With an `identity` block, a `message:send` carrying `Authorization: Bearer <credential>`
runs as the principal the identity provider resolves (the executor hands it to the queued request, so
the agent, its hooks and its tools see the caller), a refused credential is a 401, and a request without
one runs as the anonymous principal. Without an `identity` block every request is anonymous. The
providers (`static`, `oidc` for Auth0, Keycloak, Okta or any OpenID Connect issuer, `cognito`, `entra`,
`firebase`) are described in [Identity and access](../advanced/identity-and-access.md).

With an `identity` block, every agent card also tells a client how to authenticate. It declares one
security scheme and names it as the card's security requirement, on the card and on each skill: HTTP
bearer for the `static` provider and for a provider of your own, OpenID Connect with the issuer's
discovery URL for the `oidc` family. Without an `identity` block a card declares no security.

The card states how a client is expected to call. Without an `authorization` block the server does not
turn an uncredentialed call away: a `message:send` without a credential still runs as the anonymous
principal, so a client that follows the card always authenticates while one that ignores it is served
anonymously.

### Access

An [`authorization`](../advanced/identity-and-access.md#authorization) block makes the A2A surface answer
for the caller:

- **The catalog and the cards are the caller's own.** `/a2a/catalog` lists the cards of the agents the
  caller may see, and a card lists the skills the caller is offered: a skill that stands for a tool the
  caller's level does not reach is left out, and a skill you declared yourself stays. Both responses
  carry `Vary: Authorization`, and a card's `ETag` is computed from the card as it is served, so a cache
  never hands one caller's card to another.
- **An agent the caller may not see answers 404** on every one of its routes, the card included, with
  the response of an agent that is not served at all. So does any other request under
  `/a2a/<name>/`: a name that is not served, a path no route has, or a method a route does not take
  (which is a 405 without the block).
- **An agent the caller sees and holds no level on answers 403** on the message and task routes, before
  the request reaches the agent. Its card is still served.
- A request with a credential the identity provider refuses is a 401 on any path under `/a2a/<name>/`.

## Agent Capabilities

Each exposed agent automatically publishes an A2A **agent card**. OAK builds the card from the
agent's **descriptor**, the record the agent registry keeps for it, so every framework gets a card the same way.

- **Name, description and version** are the descriptor's. The description is catalog text, never the agent's
  instructions: what you declare, or by default the description your framework keeps for the agent where it
  has one apart from the instructions
  ([which field per framework](../core-concepts/module.md#describing-an-agent)). A2A requires the field, so an
  agent with neither gets a card that says only `The '<id>' agent.`, and a warning at startup names each agent
  served that way. A skill with no description
  gets a sentence of the same kind. Declare the description where the agent is loaded, or per agent id in
  configuration:

  ```python
  OpenAIModule([triage]).describe(triage, description="Routes a question to the right specialist", version="1.2.0")
  ```

  ```yaml
  registry:
    agents:
      triage:
        description: Routes a question to the right specialist
        version: "1.2.0"   # quoted: YAML reads 1.2 or 2 as a number, which is refused
  ```

- **Skills:** one per tool the agent has, with the tool's own description. Pass `skills=[...]` to
  `Module.describe` to publish a list of your own instead.
- **Protocol:** A2A 1.0 over HTTP+JSON, built on `a2a-sdk` 1.2.3 (pinned exactly). The card has one
  entry in `supportedInterfaces`: `{a2a.url}/{agent}`, protocol version `1.0`.
- **Modes:** `text/plain` in and out. An agent whose replies the [A2UI capability](../advanced/a2ui.md)
  labels also lists `application/a2ui+json` as an output mode, and declares the A2UI extension
  (`https://a2ui.org/a2a-extension/a2ui/v0.9.1`, not required) in `capabilities.extensions`.
- **Every framework:** the card needs nothing from the framework adapter, so Google ADK agents are served
  over A2A like the rest.

## Agent Discovery

List all exposed agent cards:

```http
GET /a2a/catalog
```

Each agent also serves its own well-known card:

```http
GET /a2a/{agent}/.well-known/agent-card.json
```

## Agent Communication

Each agent is mounted under `/a2a/{agent}` with the standard A2A 1.0 REST routes (provided by the A2A SDK). Requests must carry the `A2A-Version: 1.0` header; the SDK's `ClientFactory` sets it for you.

| Route | Purpose |
|-------|---------|
| `POST /a2a/{agent}/message:send` | Send a message to the agent |
| `POST /a2a/{agent}/message:stream` | Refused: Open Agent Kernel's cards declare `streaming: false`, so use `message:send` |
| `GET /a2a/{agent}/tasks` | List tasks |
| `GET /a2a/{agent}/tasks/{id}` | Get a task |
| `POST /a2a/{agent}/tasks/{id}:cancel` | Cancel a task (unsupported: the executor implements neither cancellation nor streaming) |
| `GET`/`POST /a2a/{agent}/tasks/{id}:subscribe` | Subscribe to task updates |
| `GET /a2a/{agent}/extendedAgentCard` | Get the authenticated agent card (if supported) |

Incoming A2A messages are executed by the agent runner through the queue pipeline, exactly like a REST chat request: hooks, guardrails, and session persistence all apply. The A2A `context_id` is the OAK session, so one conversation's messages are processed in order.

**Replies:**

- A text reply is one text part. A structured reply **without** a media type is one text part
  holding its JSON, so a text-only client can always read it.
- A structured reply **with** a media type (an A2UI reply, labelled by the A2UI capability) is one
  **data part**. The label is on the part's `mediaType` and in `metadata.mimeType`, the key A2UI
  clients read. An A2UI object is sent as a one-item list, since the A2UI binding requires a list
  of messages.
- Data parts carry numbers as doubles (protobuf `Value`): an integer `1` reaches a Python client
  as `1.0`, and integers above 2^53 lose precision. Send such values as strings.
- A failure is an A2A `InternalError` (HTTP 500) whose message is generic; the details are in the
  server logs only.

### Migrating from A2A 0.3

OAK serves A2A 1.0 only. A 0.3 client gets 404 on the old `/a2a/{agent}/v1/...` routes, and
400 on the new ones (a request without `A2A-Version: 1.0` is read as 0.3). To upgrade a caller:

- Use an `a2a-sdk` 1.x client, and build it with `ClientFactory` (pass
  `supported_protocol_bindings=["HTTP+JSON"]`), or set the `A2A-Version: 1.0` header yourself.
- Read the card's endpoint from `supportedInterfaces`; the card no longer has `url` or
  `preferredTransport`, and its JSON is camelCase.
- Code that builds `a2a` types (your own client) moves to the 1.x protobuf types, e.g. `Part(text=...)`,
  `Role.ROLE_USER`, `SendMessageRequest(message=...)`. A framework adapter of your own no longer builds a card:
  `get_a2a_card()` is gone, and the card comes from the agent's descriptor.

## Multi-Agent Network

```mermaid
graph LR
    A[OAK Agent 1] -->|A2A| B[OAK Agent 2]
    B -->|A2A| C[Third-Party Agent 3]
    C -->|A2A| A
    A -->|A2A| D[Third-Party Agent 4]

    style A fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```
