---
sidebar_position: 2
---

# MCP Server

Expose agents using the Model Context Protocol (MCP).

## What is MCP?

MCP (Model Context Protocol) is a standardized protocol for AI systems to interact with external tools and data sources.

> **Protocol versions**: the server speaks MCP 2026-07-28 and 2025-11-25, agreed per connection. A 2026-07-28 client
> sends no handshake and no `Mcp-Session-Id`, so `fastmcp.Client.ping()` is not available on it; call `list_tools()`
> to check the server is up. Conversation state never depends on the MCP session: it follows the `session_id` tool argument.

## Enabling MCP

```bash
export AK_MCP__ENABLED=true
```
or
```yaml
mcp:
  enabled: true
```

> **Endpoint**: The MCP server is always mounted at `/mcp` on the main API server. The full endpoint is `http://{api.host}:{api.port}/mcp`. Use `api.port` (or `AK_API__PORT`) to change the port.

## Starting MCP Server

```python
from agentkernel.api import RESTAPI

if __name__ == "__main__":
    RESTAPI.run()
```

## Agent as MCP Tool

Agents are automatically exposed as MCP tools if you set `mcp.expose_agents` to `true`. Each agent becomes one
tool, named by the agent's id and taking a `prompt` and a `session_id`.

The tool's description is the agent's description, the catalog text in its descriptor. A client model chooses a
tool by that text. It defaults to the description your framework keeps for the agent, where it has one apart
from the instructions ([which field per framework](../core-concepts/module.md#describing-an-agent)); declare
one for every other agent you expose, or to replace the default, either where the agent is loaded or per agent
id in configuration:

```python
OpenAIModule([math]).describe(math, description="Solves math problems and returns the final answer")
```

```yaml
registry:
  agents:
    math:
      description: Solves math problems and returns the final answer
```

An agent's instructions are never published. An agent with no description still gets a tool, described
only as `Sends a prompt to the '<id>' agent and returns its reply.`, and a warning at startup names it.

Every agent is exposed unless its descriptor's `surfaces` leaves `mcp` out (`rest`, `a2a`, `mcp`, `agui`; unset
means all of them):

```yaml
registry:
  agents:
    history:
      surfaces: [rest]   # not an MCP tool
```

The `mcp.agents` list (and `AK_MCP__AGENTS`) no longer exists; a configuration that still sets it stops the
application at startup with a message pointing at `registry.agents.<id>.surfaces`. If agent tools are enabled and
no agent is exposed on `mcp`, a warning at startup says so.

The list named the agents that became tools, and every other agent was left out. `surfaces` works the other way
round: an agent with none set is exposed. To keep what a list did, give **every agent the list left out** a
`surfaces` value without `mcp` before you remove the list, and do the same for every agent you add later: with
no `surfaces` it becomes a tool, where the list would have kept it out. In a split deployment the process that serves MCP
applies its own `registry.agents` block, so set `surfaces` in that process's configuration (or in one file both
processes read).

An agent tool call always goes through the [queue pipeline](../advanced/queue-mode-guide.md), like a
REST chat request: it is put on the input queue, the agent runner executes it, and the reply is read
back from the response store. The tool's `session_id` argument is the Open Agent Kernel session.

