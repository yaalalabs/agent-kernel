# Open Agent Kernel: one identity provider for MCP and A2A

This demo serves one agent over the Model Context Protocol and over Agent2Agent, and authenticates
the callers of both through the same `identity` block. An MCP client and an A2A client send the same
bearer token, and the agent's `whoami` tool reports the same principal for each.

## What it shows

- **One block, every protocol.** `config.yaml` names one identity provider. `server.py` contains no
  authentication code, and neither protocol is configured separately.
- **Where the agent is served.** `registry.agents.assistant.surfaces: [rest, a2a, mcp]` puts the
  agent on each protocol. Leave one out and the agent is not reachable there.
- **A caller without a token.** The two protocols differ, and the tests pin both:

  | Caller | MCP | A2A |
  | --- | --- | --- |
  | Sends the token | Runs as `demo-user` | Runs as `demo-user` |
  | Sends no token | `401`: once an `identity` block exists, MCP serves authenticated callers only | Runs as the anonymous principal, as REST chat does |
  | Sends a token the provider refuses | `401` | `401`, on every route of the agent, its card included |

  Deciding whether an anonymous caller may run the agent at all is the job of an `authorization`
  block; see [Identity and access](https://kernel.yaala.ai/docs/advanced/identity-and-access).
- **What a client is told.** The agent's A2A card (`/a2a/assistant/.well-known/agent-card.json`)
  declares an HTTP bearer security scheme, taken from the configured provider.

[`client.py`](client.py) holds the two clients. Neither does anything specific to Open Agent Kernel
(OAK): FastMCP's client takes the token as `auth=`, and the A2A client sends it as an
`Authorization` header.

`server.py` starts with a plain `RESTGateway.run()`, which runs the queue pipeline in one process on the
in-memory queue. MCP tool calls and A2A messages go through it like REST chat requests, so expect
each reply to take about a second.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start the server with a credential for the demo user:

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export DEMO_TOKEN=demo-secret
    python server.py

MCP is served at `http://localhost:8000/mcp` and the agent's A2A endpoint at
`http://localhost:8000/a2a/assistant`. Point any MCP or A2A client at them with
`Authorization: Bearer demo-secret`.

## Tests

    uv run pytest -s

The tests start `server.py` themselves and need `OPENAI_API_KEY` exported.