| How the app starts | MCP with `expose_agents: true` |
|---|---|
| `RESTAPI.run()` with no `execution.queues` block (the laptop default) | ✅ one process, in-memory queue |
| `IOHandler.run(handlers=[...])`, any transport | ✅ through the queue |
| `CloudRun.run()` on GCP, any transport | ✅ through the queue (it starts `IOHandler`) |
| `LambdaProtocolHost` in the AWS Lambda request handler (REST modes, `sqs` transport) | ✅ through the queue, see [On AWS Lambda](#on-aws-lambda) |
| `RESTAPI.run(handlers=[...])`, `RESTAPI.run()` on SQS/Kafka/NATS/Pub/Sub/Service Bus, `AWSWebsocketAPI` with no queue (with one it starts `IOHandler`) | ❌ refuses to start (`AKConfigError`): these start no agent runner |

- **Split deployments** (SQS, Kafka, NATS, Pub/Sub or Service Bus, with the agent runner in its own process): agent
  tools are built from the [agent registry](../core-concepts/configuration.md#agent-registry), so the IO process has
  to know the agents. Either import the same agent modules in the IO process as in the runner, or share the registry
  (`registry.type: redis`, `valkey` or `dynamodb`) so the IO process reads the descriptors the runner registered. Tools
  are registered once, when the IO process starts: start the runner first and let it finish loading its agents, and
  restart the IO process after adding an agent or when it started before the runner had registered. An IO process
  whose registry knows no agent logs a warning and lists no agent tools. A call goes to whichever agent runner takes
  it from the input queue, so every runner on that queue has to host every agent exposed here. The
  response store must be shared (`redis`, `valkey` or `dynamodb`) in every execution mode. With more
  than one IO replica behind a load balancer, set `mcp.stateless_http: true` for older (2025-11-25)
  clients, since their stateful MCP session is pinned to one replica. 2026-07-28 clients are always
  stateless and can reach any replica.
- **Latency**: the reply is picked up by polling the response store, so it takes at least one
  `execution.response_store.delay` (1 s without a `response_store` block), and the wait gives up
  after `retry_count` reads (about 59 s without a block).
- **Errors**: a failed run, a timeout or any other error reaches the client as a `ToolError` with a
  fixed message; the details go to the server logs only. A call for an agent that is not the caller's
  to run is the `ToolError` `Agent not available` (see [Access](#access)).
- **Execution mode**: MCP ignores `execution.mode` and always waits for one whole reply.

### On AWS Lambda

The request-handler Lambda serves MCP through `LambdaProtocolHost`, in `rest_sync` or `rest_async` with
`queue_mode = true` (set up in [A2A and MCP on Lambda](../deployment/aws-serverless.md#a2a-and-mcp-on-lambda)). On Lambda:

- **Stateless only.** Set `mcp.stateless_http: true`: the next call may reach another Lambda instance. The host refuses to start without it.
- **`GET /mcp` is a 405.** A stateless server has no server push.
- **29 seconds.** The same wait budget as A2A: API Gateway stops waiting at 29 s.
- **No streaming.** The streamed reply is buffered and returned whole.
- **Authentication.** The `/mcp` routes carry no API Gateway authorizer: FastMCP, in the request handler, refuses a missing or bad
  token, so that Lambda's `config.yaml` must carry the `identity` block.
- **Login metadata.** The OAuth metadata an OpenID provider advertises lives at the root of the host, which neither this deployment
  nor ECS routes, so that discovery is not supported.
- **Public URL.** `mcp.url` has to be the API's public URL.

## Custom Tools

Expose custom tools via MCP:

```python
from agentkernel.mcp import MCP
from agentkernel.api import RESTAPI

mcp = MCP.get()

@mcp.tool
def custom_tool(param: str) -> str:
    return f"Processed: {param}"

RESTAPI.run()
```

Custom tools are your application's own code: they run in the web-server process, not through the
queue. An MCP server with `expose_agents: false` serves only these tools, so it runs no agent and
starts on any entry point.

## Authentication

With an `identity` block configured, the MCP server requires a bearer token on every call: FastMCP
reads the `Authorization` header, the configured identity provider verifies the token, and a call
without a token, or with one the provider refuses, is a 401 before any tool runs. The principal rides
the queued request, so an agent tool call reaches the agent, its hooks and its tools as the caller
(`ToolContext.get().principal`). Without an `identity` block the server stays open and every call runs
as the anonymous principal. A client passes the credential as a bearer token, for example
`fastmcp.Client(url, auth="<credential>")`. The providers (`static`, `oidc` for Auth0, Keycloak, Okta
or any OpenID Connect issuer, `cognito`, `entra`, `firebase`) are described in
[Identity and access](../advanced/identity-and-access.md).

With an OpenID-family provider (`oidc`, `cognito`, `entra`, `firebase`) the 401 also tells an MCP
client where to sign in: its `WWW-Authenticate` header carries
`resource_metadata="<origin>/.well-known/oauth-protected-resource/mcp/"`, and `RESTAPI` serves that
RFC 9728 document at the app root, naming `<mcp.url>/` as the protected resource and the issuer as its
authorization server. `<origin>` is the scheme and host of `mcp.url`, so set `mcp.url` to the address
clients use (behind a proxy or load balancer, the public one); the default `http://localhost:8000/mcp`
fits a local run only. A bearer-scheme provider such as `static` publishes no metadata.

### Access

An [`authorization`](../advanced/identity-and-access.md#authorization) block makes the tool list the
caller's own. `tools/list` returns the agent tools of the agents the caller may see, and a call to the
tool of an agent it may not see is answered like a call to a tool that does not exist. An agent the
caller sees and holds no level on is listed, and calling it is the `ToolError` `Agent not available`,
refused before the request is queued. The check runs on every request, for that request's caller.
Tools your application adds itself are not agent tools and are not filtered. Without the block every
agent exposed on `mcp` is listed to every caller.

## Configuration

```yaml
mcp:
  enabled: true
  expose_agents: true
  url: https://agents.example.com/mcp  # Public URL of the endpoint (default: http://localhost:8000/mcp)
  stateless_http: false  # Serve older (2025-11-25) clients statelessly; 2026-07-28 clients always are
```

## Integration

Use agents from other AI systems:

```python
result = mcp_client.call_tool(
    "custom_tool",
    {"param": "Hello!"}
)
```

## Structured replies

A tool returns the agent's reply as text, unless that reply carries a format label: set by the
[A2UI capability](../advanced/a2ui.md) or by an application post-hook. A labelled reply arrives as
`structuredContent`, with the format in MCP's own `_meta` slot:

```json
{
  "structuredContent": {"version": "v1.0", "createSurface": {"surfaceId": "s1"}},
  "_meta": {"media_type": "application/a2ui+json"}
}
```

fastmcp emits a text block alongside it, so a client reading only text blocks keeps working. Every
unlabelled reply, text, image, or structured-but-unlabelled, returns exactly the string it always
did.

A payload that is a JSON **array** rather than an object is the one case that changes shape. MCP
requires `structuredContent` to be an object, so the array travels under a `result` key with the
flag that tells a client to unwrap it again:

```json
{
  "structuredContent": {"result": [{"createSurface": {"surfaceId": "s1"}}]},
  "_meta": {"media_type": "application/a2ui+json", "fastmcp": {"wrap_result": true}}
}
```

A fastmcp client hands you the array itself; any other client reads it from `result`.

Note that `_meta` is optional in MCP: a host is free to drop it, in which case the client receives
the payload without knowing its format.
