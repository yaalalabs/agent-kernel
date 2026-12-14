---
name: ak-add-capabilities
description: >
  Add capabilities to an existing Open Agent Kernel project. This skill guides you through
  adding guardrails, tracing/observability, session persistence, knowledge bases, MCP server,
  A2A server, AG-UI server, pre/post hooks, multimodal support, conversation thread support,
  scheduled tasks (deferred and recurring chat execution), the sandbox capability
  (isolated code execution), identity and authentication (who may call: an identity
  provider such as Auth0, Keycloak or Okta through oidc, Amazon Cognito, Microsoft Entra ID,
  Firebase, static credentials or your own, plus role mapping), access control (an authorization
  block granting callers a level on agents, with a per-agent tool policy, its grants in
  configuration or in a policy engine: Casbin, OpenFGA or any AuthZEN decision point), credentials for
  downstream calls (a tool calling another service as the caller, with OAuth 2.0 token exchange), the agent registry (describing agents
  for the catalog, A2A cards and MCP tools, choosing the surfaces each agent is served on, and sharing
  the registry between processes), and secret resolution (environment first, then AWS SSM
  Parameter Store, Kubernetes Secrets mounted into the pod, or a custom provider). Session
  persistence supports Redis, DynamoDB (AWS), Cosmos DB (Azure), and Firestore (GCP).
  Conversation threads support in-memory, Redis, Valkey, DynamoDB (AWS), Firestore (GCP),
  and Cosmos DB (Azure) backends. Generates configuration and code changes needed.
license: Apache-2.0
metadata:
  author: yaalalabs
  version: "0.10.2"
  category: user
---

# Add Capabilities

Use this skill to enhance your Open Agent Kernel project with additional capabilities.

## Instructions for the Agent

When the user wants to add a capability, follow this workflow:

### Step 1: Identify the Project

Check for an existing OAK project with `pyproject.toml` and agent definition file.

### Step 2: Ask Which Capability

Which capability would you like to add?

1. **Guardrails** — Content safety filters for input and/or output
2. **Tracing** — Observability and monitoring (Langfuse, OpenLLMetry, Pydantic Logfire, or AWS CloudWatch)
3. **Session Persistence** — Durable conversation state (Redis, DynamoDB, Cosmos DB, Firestore)
4. **Knowledge Base** — Durable cross-session knowledge tools (ChromaDB, Neo4j, Starburst, Open Knowledge Format markdown bundle, or custom backend)
5. **MCP Server** — Expose agents as Model Context Protocol tools
6. **A2A Server** — Agent-to-Agent communication protocol
7. **Hooks** — Custom pre/post processing (RAG, logging, prompt modification)
8. **Multimodal** — Image and file attachment support
9. **Conversation Threads** — Persistent, named conversation history keyed by `session_id`
10. **Sandbox** — Isolated code/command execution with pluggable providers, workload profiles, policy, and per-user identity
11. **AG-UI Server** — Stream any agent to an AG-UI-compliant frontend (text, tool calls, reasoning, shared state)
12. **Scheduled Tasks** — Deferred and recurring chat execution (a `schedule` block on a chat request, management routes, agent tools)
13. **Secret Resolution** — Read API keys through `SecretManager` (environment first, then AWS SSM Parameter Store, Kubernetes Secrets mounted into the pod, or a custom provider)
14. **Human in the Loop** — Pause a run for a person's approval or answer and resume from their decision (a gated tool or an interrupt, a `resume` block on the next request)
15. **A2UI** — Let an agent answer with an interface instead of prose: its JSON reply is labelled so the client receives a document, not a string
16. **Identity** - Authenticate callers through a configured identity provider (static credentials, any OIDC issuer such as Auth0, Keycloak or Okta, Amazon Cognito, Microsoft Entra ID, Firebase, or your own) and read the caller as a `Principal` in tools and hooks; an optional `authorization` block then grants principals a level on agents, so each caller runs and is listed only the agents it may, with the grants written in configuration or held by a policy engine (Casbin, OpenFGA, or an AuthZEN decision point such as Cerbos); and a tool can call another service as the caller, with a token exchanged for it at the authorization server (OAuth 2.0 Token Exchange)
17. **Agent Registry** - Describe each agent for the catalog (`GET /api/v1/agents`), A2A cards and MCP tools, choose the surfaces it is served on, and share the registry between processes (Redis, Valkey or DynamoDB)
18. **Cost Management** - Send every model call through an LLM gateway (LiteLLM Proxy or Agentgateway) as the calling user, with a key and budget per user, budget changes through your own rule, and each user's usage read back over `/api/v1/cost`

### Step 3: Generate Changes

---

#### Guardrails

**Ask:** Input guardrails, output guardrails, or both? Which provider — OpenAI, AWS Bedrock, or Walled AI?

**For OpenAI Guardrails:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api]>=0.10.2",
    # OpenAI guardrails use the openai extra — already included if using OpenAI framework
]
```

2. Create `guardrails_input.json`:
```json
[
  {
    "type": "moderation",
    "moderation_config": {
      "content_type": ["violence", "sexual", "harassment", "self-harm"],
      "threshold": 0.5
    }
  },
  {
    "type": "jailbreak",
    "jailbreak_config": {}
  }
]
```

3. Create `guardrails_output.json`:
```json
[
  {
    "type": "pii_detection",
    "pii_config": {
      "output_handling": "block",
      "entities": ["email_address", "phone_number", "ssn"]
    }
  }
]
```

4. Update `config.yaml`:
```yaml
guardrail:
  input:
    enabled: true
    type: openai
    model: gpt-6-luna
    config_path: guardrails_input.json
  output:
    enabled: true
    type: openai
    config_path: guardrails_output.json
```

**For AWS Bedrock Guardrails:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,aws]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
guardrail:
  input:
    enabled: true
    type: bedrock
    guardrail_id: "<your-bedrock-guardrail-id>"
    guardrail_version: "DRAFT"
  output:
    enabled: true
    type: bedrock
    guardrail_id: "<your-bedrock-guardrail-id>"
    guardrail_version: "DRAFT"
```

3. Prerequisites: Create a guardrail in AWS Bedrock Console and note the guardrail ID.

**For Walled AI Guardrails:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,walledai]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
guardrail:
  input:
    enabled: true
    type: walledai
    pii: true   # enable PII redaction on input
  output:
    enabled: true
    type: walledai
    pii: true   # enable PII unmasking on output
```

3. Set the environment variable:
```bash
export WALLED_API_KEY="your-walledai-api-key"
```

4. **How it works:**
   - **Input**: Text is checked for safety via `WalledProtect`. If unsafe, the request is blocked. If `pii: true`, text is redacted via `WalledRedact` and the PII mapping is stored in the session's non-volatile cache.
   - **Output**: If `pii: true`, redacted placeholders in the agent's reply are replaced with the original values using the stored mapping.

---

#### Tracing (Observability)

**Ask:** Which tracing backend — Langfuse, OpenLLMetry (Traceloop), Pydantic Logfire, or AWS CloudWatch?

**For Langfuse:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,langfuse]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
trace:
  enabled: true
  type: langfuse
```

3. Set environment variables:
```bash
export LANGFUSE_PUBLIC_KEY="pk-..."
export LANGFUSE_SECRET_KEY="sk-..."
export LANGFUSE_HOST="https://cloud.langfuse.com"   # or self-hosted URL
```

4. No code changes needed — tracing is automatically applied to all agent executions.

**For OpenLLMetry (Traceloop):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,openllmetry]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
trace:
  enabled: true
  type: openllmetry
```

3. Set environment variables per the Traceloop documentation.

**For Pydantic Logfire:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,logfire]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
trace:
  enabled: true
  type: logfire
```

3. Set the write token (optional — without it, Logfire runs locally and does not ship traces):
```bash
export LOGFIRE_TOKEN="your-write-token"
```

4. No code changes needed — tracing is automatically applied to all agent executions.

**For AWS CloudWatch:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,cloudwatch]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
trace:
  enabled: true
  type: cloudwatch
```

3. Set the region; credentials come from the standard AWS chain (env, profile, SSO, or instance/task role):
```bash
export AWS_REGION="us-east-1"
# Optional: export through the CloudWatch agent or an OpenTelemetry collector instead of straight to X-Ray
# export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://localhost:4318/v1/traces"
```

4. One-time AWS setup: enable CloudWatch Transaction Search in the account, and attach the
`AWSXrayWriteOnlyAccess` managed policy to the role that runs the agent.

5. No code changes needed — tracing is automatically applied to all agent executions.

**Fetching spans back (any of the four backends):** to read recorded spans into Python (e.g. to evaluate
recent runs), call `Trace.get().fetch_spans(...)` with provider-neutral filters; results are `FetchedSpan`s, oldest first (each has a `status` of `UNSET`, `OK` or `ERROR`):

```python
from datetime import timedelta

from agentkernel.trace import SpanKind, Trace

tool_calls = Trace.get().fetch_spans(last=timedelta(hours=6), kinds=[SpanKind.TOOL])
spans = Trace.get().fetch_spans(session_id="session-123", limit=500)
tokens = sum(span.usage.total_tokens or 0 for span in spans if span.usage)  # span.usage: tokens and cost per model call

# Whole traces (spans grouped by trace, with the root, input/output and summed usage); skip a trace whose root is missing
for trace in Trace.get().fetch_traces(session_id="session-123"):
    if trace.root is not None:
        print(trace.user_input, trace.output, trace.usage)
```

- Langfuse and OpenLLMetry reuse the sending credentials.
- Logfire needs a separate read token: `export LOGFIRE_READ_TOKEN="..."`. It and `TRACELOOP_API_KEY` are read
  through `SecretManager`, so they can also come from AWS SSM (`secret.provider.type: aws_ssm`).
- CloudWatch reads `aws/spans` through Logs Insights, so the identity needs `logs:StartQuery`,
  `logs:GetQueryResults` and `logs:StopQuery` (`AWSXrayWriteOnlyAccess` does not grant them).
- Full filter list and provider limits: [Traceability guide](https://kernel.yaala.ai/docs/advanced/traceability#fetching-spans-back).
- End-to-end example (fetch a session's traces, grade them with Opik judges, store the scores in DynamoDB):
  [`examples/aws-serverless/openai-langfuse-trace-evaluation`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/openai-langfuse-trace-evaluation).

---

#### Session Persistence

**Ask:** Which backend — Redis, DynamoDB (AWS), Cosmos DB (Azure), or Firestore (GCP)?

**For Redis:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,redis]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
session:
  type: redis
  cache: 256                    # LRU cache size (optional, improves performance)
  redis:
    prefix: "ak:<project>:"    # Key prefix for namespacing
    url: "redis://localhost:6379"
    ttl: 3600                   # Session TTL in seconds (optional)
```

**For DynamoDB:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,aws]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
session:
  type: dynamodb
  cache: 256
  dynamodb:
    table_name: "<your-table-name>"
    region: "us-east-1"
    ttl: 3600
```

3. Create a DynamoDB table with partition key `session_id` (String) and sort key `key` (String). Enable TTL on `expiry_time` attribute.

**For Cosmos DB:**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,azure]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
session:
  type: cosmosdb
  cache: 256
  cosmosdb:
    endpoint: "https://<account>.table.cosmos.azure.com:443/"
    table_name: "<your-table-name>"
    ttl: 3600
```

3. Set `AZURE_COSMOS_KEY` environment variable.

**For Firestore (GCP):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,gcp]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
session:
  type: firestore
  cache: 256
  firestore:
    collection_name: "ak_sessions"
    project_id: "<your-gcp-project-id>"   # optional, inferred from ADC if omitted
    ttl: 604800
```

3. Enable a TTL policy on the Firestore collection pointing to the `expiry_time` field for automatic document expiry.

---

#### Knowledge Base

Add durable knowledge tools that your agents can query and update across sessions.

**Ask:** Which backend do you want to use?
- ChromaDB (semantic/vector)
- Neo4j (graph/relationships)
- Starburst (read-only SQL via Trino)
- Open Knowledge Format bundle (a directory of markdown documents, on disk or in S3 — no database to run)
- Custom adapter (developer extension)

**1. Update `pyproject.toml` dependencies based on backend:**

```toml
dependencies = [
  "agentkernel[openai,api,chromadb]>=0.10.2",  # for Chroma
  # or "agentkernel[openai,api,neo4j]>=0.10.2"
  # or "agentkernel[openai,api,trino]>=0.10.2"
  # OKF needs NO extra - pyyaml is a core dependency:
  #    "agentkernel[openai,api]>=0.10.2"
  # ...unless the bundle is served from S3, which uses the aws extra:
  #    "agentkernel[openai,api,aws]>=0.10.2"
]
```

**2. Configure backend + `KnowledgeBuilder` in your agent file (OpenAI example):**

```python
from agents import Agent
from agentkernel.cli import CLI
from agentkernel.knowledgebase.chroma import ChromaManager
from agentkernel.knowledgebase.knowledgebuilder import KnowledgeBuilder
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder

backend = ChromaManager(name="ChromaDB").add_schema(
  {
    "description": "Semantic vector store for unstructured facts",
    "store_payload": {"text": "string", "source": "string"},
    "read_payload": {"query": "string", "limit": "int"},
  }
)

kb = KnowledgeBuilder([backend])
kb_tools = kb.build()  # -> get_schemas, read_kb, write_kb, get_all_kb_descriptions
                      #    (+ search_kb / fetch_kb / browse_kb when a registered
                      #     backend declares those capabilities - see step 4)
                      # build(writable=False) omits write_kb for a read-only agent

router = Agent(
  name="kb_router",
  instructions="Call get_schemas() first, then route reads/writes to the correct backend.",
  tools=OpenAIToolBuilder.bind(kb_tools),
)

OpenAIModule([router])

if __name__ == "__main__":
  CLI.main()
```

**3. Multi-backend routing with semantic placeholders (for Starburst or mixed backends):**

```python
kb = KnowledgeBuilder(
  [backend_a, backend_b],
  semantic_map={
    "<SHEETS_SOURCE>": "TABLE(kb_sheets.system.sheet(id => 'SHEET_ID'))",
    "<MONGO_SOURCE>": "mongodb.default.clients",
  },
)
```

**4. Backend notes:**
- `ChromaManager`: semantic search and fuzzy retrieval. Declares `search` + `writable`.
- `Neo4jManager`: entity/relationship graphs and Cypher queries. Declares `query` + `writable`.
- `StarburstManager`: **read-only** - it declares `writable=False`, so `write_kb` reports it as
  read-only instead of writing. Use `read_kb`; there is no way to mis-route a write into silent
  data loss.
- `OKFManager`: an Open Knowledge Format bundle. Declares `search` (lexical), `fetch`, `browse` and
  `derives_schema`, and inherits the store's writability.

**Which tools the agent gets is decided by those declarations.** Four are always built
(`get_schemas`, `read_kb`, `write_kb`, `get_all_kb_descriptions`), unless `build(writable=False)` drops
`write_kb` for an agent that must never write. `fetch_kb`, `browse_kb` and `search_kb` are added when a
registered backend declares `fetch` / `browse` / `search`. So a Neo4j or Starburst app gets four tools,
a Chroma app five, and an OKF app seven — the agent's prompt never names an operation nothing can
serve.

**4a. Open Knowledge Format bundle:**

```python
from agentkernel.knowledgebase import DocumentStore, KnowledgeBuilder, LocalDocumentStore, OKFManager

# A directory of markdown documents with YAML frontmatter. Read-only because a bundle checked
# into git is a knowledge source, not a scratchpad; store writability folds into the backend's
# declaration, so this one keyword is what makes write_kb report it as read-only.
backend = OKFManager(
  LocalDocumentStore("./bundle", writable=False),
  name="OKF",
  description="Markdown knowledge bundle: one concept per topic, in browsable namespaces.",
)

# Same bundle from S3 - a store swap, not a backend change (needs the aws extra):
# backend = OKFManager(DocumentStore.from_uri("s3://my-bucket/bundles/kb"), name="OKF")

kb_tools = KnowledgeBuilder([backend]).build()
```

There is **no `add_schema()` call**: `OKFManager` declares `derives_schema=True` and answers
`get_schemas()` from the bundle itself. Tell the agent to `browse_kb` a namespace, then `fetch_kb` the
concept path it saw — only `fetch_kb` returns a full document body. See
`examples/cli/knowledgebase/openai/okf/` for a runnable demo with a checked-in bundle.

**5. Environment variables (examples):**

```bash
# Neo4j
export NEO4J_URI="bolt://localhost:7687"
export NEO4J_USERNAME="neo4j"
export NEO4J_PASSWORD="password"

# Starburst
export STARBURST_HOST="<cluster>.trino.galaxy.starburst.io"
export STARBURST_USER="<user>"
export STARBURST_PASSWORD="<password-or-token>"
export STARBURST_PORT=443
```

An OKF bundle needs no credentials when it is a local directory. Serving one from S3 uses the standard
AWS chain (`AWS_REGION` plus whatever credentials the environment already provides), and the bundle
location is a single string you can pass through `DocumentStore.from_uri()` — a bare path, `file://`,
or `s3://bucket/prefix` — so one configuration value covers local-in-development and S3-in-production.

**6. If the user asks for a new backend adapter:**
- Add a custom backend by implementing `KnowledgeBase` under `ak-py/src/agentkernel/knowledgebase/`.
- Use developer skill `.agents/skills/ak-dev-new-knowledgebase-integration/SKILL.md` for contributor workflows.

---

#### MCP Server

Expose your agents as MCP (Model Context Protocol) tools so other AI systems can discover and call them.

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,mcp]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
mcp:
  enabled: true
  expose_agents: true             # Every agent becomes a tool, named by its id
  url: "http://localhost:8000/mcp"  # Public URL of the MCP endpoint (behind a proxy, the public one)
```

3. Give each exposed agent a description. It is the tool's description, which a client model
   chooses the tool by. By default it is the description the framework keeps for the agent
   (OpenAI `handoff_description`; the `description` of an ADK, Pydantic AI, MAF, Claude or
   smolagents agent); the agent's instructions are never published, and an agent with no
   description gets only a generic sentence (a warning at startup names it). Declare one for a
   CrewAI or LangGraph agent, or to replace the default, where the agent is loaded or per agent
   id in `config.yaml`:
```python
OpenAIModule([general, math]).describe(general, description="Answers general questions").describe(
    math, description="Solves math problems"
)
```
```yaml
registry:
  agents:
    math:
      description: Solves math problems
      surfaces: [rest]            # to keep an agent off MCP, list the surfaces it should be on
```
   Every agent is exposed unless its `surfaces` (`rest`, `a2a`, `mcp`, `agui`) leaves `mcp` out.
   There is no `mcp.agents` list any more: setting it stops the application at startup. The MCP
   server endpoint is automatically available.

4. Know how agent tools run: through the queue pipeline, never on the HTTP request thread. Each call
   is enqueued, the agent runner executes it, and the reply is read back from the response store.
   - Start the app with `RESTAPI.run()` (no handlers: one process on the in-memory queue) or
     `IOHandler.run(handlers=[...])`. With `expose_agents: true`, `RESTAPI.run(handlers=[...])`,
     `RESTAPI.run()` on SQS/Kafka/NATS/Pub/Sub/Service Bus, and `AWSWebsocketAPI` with no queue refuse to start.
     On AWS Lambda the request handler serves MCP through `LambdaProtocolHost` (stateless MCP; see `ak-cloud-deploy`, section G).
   - Split deployment (SQS/Kafka/NATS/Pub/Sub/Service Bus): the IO process must know the agents, since tools are
     built from the agent registry when it starts. Import the same agent modules in the IO process as in the
     agent runner, or share the registry (`registry.type: redis`, `valkey` or `dynamodb`) and start the runner
     first. Configure a shared `execution.response_store` (redis, valkey or dynamodb) in every execution mode,
     and set `mcp.stateless_http: true` when more than one IO replica serves `/mcp` to older (2025-11-25)
     clients; 2026-07-28 clients are always stateless.
   - A reply takes at least one `execution.response_store.delay` (1 s without a `response_store`
     block); failures reach the client as a fixed message, with details in the logs only.
   - Tools you add yourself to `MCP.get()` are your own code and still run in the IO process.
   - With an `identity` block (see Identity), FastMCP enforces the bearer token: a call without an
     accepted token is a 401, and the tool runs as the token's principal. Without the block the
     server stays open and every call runs anonymous. With an OpenID-family provider (`oidc`,
     `cognito`, `entra`, `firebase`) the 401 points MCP clients at RFC 9728 resource metadata the app
     serves at `<origin of mcp.url>/.well-known/oauth-protected-resource/mcp/`, naming `mcp.url` as
     the resource and the issuer as the authorization server, so set `mcp.url` to the address clients use.

---

#### A2A Server

Enable Agent-to-Agent communication via Google's A2A protocol.

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,a2a]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
a2a:
  enabled: true
  url: "http://localhost:8000/a2a"   # public base of the A2A routes; each card advertises {url}/{agent}
registry:
  agents:
    general:
      description: Answers general questions   # the card's description; A2A requires one
      version: "1.0.0"                         # quoted: YAML reads 1.0 or 2 as a number, which is refused
    math:
      surfaces: [rest]                         # keeps an agent off A2A; unset = every surface
```
   Every agent is served over A2A unless its `surfaces` leaves `a2a` out. There is no `a2a.agents`
   list any more: setting it stops the application at startup.

3. Declare each served agent's description, in `config.yaml` as above or in code with
   `Module.describe(agent, description=..., version=...)`. The card is built from the agent's
   descriptor and never carries its instructions, so an undeclared description is empty (a warning
   at startup names the agent). Each agent's card is served at `/a2a/{agent}/.well-known/agent-card.json`
   (all cards at `/a2a/catalog`). OAK serves A2A 1.0 only (`a2a-sdk` 1.2.3): callers need
   an `a2a-sdk` 1.x client, built with `ClientFactory` (it sends the required `A2A-Version: 1.0`
   header). A reply labelled by the A2UI capability arrives as a data part.

4. Know how A2A calls run: through the queue pipeline, never on the HTTP request thread. Each
   `message:send` is enqueued (the A2A `context_id` is the session), the agent runner executes it,
   and the reply is read back from the response store.
   - Start the app with `RESTAPI.run()` (no handlers: one process on the in-memory queue) or
     `IOHandler.run(handlers=[...])`. `RESTAPI.run(handlers=[...])`, `RESTAPI.run()` on
     SQS/Kafka/NATS/Pub/Sub/Service Bus, and `AWSWebsocketAPI` with no queue refuse to start with `a2a.enabled`.
     On AWS Lambda the request handler serves A2A through `LambdaProtocolHost` (see `ak-cloud-deploy`, section G).
   - Split deployment (SQS/Kafka/NATS/Pub/Sub/Service Bus): the IO process must know the agents, since cards are
     built from the agent registry when it starts. Import the same agent modules in the IO process as in the
     agent runner, or share the registry (`registry.type: redis`, `valkey` or `dynamodb`) and start the runner
     first. Configure a shared `execution.response_store` (redis, valkey or dynamodb) in every execution mode.
   - A reply takes at least one `execution.response_store.delay` (1 s without a `response_store`
     block). `message:stream` is refused: the cards declare `streaming: false`.
   - With an `identity` block (see Identity), a bearer token on the A2A routes is authenticated and
     the message runs as its principal; a refused token is a 401, no token runs anonymous.

---

#### AG-UI Server

Stream any streaming-capable agent (all built-in adapters support it) to a frontend over the
[AG-UI protocol](https://github.com/ag-ui-protocol/ag-ui):
text, tool calls, reasoning, and an optional shared JSON state, all as one typed event stream.

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,agui]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
agui:
  prefix: "/agui"
  default_agent: "general"   # also serves POST /agui; the agent must be loaded and exposed on agui
  state:
    enabled: true             # attaches get_agui_state / update_agui_state
  client_context:
    enabled: true             # attaches read-only get_forwarded_props / get_agui_context
```
   Every streaming-capable agent is reachable. To keep one off AG-UI, list the surfaces it should be
   on under `registry.agents.<id>.surfaces` (for example `[rest]`); the `agui.agents` list no longer
   exists, and setting it stops the application at startup.

3. Mount `AGUIRequestHandler`. AG-UI has no anonymous mode, because a run executes an agent on the
   caller's behalf: the handler requires an `identity` block in `config.yaml` (it refuses to build
   without one) and answers 401 to a request without an accepted bearer token (see Identity):
```yaml
identity:
  provider:
    type: static               # or oidc (Auth0, Keycloak, Okta), cognito, entra, firebase, a dotted path
    static:
      principals:
        DEMO_TOKEN:            # names a secret, resolved from the environment first; never the value
          subject: demo-user
```
```python
from agentkernel.agui import AGUIRequestHandler
from agentkernel.api import RESTAPI

import my_agents  # noqa: F401  (builds OpenAIModule([general, ...]), which registers the agents)

# Built after the agents are loaded: `default_agent` must already be registered and exposed on agui,
# or the handler refuses to construct. Leave `default_agent` out if you only use POST /agui/{agent}.
RESTAPI.run(handlers=[AGUIRequestHandler()])
```

4. Routes are served under `agui.prefix`: `GET {prefix}/agents`, `POST {prefix}/{agent_name}`, and
   `POST {prefix}` when `default_agent` is set. See `examples/api/agui` for a full demo including a
   React/Vite frontend.

5. **Optional — run the agent off the web tier.** `AGUIRequestHandler` runs the agent inside the
   SSE request, so a slow model holds a web connection and the run cannot be retried. Mount
   `AGUIPipelineRequestHandler` instead to put the run on the queue pipeline; the frontend does not
   change, because the routes and the events are identical:
```python
from agentkernel.agui import AGUIPipelineRequestHandler
from agentkernel.pipeline import IOHandler

IOHandler.run(handlers=[AGUIPipelineRequestHandler()])
```
   It needs a response store that can stream chunks — `in_memory` locally, `redis` or `valkey` on a
   broker transport — and refuses to start otherwise, naming the setting to change. On a broker it
   also needs a shared session store (`redis`, `valkey`, `dynamodb`, `cosmosdb` or `firestore`),
   since the runner reads the conversation in another process, and — when `multimodal.enabled` — a
   shared attachment store (`redis` or `dynamodb`), since the edge offloads the bytes and the runner
   resolves them:
```yaml
session:
  type: valkey                 # not in_memory: the runner is a different process
execution:
  response_store:
    type: valkey               # dynamodb cannot stream chunks
multimodal:
  enabled: true                # only if you accept attachments
  storage_type: redis          # not in_memory/session_cache: the runner must read what the edge wrote
```

---

#### Custom Hooks

Add custom pre/post processing to your agents.

**Pre-hook example (RAG injection):**

```python
from agentkernel.core import Agent, PreHook, Session
from agentkernel.core.model import AgentReply, AgentRequest, AgentRequestText


class RAGPreHook(PreHook):
    async def on_run(
        self, session: Session, agent: Agent, requests: list[AgentRequest]
    ) -> list[AgentRequest] | AgentReply:
        # Extract the user's prompt
        prompt = ""
        for req in requests:
            if isinstance(req, AgentRequestText):
                prompt = req.prompt
                break

        # Retrieve relevant context (your RAG logic here)
        context = await self._retrieve_context(prompt)

        # Modify the prompt with additional context
        if context:
            enhanced_prompt = f"Context: {context}\n\nUser question: {prompt}"
            return [AgentRequestText(prompt=enhanced_prompt)]

        return requests

    async def _retrieve_context(self, query: str) -> str:
        # Implement your retrieval logic
        return ""

    def name(self) -> str:
        return "rag_prehook"
```

**Post-hook example (disclaimer):**

```python
from agentkernel.core import Agent, PostHook, Session
from agentkernel.core.model import AgentReply, AgentRequest


class DisclaimerPostHook(PostHook):
    async def on_run(
        self, session: Session, requests: list[AgentRequest], agent: Agent, agent_reply: AgentReply
    ) -> AgentReply:
        agent_reply.response += "\n\n_Disclaimer: This is AI-generated content._"
        return agent_reply

    def name(self) -> str:
        return "disclaimer_posthook"
```

**Attach hooks to agents:**

```python
from agentkernel.openai import OpenAIModule
from agents import Agent

agent = Agent(name="general", instructions="...")
module = OpenAIModule([agent])
module.pre_hook(agent, [RAGPreHook()])
module.post_hook(agent, [DisclaimerPostHook()])
```

**Framework-native run options:** OAK hooks wrap the whole run. For the framework's own
per-run arguments and lifecycle hooks, declare them per agent with `module.run_options(agent,
**options)`, chained like `pre_hook` / `post_hook`; repeated calls merge, the later call winning per
key. Every keyword is one of the framework's native run arguments and OAK merges it into the
call with the keys it owns written last. A native hook's callbacks run inside the OAK run,
so `Session.current()` resolves in them (keep per-run state in the session's volatile cache, not on
the hook instance, which is shared by concurrent runs). This works in any execution mode, including
`rest`; the streaming hook below is the framework-agnostic path for streamed runs
(a streaming `execution.mode`) only.

```python
from agents import RunConfig, RunHooks

class ProgressHooks(RunHooks):
    async def on_tool_start(self, context, agent, tool) -> None:
        cache = Session.current().get_volatile_cache()
        cache.set("tool_calls", (cache.get("tool_calls") or 0) + 1)

module.run_options(
    agent,
    max_turns=25,                                            # the SDK default is 10
    hooks=ProgressHooks(),
    run_config=RunConfig(call_model_input_filter=trim_history),
)
```

**Options computed per run:** pass a callable before the keywords, `module.run_options(agent,
options_for, **static)`. It is called as `options_for(agent, session, requests)` on every run (sync or
async), after the pre-hooks and inside the run, so `Session.current()` and `ToolContext.get()` resolve
in it (except on Google ADK, where the tool context does not exist yet and `ToolContext.get()` raises), and its mapping is merged over
the static keywords, a factory key winning. A reserved key in the result is rejected on the run, and a
factory that raises fails that run like a framework error. One factory per agent, shared by concurrent
runs: keep per-run state in the session.

```python
def options_for(agent, session, requests):
    options = {"run_config": RunConfig(trace_metadata={"session_id": session.id})}
    if session.id.startswith("guest"):
        options["max_turns"] = 10  # over the static 25 below
    return options

module.run_options(agent, options_for, max_turns=25, hooks=ProgressHooks())
```

| Framework | `run_options` keywords go to | Turn limit | Progress hook | Reserved (raise at declaration) |
|-----------|------------------------------|------------|---------------|---------------------------------|
| OpenAI Agents SDK | `Runner.run` / `run_streamed` | `max_turns` | `hooks=RunHooks()` | `starting_agent`, `input`, `session`, `context`, `conversation_id`, `previous_response_id`, `auto_previous_response_id` |
| LangGraph | `ainvoke` / `astream_events` (`config` is deep-merged: `configurable.thread_id` stays the session id, `callbacks` lists concatenate) | `config["recursion_limit"]` | `config["callbacks"]` | `input`, `version`, `stream_mode`, `output_keys`, `print_mode`, `config.configurable.thread_id`, and any `RunnableConfig` key at the top level |
| Google ADK | the per-run `App` (`plugins`), the per-run `Runner(...)` constructor (services) and `run_async` (`run_config`; copied with `streaming_mode=SSE` on a streamed run) | `RunConfig(max_llm_calls=...)` | `plugins=[BasePlugin()]` | `agent`, `app`, `app_name`, `node`, `session_service`, `auto_create_session`, `user_id`, `session_id`, `new_message`, `state_delta`, `invocation_id`, `yield_user_message` |
| Pydantic AI | `agent.run` / `run_stream_events` (`event_stream_handler` is dropped on a streamed run, with one warning) | `UsageLimits(request_limit=...)` | `event_stream_handler` | `user_prompt`, `message_history`, `deps` |
| Microsoft Agent Framework | `agent.run` (including `stream=True`); model settings nest inside `options` | native function-invocation configuration on the client | native middleware on the agent or client | `messages`, `session`, `stream` |
| CrewAI | the per-run `Crew(...)` constructor (`verbose=False` is an overridable default; agents resolve by `role`; `max_rpm` is a forwarded rate limit; `stream` is set by the runner) | `max_iter` on the native `Agent` (needs nothing from OAK) | `step_callback` / `task_callback` | `agents`, `tasks`, `memory`, `stream` |
| smolagents | `agent.run` | `max_steps` | `step_callbacks` on the agent constructor (needs nothing from OAK) | `task`, `reset`, `additional_args`, `stream`, `return_full_result` |
| Claude Agent SDK | the run's `ClaudeAgentOptions` (any field; a name that is not a field is rejected) | `max_turns` (and `max_budget_usd`) | native `hooks` | `resume`, `session_id`, `continue_conversation`, `fork_session`, `resume_session_at`, `resume_drops_turn`, `session_store`, `session_store_flush`, `enable_file_checkpointing`, `include_partial_messages`, and the `ak` entry of `mcp_servers` |

Worked demos: `examples/cli/<framework>-run-options` for each of the eight frameworks, and
`examples/cli/openai-dynamic-run-options` for options computed per run.

**Streaming event hook (optional):** override `on_stream_event` on a `PostHook` to inspect or modify every event a streamed run produces while `execution.mode` streams (`rest_streaming` for SSE, `websocket_streaming` for WebSocket chunks). Unlike `on_run` it sees the whole stream — message and reasoning text, tool call names, arguments and results, and the boundaries that pair them. Return the event to pass it on, a modified event of the same `type` to rewrite it, `None` to drop it, or a list to emit several events in its place (a list is emitted as-is and ends the chain for that event, so `return event` and `return [event]` differ). Raise `StreamHalt` to end the run: OAK closes any open boundary, emits one error chunk, and does not store the session. Only called when streaming; regular `on_run()` still handles the non-streaming path.

```python
class RedactingPostHook(DisclaimerPostHook):
    async def on_stream_event(self, session, requests, agent, event):
        if event.type == "tool_call_result":
            return event.model_copy(update={"content": event.content.replace("SECRET", "***")})
        return event
```

To rewrite text that spans fragments, hold each `text_delta` by returning `None` while accumulating it in `session.get_volatile_cache()`, then return `[TextDelta(...), event]` at `message_end`. Accumulate in the volatile cache, never on `self` — one hook instance serves every concurrent request.

**Realtime calls (optional):** with `execution.mode: realtime` the same hooks run on the call, registered with `module.pre_hook` / `module.post_hook` as usual. Typed text goes through `PreHook.on_run`. Each caller audio chunk (base64 PCM16 at 24 kHz) goes through the optional `PreHook.on_stream_input(self, session, agent, request)`: return the chunk or a changed one to pass it on, `None` to drop it, or a list to emit several (an `AgentRequestText` in the list is handled as typed text). Model output goes through `PostHook.on_stream_event`, and a `message_end` arrives before each turn's final `done`, which is where a hook that held pieces releases them. `StreamHalt` (or any other exception) in a post-hook ends the call. Keep per-call state in `session.get_volatile_cache()`; it is cleared when the call closes, not per turn (reset your own keys at `message_end` for per-turn state). What a hook keeps in the non-volatile cache is stored with the session after each finished turn and when the call ends normally (best effort: a failed write is logged and does not reach the caller, and a turn still being written when the process dies is lost), and with `trace.enabled` a call is traced as one span tagged with the session id. Limits to state to the user: a rewritten `text_delta` changes the caption, not the spoken audio; the built-in input guardrail checks typed text only, and the output guardrail runs on no streamed reply; a slow hook delays the audio behind it. Not a place to ship speech-to-text or text-to-speech: those are the user's own hook code.

**Per-run framework context (optional):** hooks are the supported surface for the reserved
`framework_context` session key — a framework-agnostic, picklable context/state dict that the runner
injects into the native framework call (`context=`, `deps=`, session state, ...) and writes back after a
successful run. It is never auto-created; seed it explicitly from a pre-hook, and read it back from a
post-hook once the run has written its results:

```python
class SeedCart(PreHook):
    async def on_run(self, session, agent, requests):
        if session.get_framework_context() is None:
            session.set_framework_context({"cart": []})
        return requests

    def name(self):
        return "SeedCart"


class AppendCart(PostHook):
    async def on_run(self, session, requests, agent, agent_reply):
        cart = (session.get_framework_context() or {}).get("cart", [])
        agent_reply.response += f"\n\nCurrent cart: {', '.join(cart) or '(empty)'}"
        return agent_reply

    def name(self):
        return "AppendCart"
```

Use `session.get_framework_context()` / `set_framework_context(dict)` / `clear_framework_context()` —
these accessors are for hooks only. Tools must use their framework's native handle instead
(`RunContextWrapper.context` on OpenAI, `RunContext.deps` on Pydantic AI, `ctx.session.state["ak_context"]` on MAF, `tool_context.state` on ADK,
...) since a tool writing through `ToolContext.get().session` writes to a different object than the one
the run is carrying. Round-trip fidelity is framework-dependent (full for OpenAI/Pydantic AI/MAF, partial for
ADK/smolagents/LangGraph, supported for Claude-bound Python tools through `ToolContext.get().framework_context`, and unsupported for CrewAI) — see the framework's page under `docs/docs/frameworks/`
for specifics.

**Accessing the framework-native session (optional):** unlike `framework_context` above (an app-defined
dict you seed yourself), `session.get_framework_session()` reaches the framework adapter's **own** session
object directly — the same live object each runner stores under its runner-name key (e.g. `"openai"`),
without you needing to name that key. It only works from inside a hook or a tool (an agent must currently
be running — it raises `RuntimeError` otherwise), and mutating the returned object through its own methods
is visible immediately, no `session.set(...)` needed:

```python
class HistoryTrimHook(PostHook):
    async def on_run(self, session, requests, agent, agent_reply):
        openai_session = session.get_framework_session()
        if openai_session is not None:
            items = await openai_session.get_items()
            if len(items) > 20:
                await openai_session.clear_session()
                await openai_session.add_items(items[-20:])  # keep only the most recent 20
        return agent_reply

    def name(self):
        return "HistoryTrimHook"
```

See `examples/cli/session-context/hooks.py` (`HistoryTrimHook`) for a complete example that caps the
OpenAI Agents SDK's raw conversation history after every turn.

---

#### Multimodal Support

Enable image and file processing in your agents.

**Ask:** Which storage backend — in-memory (default, dev), Redis (production), or DynamoDB (serverless/AWS)?

**Basic setup (in-memory storage, good for development):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,multimodal]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
multimodal:
  enabled: true
  max_attachments: 20
  description_model: "gpt-6-luna"      # Model for generating brief descriptions
  analysis_model: "gpt-6-luna"         # Model for detailed analysis via tool
```

3. No further code changes needed. When enabled:
   - A system tool (`analyze_attachments`) is automatically attached to all agents
   - Image/file attachments in requests are processed, described by a vision LLM, and stored in a separate in-memory attachment store (outside the conversation history/session state, non-persistent, in-process)
   - Binary data is kept out of conversation history to prevent memory bloat
   - Agents see attachment IDs and descriptions in their context
   - Agents can call `analyze_attachments(attachment_ids, prompt)` for detailed analysis

**For Redis storage (production, persistent, distributed):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,redis,multimodal]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
multimodal:
  enabled: true
  storage_type: redis
  max_attachments: 20
  description_model: "gpt-6-luna"
  analysis_model: "gpt-6-luna"
  redis:
    url: "redis://localhost:6379"
    prefix: "ak:attachments:"
    ttl: 604800                         # Attachment TTL in seconds (7 days)
```

**For DynamoDB storage (serverless/AWS):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,aws,multimodal]>=0.10.2",
]
```

2. Update `config.yaml`:
```yaml
multimodal:
  enabled: true
  storage_type: dynamodb
  max_attachments: 20
  description_model: "gpt-6-luna"
  analysis_model: "gpt-6-luna"
  dynamodb:
    table_name: "ak-attachments"
    ttl: 604800
```

3. Create a DynamoDB table with partition key `session_id` (String) and sort key `attachment_id` (String). Enable TTL on `expiry_time` attribute.

**Storage type comparison:**

| Type | Persistence | Multi-process | Setup | Best for |
|------|-------------|---------------|-------|----------|
| `in_memory` | Lost on restart | Single process | None | Dev/testing |
| `redis` | Persistent | Distributed | Redis server | Production |
| `dynamodb` | Persistent | Distributed | AWS table | Serverless/Lambda |

**How it works:**
- When a user sends an image or file, a vision LLM generates a brief one-sentence description
- The binary data is saved to the configured storage backend (not in conversation history)
- The agent receives the text prompt enriched with attachment IDs and descriptions
- When the agent needs to inspect an attachment in detail, it calls the `analyze_attachments` tool
- The tool retrieves the binary from storage, sends it to the analysis LLM, and returns clean text

**Send multimodal requests via API:**

```bash
# Base64 image
curl -X POST http://localhost:8000/run \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "What is in this image?",
    "session_id": "test-1",
    "agent": "general",
    "image": "<base64-data>",
    "image_name": "photo.jpg"
  }'

# File upload (multipart)
curl -X POST http://localhost:8000/run \
  -F "prompt=Summarize this document" \
  -F "session_id=test-1" \
  -F "agent=general" \
  -F "file=@document.pdf"
```

**Environment variables (all storage types):**

```bash
# Required: LLM API key for vision models
export OPENAI_API_KEY="sk-..."

# For Redis storage
export AK_MULTIMODAL__STORAGE_TYPE=redis
export AK_MULTIMODAL__REDIS__URL="redis://localhost:6379"

# For DynamoDB storage
export AK_MULTIMODAL__STORAGE_TYPE=dynamodb
export AK_MULTIMODAL__DYNAMODB__TABLE_NAME="ak-attachments"
```

---

#### Conversation Thread Support

Enable persistent, named conversation threads keyed by `session_id`.

**Ask:** Which thread store backend — in-memory (default, dev), Redis, Valkey, DynamoDB (AWS), Firestore (GCP), or Cosmos DB (Azure)?

**Basic setup (in-memory store, good for development):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api]>=0.10.2",
]
```

2. Mount the thread handler in the app; this is what enables the feature (it serves the standard chat
   routes with thread recording, plus the thread read routes):
```python
from agentkernel.api import RESTAPI
from agentkernel.thread import AgentThreadRequestHandler

RESTAPI.run(handlers=[AgentThreadRequestHandler()])
```

3. Update `config.yaml` (selects the store backend; constructing the handler without this block fails
   fast at startup):
```yaml
thread:
  type: in_memory  # other supported backends: redis | valkey | dynamodb | firestore | cosmosdb
```

4. When enabled:
   - The thread handler requires an `identity` block (see Identity) and a credential on every request
     (`Authorization: Bearer <credential>`): a thread belongs to the authenticated principal, an
     anonymous request is a 401, and a `user_id` in the body is a 400 (the caller comes from the credential)
   - A thread is auto-created on a session's first request
   - `GET /api/v1/threads` and `GET /api/v1/threads/{session_id}` are served by the same handler for reading thread history, scoped to the caller: the listing is the caller's own threads (no `user_id` query parameter) and another principal's thread is refused
   - Threads are auto-named by an LLM call deriving a concise title from the first prompt (falls back to a truncated prompt prefix without `litellm`/an API key)
   - Sending `thread_name` on any chat request sets/renames the thread and locks it against automatic naming
   - Structured messages carry a sibling `media_type` next to `content`; with Human in the Loop, a pause (`assistant`, `content.interruptions`) and its decision (`user`, `content.resume.decisions`) are recorded as `application/json` messages

**For LLM-based thread naming**, add the `thread` extra:
```toml
dependencies = [
    "agentkernel[openai,api,thread]>=0.10.2",
]
```
```yaml
thread:
  type: in_memory
  naming:
    model: "gpt-6-luna"    # LiteLLM model used to name threads
    max_length: 80
```

**For Redis storage (production, persistent, distributed):**

```toml
dependencies = [
    "agentkernel[openai,api,redis,thread]>=0.10.2",
]
```
```yaml
thread:
  type: redis
  redis:
    url: "redis://localhost:6379"
    prefix: "ak:thread:"
    ttl: 2592000            # Thread TTL in seconds (30 days, 0 disables)
```

**For Valkey storage (production, persistent, distributed, Redis-protocol compatible):**

```toml
dependencies = [
    "agentkernel[openai,api,valkey,thread]>=0.10.2",
]
```
```yaml
thread:
  type: valkey
  valkey:
    url: "valkey://localhost:6379"
    prefix: "ak:thread:"
    ttl: 2592000            # Thread TTL in seconds (30 days, 0 disables)
```

**For DynamoDB storage (serverless/AWS):**

```toml
dependencies = [
    "agentkernel[openai,api,aws,thread]>=0.10.2",
]
```
```yaml
thread:
  type: dynamodb
  dynamodb:
    table_name: "ak-agent-threads"   # partition key session_id (S), sort key sk (S)
    ttl: 0
```

**For Firestore storage (serverless/GCP):**

```yaml
thread:
  type: firestore
  firestore:
    collection_name: "ak-agent-threads"
    ttl: 0
```

**For Cosmos DB storage (Azure, Table API):**

```yaml
thread:
  type: cosmosdb
  cosmosdb:
    connection_string: "${AZURE_COSMOS_CONNECTION_STRING}"
    table_name: "akagentthreads"
```

**Who owns a thread:** the `identity` block in `config.yaml` (see Identity). The static provider
below maps two credentials to two users; the keys name secrets resolved from the environment
(`ALICE_TOKEN=... BOB_TOKEN=... python app.py`), so no credential value lives in the file:

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN:
          subject: alice
        BOB_TOKEN:
          subject: bob
```

```python
from agentkernel.api import RESTAPI
from agentkernel.thread import AgentThreadRequestHandler

RESTAPI.run(handlers=[AgentThreadRequestHandler()])
```

Thread listings are scoped to the authenticated principal, reading another user's thread is refused,
and a request without a credential is a 401. The handler refuses to build without the block.

**Attachments in thread mode:** require `multimodal.enabled: true` with a shared attachment store —
`in_memory`, `redis`, or `dynamodb` (`session_cache` is rejected).

**Send a chat request with a thread:**

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "What is the capital of France?", "session_id": "ses-1", "thread_name": "Capitals quiz"}'
```

See `examples/api/thread-openai` and `examples/api/multimodal/thread-openai`.

---

#### Scheduled Tasks

**What it does:** Lets a chat request run later, once or repeatedly. A request carrying a `schedule`
block is not executed — it is registered as a scheduled task and acknowledged with **HTTP 202**. When
an occurrence is due, the provider delivers the stored prompt into the input queue as a plain chat
request and the normal execution path runs it. The block also injects five agent tools
(`create_schedule`, `list_schedules`, `get_schedule`, `update_schedule`, `delete_schedule`) so the
agent can defer work itself. The management routes are **not** mounted from config — the application
mounts `ScheduleRESTRequestHandler` when it wants them, exactly as it mounts the Slack and thread
handlers.

**Ask:** Which provider — `local` (in-process thread, development) or `eventbridge` (AWS EventBridge
Scheduler, production)? And which task store — in-memory (default, dev), Redis, Valkey, or DynamoDB
(AWS)?

**Important:** occurrences are delivered *into the input queue*, so scheduling requires the queue
execution pipeline. Locally the `in_memory` transport satisfies this inside one process; on AWS it
means deploying in queue mode.

**Basic setup (local provider, in-memory store — development):**

1. Update `pyproject.toml`:
```toml
dependencies = [
    "agentkernel[openai,api,cron]>=0.10.2",
]
```
The `cron` extra brings `croniter`, needed for cron parsing.

2. Update `config.yaml`. The presence of the `schedule` block is what enables deferring and the agent
   tools; the management routes are mounted by the app in step 3:
```yaml
schedule:
  provider:
    type: local          # other supported providers: eventbridge
  store:
    type: in_memory      # other supported backends: redis | valkey | dynamodb
  # agents: [assistant]  # restrict the schedule tools to named agents; omitted = all agents

execution:
  mode: rest
  queues:
    type: in_memory      # required: the provider fires occurrences into the input queue
```

3. Mount the management routes in `app.py`. Nothing is mounted from config, so an app that skips this
   step still defers requests and still gets the agent tools — it just serves no `/api/v1/schedules`
   routes:
```python
from agentkernel.pipeline import IOHandler
from agentkernel.schedule import ScheduleRESTRequestHandler

if __name__ == "__main__":
    # config.yaml selects the in_memory queue transport, so this boots the whole single-process
    # pipeline. The passed handlers are mounted alongside the pipeline's own chat route.
    IOHandler.run(handlers=[ScheduleRESTRequestHandler()])
```

4. When enabled:
   - A JSON chat request may carry a `schedule` block: exactly one of `at` (ISO-8601 local wall-clock
     timestamp, must be in the future) or `cron` (standard 5-field expression), plus `timezone`
     (IANA, default `UTC`) and `session_mode` (`reuse` the originating session, or `new` for a fresh
     session per occurrence)
   - A request that schedules must carry a credential (`Authorization: Bearer <credential>`, see
     Identity): the task is stored under the authenticated principal, later reads and changes are
     checked against it, and an anonymous scheduling request is a 403 (`scheduling requires an
     authenticated principal`)
   - `GET /api/v1/schedules` (cursor-paginated) and `GET`/`PUT`/`DELETE /api/v1/schedules/{task_id}`
     are mounted for listing, reading, amending and cancelling; they require the `identity` block,
     answer 401 to an anonymous caller and serve the caller's own tasks (no `user_id` query
     parameter). There is deliberately no `POST`: creation is the chat block or the agent tool
   - `PUT` is full-replacement: send every value, including the ones that are not changing. `status`
     covers the `active`/`paused` switch; a cancelled task keeps its record as the audit trail
   - The five schedule tools and their guidance are injected into every agent's system prompt; each
     acts as the invoking user, so an agent can never reach another user's schedules
   - A scheduled request creates no conversation thread; the occurrences that later fire do
   - Multipart chat routes cannot carry a `schedule` block — use the JSON route

**Send a chat request with a schedule:**

```bash
# One-time
curl -i -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Send me the daily summary", "session_id": "ses-1",
       "schedule": {"at": "2030-01-31T09:00:00", "timezone": "Asia/Colombo"}}'

# HTTP/1.1 202 Accepted
# {"result":"{\"status\": \"SCHEDULED\", \"scheduled_task_id\": \"74ca19a5-...\", \"session_id\": \"ses-1\"}","session_id":"ses-1"}

# Recurring, each occurrence in a fresh session
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Send the weekly report", "session_id": "ses-2",
       "schedule": {"cron": "0 9 * * 1", "timezone": "Asia/Colombo", "session_mode": "new"}}'

# Manage (the caller's own tasks)
curl -H "Authorization: Bearer $ALICE_TOKEN" "http://localhost:8000/api/v1/schedules"
curl -H "Authorization: Bearer $ALICE_TOKEN" -X DELETE http://localhost:8000/api/v1/schedules/{task_id}
```

**For production on AWS (EventBridge Scheduler + DynamoDB):**

```toml
dependencies = [
    "agentkernel[openai,api,aws,cron]>=0.10.2",
]
```
```yaml
schedule:
  provider:
    type: eventbridge
  store:
    type: dynamodb
    dynamodb:
      table_name: "ak-agent-schedules"   # partition key task_id (S), no sort key
      ttl: 0                             # 0 disables expiry (the default)
```

`group_name`, `role_arn` and `queue_arn` under `schedule.provider.eventbridge` are supplied by the
Terraform modules as `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__*` environment variables — do not hardcode
them. See the `ak-cloud-deploy` skill.

**For Redis or Valkey task storage:**

```toml
dependencies = [
    "agentkernel[openai,api,redis,cron]>=0.10.2",   # or valkey
]
```
```yaml
schedule:
  store:
    type: redis           # or valkey, with a `valkey:` block
    redis:
      url: "redis://localhost:6379"
      prefix: "ak:schedule:"
      ttl: 0              # unlike threads this defaults to 0 — an expired task would stop firing silently
```

**Topology rules (validated at startup, not at first use):**

| Combination | Rejected because |
|---|---|
| `local` provider + a broker transport (`sqs`/`kafka`/`nats`/`pubsub`) | The in-process timers are unreachable from the process serving the management routes — a cancellation would report success while the timer kept firing |
| `local` provider + a shared store | Same split: the timers and the records must live together |
| `in_memory` store + a broker transport | The records would be split across the runner and IO-handler processes |
| `eventbridge` provider + a non-`sqs` transport | Delivery is baked into the schedule registration as an SQS target |

**Who owns a task:** the `identity` block in `config.yaml` (see Identity); the management routes
are mounted by the application and carry the identity dependency like every other route:

```yaml
identity:
  provider:
    type: static               # or oidc (Auth0, Keycloak, Okta), cognito, entra, firebase, a dotted path
    static:
      principals:
        ALICE_TOKEN:           # names a secret resolved from the environment; never the value
          subject: alice
```

```python
from agentkernel.pipeline import IOHandler
from agentkernel.schedule import ScheduleRESTRequestHandler

if __name__ == "__main__":
    IOHandler.run(handlers=[ScheduleRESTRequestHandler()])
```

Listings are scoped to the authenticated principal, reading or changing another user's task is
refused (403), an anonymous caller is a 401, and the handler refuses to build without the block.

**When an occurrence is skipped:** each occurrence is checked before it runs. If the task's agent
is gone from the process that runs it, or no longer served on the surface the task was created
by, the occurrence is not run. It is still counted, a one-time task is completed by it, and the
task's `last_error` says why (`Agent 'reports' not found`) until the next occurrence that runs.
Read it back with `GET /api/v1/schedules/{task_id}`.

See `examples/api/schedule-openai`.

---

#### Cost Management

**What it does:** Sends every model call through an LLM gateway as the user who asked for it. OAK creates
each user's key at the gateway (on their first call or first budget change), keeps it encrypted, and sends
it on their calls; nobody else ever holds it. The gateway enforces each user's budget, and a call over it
reaches the caller with the gateway's own status and message. A `cost` block enables it; without one
nothing changes.

**Ask:** Which gateway — LiteLLM Proxy (`litellm`) or Agentgateway (`agentgateway`)? Which framework is the
agent built on (it picks the binding)? Who may change budgets? Where are keys kept — in memory (one process,
development) or Redis, Valkey or DynamoDB (shared, needs an encryption key)?

1. Update `pyproject.toml`: add the `cost` extra, e.g. `"agentkernel[openai,api,cost]"`.

2. Add to `config.yaml`:
```yaml
cost:
  gateway:
    type: litellm                 # or agentgateway (then also admin_url: http://agentgateway:15000)
    base_url: http://localhost:4000
    # LiteLLM's master key is read from the secret LLM_GATEWAY_ADMIN_KEY (cost.gateway.admin_key_key)
  budget:
    default:                      # every new user's budget
      max_budget: 1
      duration: 30d               # LiteLLM: 30d, 1mo; Agentgateway: 720h, 30d
    authorizer: budget_rules.OpsCanSetBudgets   # without one, every budget change is refused
  key_store:
    type: in_memory               # redis | valkey | dynamodb need encryption_key: <secret name>
identity:                         # the routes need an identity block; every user is charged as issuer|subject
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN: {subject: alice, groups: [ops]}
```

3. Build the agent's model with the binding for its framework (each call then uses the run's user):

| Framework | Binding |
|---|---|
| OpenAI Agents SDK | `from agentkernel.openai import GatewayLitellmModel` → `Agent(model=GatewayLitellmModel("gpt-4o-mini"))` |
| Google ADK | `from agentkernel.adk import GatewayLiteLLMClient` → `LiteLlm(model="gpt-4o-mini", llm_client=GatewayLiteLLMClient())` |
| Microsoft Agent Framework | `from agentkernel.maf import GatewayChatClient` → `Agent(GatewayChatClient("gpt-4o-mini"), ...)` |
| smolagents | `from agentkernel.smolagents import GatewayLiteLLMModel` → `GatewayLiteLLMModel(model_id="gpt-4o-mini")` |
| CrewAI | `from agentkernel.crewai import GatewayCrewLLM` → `CrewAgent(llm=GatewayCrewLLM(model="gpt-4o-mini"), ...)` |
| LangGraph | `from agentkernel.langgraph import GatewayChatLiteLLM` → `GatewayChatLiteLLM(model="gpt-4o-mini")` |
| Your own code | `from agentkernel.cost import GatewayLiteLLM` → `GatewayLiteLLM().completion(model, messages)` |

4. Write the budget rule (`budget_rules.py`):
```python
from agentkernel.core.model import Principal
from agentkernel.cost import BudgetChange, BudgetChangeAuthorizer
from agentkernel.identity import Decision


class OpsCanSetBudgets(BudgetChangeAuthorizer):
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        if "ops" not in principal.groups:
            return Decision(allowed=False, reason="Only the ops group may change budgets")
        return Decision(allowed=True)
```

5. Mount the routes (nothing mounts them from config):
```python
from agentkernel.api import RESTAPI, AgentRESTRequestHandler
from agentkernel.cost import CostRESTRequestHandler

RESTAPI.run(handlers=[AgentRESTRequestHandler(), CostRESTRequestHandler()])
```

```bash
# Change bob's budget (through the rule); creates his key if he has none
curl -X PUT localhost:8000/api/v1/cost/budgets -H "Authorization: Bearer $ALICE_TOKEN" \
  -H "Content-Type: application/json" -d '{"user_id": "static|bob", "max_budget": 5, "duration": "30d"}'
# The caller's own usage (this month by default; session_id, request_id, start, end, limit, cursor)
curl localhost:8000/api/v1/cost/usage -H "Authorization: Bearer $BOB_TOKEN"
```

**Gotchas:**
- Only calls through `GatewayLiteLLM` or a binding are metered and budgeted. A model built without the
  binding, or a direct `litellm`, `openai` or provider-SDK call, goes around the gateway: no user key, no budget.
- Do not pass `client`, `fallbacks` or `model_list` to a gateway call: each is refused with `ValueError`,
  since it would send the call around the gateway. A caller's `Authorization` header is dropped.
- CrewAI structured output (`output_pydantic`, `output_json`) is refused with cost on: CrewAI sends it
  around the gateway. Pydantic AI and the Claude Agent SDK have no binding.
- A call outside any run, with no explicit `user_id`, is not sent (`GatewayAttributionError`).
- LiteLLM refuses a user over budget with 422, Agentgateway with 429. Agentgateway only counts priced
  models toward a USD budget, and its admin port takes no credential: keep it private.

See the docs page "Cost Management", `examples/api/cost-litellm` and `examples/api/cost-agentgateway`.

---

#### Human in the Loop

**What it does:** Lets a run stop mid-way to ask a person something — approve this gated tool, answer
this question — and resume from their decision minutes or hours later, possibly on another replica.
There is **no `enabled` flag and no config block**: a pause happens when the framework decides one is
needed, so it is declared where the framework declares it. OAK answers **HTTP 202** with
`status: "PAUSED"` and the pending interruptions; the next request carries a `resume` block instead
of a prompt.

**Ask:** Which framework is the agent on? Six can pause — OpenAI Agents SDK, LangGraph, Pydantic AI,
Google ADK, Microsoft Agent Framework and Claude Agent SDK. Claude pauses a single tool call with
`ClaudeToolBuilder.bind(..., needs_approval=True)`; concurrent tool calls cannot be deferred by the native SDK, and the
bound tool handler refuses execution without a matching approval. CrewAI and smolagents report `supports_pause = False`
rather than pretending.

**Important:** the pause is written into the **session**, so a durable one needs a shared session
backend. With `session.type: in_memory` the record lives in one process and the replica receiving the
decision has never heard of the pause — OAK logs a warning the first time that happens.

**Declaring it, per framework:**

```python
# OpenAI Agents SDK — a gated tool
@function_tool(needs_approval=True)
def issue_refund(order_id: str) -> str: ...

# LangGraph — an interrupt returns whatever the resume supplies
def ask(state):
    choice = interrupt({"question": "Which method?", "options": ["Card", "Credit"]})

# Pydantic AI — needs DeferredToolRequests among its output types, or neither axis can pause
agent = Agent(model="openai:gpt-6-luna", output_type=[str, DeferredToolRequests])

@agent.tool(name="ask_size")
def ask_size(ctx: RunContext, q: str) -> str:
    raise CallDeferred            # a value; `requires_approval=True` asks for a verdict instead

# Google ADK — a result, or a verdict
LongRunningFunctionTool(func=ask_address)
FunctionTool(func=issue_refund, require_confirmation=True)

# Microsoft Agent Framework — a verdict only (no payload, no prompt beside it; answer every approval together)
@tool(approval_mode="always_require")
def issue_refund(order_id: str) -> str: ...
# or: MAFToolBuilder.bind([issue_refund], approval_mode="always_require")
```

**Answering it:**

```bash
# The pause: HTTP 202
# {"status": "PAUSED", "run_id": "9f2c...", "agent": "support",
#  "interruptions": [{"id": "call_abc123", "kind": "tool_call", "tool_name": "issue_refund"}]}

curl -X POST http://localhost:8000/api/v1/chat -H "Content-Type: application/json" -d '{
  "agent": "support", "session_id": "user-123",
  "resume": {"decisions": [{"id": "call_abc123", "status": "approved"}]}
}'
```

**If the agent is behind a Slack or Telegram integration, the pause is answered by pressing a
button** — no extra code and no config: a press becomes the same decision the `curl` above sends.
Slack's Deny opens a short form for the reason. Say two things when you set that up: Slack needs
**Interactivity & Shortcuts** turned on with the same Request URL as its event subscription, or the
buttons do nothing; and anyone who can see the message can press, since OAK ships no
approver policy (the presser is the run's principal, `session.get_principal()`, for a `PreHook` to check).
Every other platform gets the pause as readable text.

A decision takes `status` (`approved` | `denied` | `cancelled` — "nobody decided", which never reaches
the model as a refusal), an optional `message` for the human's own words, and an optional `payload`
for a structured answer. `run_id` is optional: the run resolves from the interruption ids.

**What each framework can carry back differs, and OAK refuses rather than silently dropping.**
OpenAI takes no `payload` at all (an approval is a boolean); Pydantic AI takes one only as a JSON
object on an approval, since it becomes the call's `override_args`; ADK refuses one on a confirmation
and cannot tell `cancelled` from `denied` there. Point the user at the
[Human in the Loop](https://kernel.yaala.ai/docs/advanced/human-in-the-loop) page for the full table
before they design the question.

With conversation threads enabled, the pause and the decision are recorded as thread messages (`media_type` `application/json`), so reopening a thread shows what was asked and decided.

#### Sandbox

**What it does:** Lets agents execute code and shell commands in an isolated, permission-bounded
environment. When enabled, agents automatically gain sandbox tools (`run_code`, `run_command`,
`write_sandbox_file`, `read_sandbox_file`, `check_sandbox_task`, `list_sandbox_sessions`,
`new_sandbox_session`, `destroy_sandbox_session`, plus `install_packages` when a profile's policy
permits package installs) and the usage guidance is injected into their system prompt — the
agent's own instructions need not mention the sandbox.

**Ask:** Which provider — `local_subprocess` (no isolation; dev/test only), `docker`
(container isolation; needs the `sandbox-docker` extra and a Docker daemon), or another
shipped provider (`kubernetes` pods, `e2b` micro-VMs, `daytona` cloud containers, `ec2_ssm`
attach-only, `boxd` micro-VMs; see the [Sandbox guide](https://kernel.yaala.ai/docs/advanced/sandbox))? Should
it apply to all agents or only some (the `agents` list)? For executions longer than the
process can wait, the `queue` broker flavor runs them on a separate worker
(`sandbox.broker.flavor: queue`; same guide).

**1. Install the extra (docker only):**

```bash
uv add "agentkernel[sandbox-docker]"
```

**2. Add a `sandbox` block to `config.yaml`.**

Minimal (single-backend sugar synthesizes a `default` profile):

```yaml
sandbox:
  enabled: true
  type: local_subprocess       # or: docker
  local_subprocess: {}         # or a docker: { image: python:3.12-slim } block
  broker:
    flavor: thread             # thread (CLI/REST default) | embedded
```

With explicit profiles, policy, and scoping:

```yaml
sandbox:
  enabled: true
  agents: [coder]              # optional: only these agents get the sandbox (omit = all)
  default_profile: workspace
  tool_output_max_chars: 8000
  profiles:
    workspace:
      type: docker
      scope: per_session       # per_call | per_session | per_runtime
      environment: managed     # managed (default) | attached (connect to an existing environment; needs attach_to)
      idle_timeout: 1800
      policy:
        network_egress: deny   # allow | deny | allowlist
        cpu: 1.0
        memory_mb: 512
        timeout: 30.0
        strict: true           # fail closed when the provider can't enforce a dimension
        languages: [python]    # optional: run_code allowlist (omit = provider-declared; [] = no run_code)
        package_install:       # optional: permits install_packages (omit = installs denied)
          ecosystems: [python]
          timeout: 300         # an install's own wall clock; omit = policy.timeout
      docker:
        image: python:3.12-slim
        # package_installers: {python: [pip, install]}   # default; declaring it replaces the map
        # language_runtimes: {python: [python, -c]}      # default; add e.g. node: [node, -e] if the image has it
  broker:
    flavor: thread
```

Package installs are off unless a profile declares `package_install`, and are rejected on an
`environment: attached` or `scope: per_call` profile. `network_egress: deny` blocks all egress, so installs in this
example only work from packages or an offline repository baked into the image (set the matching
offline `package_installers` prefix); use `network_egress: allow` to install from the public registry.

**3. No agent code changes needed** — the tools and prompt guidance attach automatically. Keep
the agent's instructions about *what* to do; the sandbox usage is injected.

:::caution
`local_subprocess` runs code directly on the host with **no isolation** — dev/test only. Use
`docker` (or another isolating provider) in production.
:::

For per-user identity (running sandboxed code under the invoking user's identity), set a profile's
`identity.mode: user`: the default resolver reads the principal the identity provider established
for the run (see Identity; a profile left on `agent` mode keeps running as the agent), and `principal_resolver` (a dotted path) replaces it when the sandbox
identity must be derived differently. A run for a messaging or realtime sender (a `messaging:` or
`realtime:` principal, whose subject is a platform id) resolves to agent mode like an anonymous run,
so a `user`-mode profile refuses it; see the
[Sandbox guide](https://kernel.yaala.ai/docs/advanced/sandbox), `examples/sandbox/identity-provider`
(user mode with the default resolver, configuration alone) and `examples/sandbox/identity` (a custom
resolver).

---

#### Identity

**What it does:** one identity provider per deployment, named by the `identity` block in `config.yaml`,
turns a caller's credential into a `Principal` (`subject`, `kind`, `provider`, `namespace`, `groups`,
`roles`, `claims`) that every surface carries into the run. No validator code: a bearer token on REST,
AG-UI, MCP and A2A, `?token=` on a WebSocket handshake and `--token` (or `AK_CLI_TOKEN`) on the CLI
all go through the same provider. Without the block every request runs as the anonymous principal
and an `Authorization` header is ignored; with it, a request without a credential is anonymous and a
present credential must validate (401 otherwise, with the provider's reason in the logs only).
Threads, scheduled tasks and AG-UI refuse anonymous callers; chat routes allow them.

**Ask:** Which provider? `static` (demo and service credentials named as secret keys), `oidc` (any
OpenID Connect issuer: Auth0, Keycloak, Okta), `cognito`, `entra`, `firebase`, or a dotted path to
your own `IdentityProvider` subclass.

**1. Install the extra (JWT providers only; `static` needs nothing):**

```bash
uv add "agentkernel[auth]"
```

**2. Add an `identity` block to `config.yaml`:**

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN:               # names a secret: the environment first, then the secret provider
          subject: alice
          groups: [ops]            # optional facts: kind (user | agent | service), groups, roles, claims
        SERVICE_KEY:
          subject: reporting-job
          kind: service
```

The credential values never go in the file: start the app with `ALICE_TOKEN=... SERVICE_KEY=...` (or
put them in the configured secret provider); a key that resolves to nothing, or an empty
`principals` map, is an `AKConfigError` at startup.

Auth0 is an `oidc` block (so are Keycloak and Okta, with their own issuer, audience and groups claim):

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<tenant>.<region>.auth0.com/   # or the custom domain; trailing slash as Auth0 issues it
    audience: <the API identifier of your Auth0 API>
    claims:
      groups: https://<your namespace>/roles       # the namespaced claim an Auth0 Action sets; omit if none
```

The `oidc` provider discovers the JWK set from the issuer (`jwks_uri` overrides it), accepts `RS256`
and `ES256` by default (an empty list, `none`, an unknown name or a symmetric algorithm fails at
startup), tolerates `leeway` seconds of clock skew
and reads the subject and groups from `claims.subject` / `claims.groups` (a claim name, or dotted
segments such as `realm_access.roles`). The cloud providers derive the issuer themselves:

```yaml
identity:
  provider:
    type: cognito                  # cognito: {region, user_pool_id, token_use: access | id}
    cognito:
      region: eu-west-1
      user_pool_id: eu-west-1_abc123
    # entra: {tenant_id}           # type: entra
    # firebase: {project_id}       # type: firebase
```

Entra accepts v2.0 tokens only: set `requestedAccessTokenVersion: 2` on the app registration
(Terraform `azuread_application`: `api { requested_access_token_version = 2 }`), or its access tokens
carry the v1 issuer `https://sts.windows.net/<tid>/` and are refused.

An optional `role_mapper` derives `Principal.roles` (`type: mapping` with `mapping: {ops: [admin]}`
and/or `pass_through: <claim path>`; or a dotted path to a `RoleMapper`, whose own settings arrive in
`config.model_extra`). `mapping` looks up only the principal's groups by default; list the claim paths
whose values it should also look up in `claims: [...]` (e.g. `claims: [permissions]` for Auth0 RBAC).
Map only claims the issuer controls: a user sets many of their own (a display name, a username, an
email), and matching those would let one of them grant a role. A grant of the `authorization` block
names a role as `role:<name>` (see "Granting access" below); a hook or a tool can read them too.

```yaml
identity:
  # provider: the Auth0 oidc block above
  role_mapper:
    type: mapping
    mapping:
      ops: [admin]                 # a group
      "read:reports": [reader]     # a value of the listed claim
    claims: [permissions]
```

**3. Read the principal where it matters:**

```python
from agentkernel.core import Agent, PreHook, Session, ToolContext
from agentkernel.core.model import AgentReply, AgentReplyText, AgentRequest

def whoami() -> str:
    principal = ToolContext.get().principal        # the caller, with the agent as `actor`
    return f"{principal.subject} in {principal.groups}"

class OnlyOps(PreHook):
    async def on_run(self, session: Session, agent: Agent, requests: list[AgentRequest]) -> list[AgentRequest] | AgentReply:
        principal = session.get_principal()         # the run's principal; session.get_owner() is who opened the session
        if "ops" not in principal.groups:
            return AgentReplyText(response="This agent serves the ops group only.")  # a reply ends the run
        return requests

    def name(self) -> str:
        return "only-ops"
```

Messaging integrations build the principal at the edge (`provider: messaging:<platform>`, the
platform user as `subject`, the workspace or tenant as `namespace`), so the same tools work on
Slack as on REST. A bring-your-own provider subclasses `agentkernel.identity.IdentityProvider`
(`name`, `async authenticate(credential, context)` returning a `Principal` or raising
`AuthenticationError`, `security_scheme()`), is selected by its dotted path in `identity.provider.type`,
and can be checked with the `agentkernel.identity.provider.testing.IdentityProviderContract` pytest
suite. Examples: `examples/api/identity/oidc-keycloak` (`oidc` against a Keycloak realm, with Auth0
and Okta configurations beside it), `examples/api/identity/custom-provider` (a provider of your own),
`examples/api/identity/principal-in-tools` (the principal in tools and a hook),
`examples/api/identity/protocols` (MCP and A2A), `examples/cli/openai-identity` (the CLI),
`examples/aws-serverless/openai-cognito`, `examples/azure-containerized/openai-entra` and
`examples/gcp-containerized/openai-firebase` (the cloud providers in their deployments),
`examples/api/thread-openai` (two users), `examples/api/agui` (one credential) and
`examples/aws-serverless/openai-auth` (the static block and an Auth0 block in its README). The
`ak-cloud-deploy` skill says where the block lives on each deployment target.

**Granting access (optional):** authenticating a caller does not limit which agents it runs. An
`authorization` block does. Without it nothing is restricted; with it the policy denies by default,
so a caller runs an agent only when a grant gives it a level on that agent.

**Ask:** Where does the policy live? In the configuration (`static`, below), or in a policy engine the
organisation already runs: a Casbin policy file (`casbin`), an OpenFGA store (`openfga`), or a policy
decision point that speaks the OpenID Authorization API, such as Cerbos (`authzen`). See "Policy
engines" below for those.

```yaml
authorization:
  type: static                       # static | casbin | openfga | authzen | a dotted path to an Authorizer subclass
  static:
    grants:
      - subjects: [group:support]    # '*' | authenticated | user:<subject> | group:<name> | role:<name> | provider:<name>
        agents: [support-triage]     # an agent id | '*' | tag:<name>
        level: write                 # read | write | admin; the highest level granted wins
      - subjects: [provider:messaging:slack]   # a Slack sender is not a user:<subject>
        agents: [support-triage]
        level: read
    tools:
      - agent: support-triage
        tiers: {refund_order: admin} # the lowest level that is offered the tool
        deny: [purge_queue]
```

Tell the user what changes once the block exists:
- An agent a caller may not see answers like one that does not exist (a 404 on REST chat, AG-UI and
  every A2A route of the agent; an MCP tool that is not listed). An agent it sees and holds no level
  on is a 403 (`Agent not available` on MCP). Who sees an agent without a grant is its `visibility`:
  `private` (default) nobody, `internal` every authenticated caller, `public` everyone.
- The catalog (`GET /api/v1/agents`), `/a2a/catalog`, MCP `tools/list` and AG-UI's `/agents` list
  only the agents the caller may see.
- A session is continued only by the principal that owns it, and a scheduled occurrence whose owner
  lost access is skipped, with the reason in the task's `last_error`.
- Every caller needs a grant: a messaging sender through `provider:messaging:<platform>`, a LiveKit
  caller through `provider:realtime:livekit`, a caller with no credential (and a CLI run without
  `--token`) through `*`.
- The tool policy is published for each run (`ToolContext.get().access_level`) and narrows the tools
  and skills the listings show. A call to a denied tool is not run on any supported framework or
  realtime call, and is answered with the reason, except on an OpenAI Agents SDK realtime call, which answers `Tool <name> not found`;
  on the OpenAI Agents SDK, Pydantic AI, the Claude Agent SDK and Microsoft Agent Framework the tool is also hidden from the model. Tools the model provider runs (hosted and built-in tools)
  are not gated and are logged at startup.
- Under the block a LangGraph agent must bind its tools with `LangGraphToolBuilder.bind`, a
  smolagents code agent must use the local executor, and an OpenAI Agents SDK agent must bind tools
  that run in the process (a local `ShellTool`, `LocalShellTool`, `ApplyPatchTool`, `ComputerTool`,
  `CustomTool`) as function tools; otherwise the agent does not load.
- On LangGraph the gate covers the calls a `ToolNode` makes and every tool bound with
  `LangGraphToolBuilder.bind`, however it is called. A graph node that calls an unbound tool or a
  plain function itself is your own code: neither the gate nor the startup check sees it, so ask
  `ToolContext.get().session.get_tool_filter()` there (`allows(name)`, `reason(name)`), or call the
  bound tool instead.
- A run keeps the policy of the agent it started with, so state the tiers of the tools it can reach
  (a handoff target's, a sub-agent's, a CrewAI coworker's) in that agent's policy.
- The policy covers the tools an agent declares when it loads. Tools that exist only inside a run (an
  MCP server's) are left out of, or refused in, a run under the block on Pydantic AI, Microsoft Agent
  Framework and Google ADK; an OpenAI Agents SDK agent with `mcp_servers`, or with a handoff that does
  not hold its agent (`realtime_handoff(...)`), does not load while it is configured. A Claude Agent
  SDK agent is the exception: the block gates only the tools OAK serves it, so the tools of its other
  `mcp_servers`, like Claude Code's built-in tools, are outside the gate. They are logged at startup;
  restrict them with the SDK's own permission settings (`allowed_tools`, `disallowed_tools`).
- Put the same block in the configuration of every process (the one that accepts requests and the
  one that runs agents).

**Policy engines (when the grants already live somewhere else):** the engine replaces `static`'s
`grants`; everything in the list above stays the same, and each engine's section takes the same `tools`
list as `static`. An engine is asked whether a subject (`*`, `authenticated`, `user:<subject>`,
`group:<name>`, `role:<name>`, `provider:<name>`) holds a level (`read`, `write`, `admin`) on a
resource (`agent:<id>`, or `tag:<name>` for each tag the agent carries); the caller holds the highest
level it says yes to. A messaging sender and a caller with no credential have no `user:` name.

```yaml
# Casbin: uv add "agentkernel[casbin]". The files are read once at startup.
authorization:
  type: casbin
  casbin:
    policy: policy.csv               # rules: p, <subject>, <resource>, <level>   and   g, <subject>, <subject>
    # model: model.conf              # a Casbin model of your own; its request must be (subject, resource, action)
    tools:
      - agent: support-triage
        tiers: {refund_order: admin}
```

```csv
p, group:support, agent:support-triage, write
p, authenticated, tag:help, read
g, group:sre, role:operator
p, role:operator, agent:support-triage, admin
```

```yaml
# OpenFGA: uv add "agentkernel[openfga]". Needs OpenFGA 1.8 or later (batch check).
authorization:
  type: openfga
  openfga:
    api_url: https://openfga.internal
    store_id: 01HVMMBCMGZNT3SED4Z17ECXCA
    api_token_key: OPENFGA_API_TOKEN # names a secret; omit when the server takes no token
```

```yaml
# AuthZEN: uv add "agentkernel[auth]". Any decision point with the OpenID Authorization API 1.0.
authorization:
  type: authzen
  authzen:
    pdp_url: https://pdp.internal
    token_key: PDP_TOKEN             # names a secret, sent as a bearer token
    subject_properties:
      roles: cerbos.roles            # only when the policy reads a fact under another name (Cerbos reads roles here)
```

Tell the user:
- **OpenFGA** grants are tuples: `group:support#member` `write` `agent:support-triage`, `user:*` `read`
  `agent:faq` for everyone. A reference model for these names ships in the package
  (`OpenFGAAuthorizer.PACKAGED_MODEL`; write it with `fga model write`). The caller's groups, roles and
  provider travel with each check and are never written to the store. An id is percent-encoded where
  OpenFGA cannot take it (`provider:messaging%3Aslack`).
- **AuthZEN** sends the caller as the subject (`type: user`, `id: <subject>`) with properties the
  policy reads: `subjects` (every name the caller goes by), `groups`, `roles`, `provider`, `namespace`
  and `anonymous`.
- **An existing policy** has names of its own. A `mapping` in the engine's section gives them, so no
  second policy is written: `subject.user: "employee:{subject}"`, `resource.agent: "ai_agent:{id}"`,
  `levels: {read: viewer, write: operator, admin: owner}`, and null for a subject form, the tag or a
  level the policy does not have. Adding `mapping.tool` (`resource`, `action`, `names`) lets the engine
  decide each tool call itself; `tools` must then be empty, and every tool needs a rule, since an
  engine denies what it holds nothing about.
- **An engine that cannot answer approves nothing**: the request fails and the run does not start.
  An OpenFGA request is not retried, so each request is bounded by `timeout`. A decision of more than
  500 checks is sent 50 checks to a request, ten at a time, so it can take longer than `timeout`.
- Use `https` for `api_url` (when it takes a token) and `pdp_url`: plain `http` to another host is
  accepted for a network that encrypts the hop itself, and logged as a warning at startup.
- Every process that carries the block must reach the engine: the Casbin files in each image, the
  OpenFGA or decision point address and its token secret in each environment.
- A policy system that is none of these is an `EngineAuthorizer` subclass with one method
  (`async _allowed(question) -> bool`), named by its dotted path in `authorization.type`.

Examples: `examples/api/authorization/static`, `casbin`, `openfga` and `authzen` (the same policy in
each backend's form), `existing-model` (a `mapping` onto an OpenFGA model in an enterprise's names) and
`custom-engine` (an `EngineAuthorizer` subclass for a policy service of its own).

**Credentials for downstream calls (optional):** an `identity.credentials` block keeps each
authenticated request's credential, encrypted, until its run ends; a tool asks
`await ToolContext.get().credentials.token_for(audience)` and returns `CredentialError` as its
result. Set `encryption_key` (a secret holding a base64url 32-byte key) and a shared store
(`redis`, `valkey`, `dynamodb`) whenever requests and agents run in different processes, and one
`exchangers` entry per audience:
- `rfc8693`: OAuth 2.0 Token Exchange at the authorization server's token endpoint (Keycloak 26.2 or
  later, or any server that implements RFC 8693). Needs `agentkernel[auth]`. The exchange is made as
  the run's agent: the client its descriptor declares (`registry.agents.<id>.identity`), or the
  block's default client for an agent that declares none.
- `passthrough`: forwards the user's token unchanged. Development only; an API that checks its
  audience refuses it.
- a dotted path to a `TokenExchanger` subclass, for another flow.

```yaml
identity:
  # provider: the block above
  credentials:
    encryption_key: AK_CREDENTIAL_KEY  # names a secret: a base64url 32-byte key; required by every store but in_memory
    store:
      type: redis                      # in_memory (default, one process only) | redis | valkey | dynamodb
      redis:
        url: redis://cache:6379
    exchangers:
      - audience: orders-api           # what the tool passes to token_for(...)
        type: rfc8693
        rfc8693:
          token_endpoint: https://idp.example/realms/corp/protocol/openid-connect/token
          client_id: oak-agents        # the default client, for an agent that declares none
          client_secret_key: OAK_AGENTS_CLIENT_SECRET   # names a secret, never the secret itself

registry:
  agents:
    orders:                            # optional: a client of its own for one agent
      identity:
        client_id: orders-agent
        client_secret_key: ORDERS_AGENT_CLIENT_SECRET
```

A refused exchange reaches the tool as a `CredentialError` carrying only the endpoint's error code
(`was refused: invalid_request`); the endpoint's description of why is in the debug log of the
`ak.identity.credential.rfc8693` logger. An answer that is not what was asked for (an ID token for an
access token, or an access token that is not a `Bearer` one) is a failure too. The authorization server decides who may exchange: on
Keycloak the requesting client must be confidential with standard token exchange enabled, the
audience a client of the same realm, and the user's token must name the requesting client in its
`aud` claim.

```python
from agentkernel.core.tool import ToolContext
from agentkernel.identity import CredentialError

async def list_orders(customer_id: str) -> str:
    """List a customer's orders."""
    try:
        token = await ToolContext.get().credentials.token_for("orders-api")
    except CredentialError as error:
        return f"Cannot reach the orders API: {error}"   # anonymous caller, no exchanger, a refused exchange, store down, ...
    ...  # call the API with Authorization: Bearer <token>
```

Example: `examples/api/identity/token-exchange` (Keycloak's standard token exchange, a Redis store,
and an orders API that accepts only tokens issued for it).

---

#### Agent Registry

Every agent has a **descriptor**: its id, name, version, description, owner, tags, tools and the
surfaces it is served on. The agent catalog (`GET /api/v1/agents`), A2A cards, MCP agent tools and
the AG-UI listing are all built from it. There is nothing to install or enable: with no `registry`
block the descriptors live in the process that loads the agents.

1. Describe each agent. The description is catalog text for people and other agents (an A2A card
   and an MCP tool publish it); an agent's instructions are never published. It defaults to the
   description the framework keeps for the agent, where it has one apart from the instructions
   (OpenAI `handoff_description`; the `description` of an ADK, Pydantic AI, MAF, Claude or
   smolagents agent; nothing for CrewAI and LangGraph). Declare it, or replace the default, where
   the agent is loaded:
```python
OpenAIModule([general, math]).describe(
    general, description="Answers general questions", version="1.2.0", tags=["support"]
).describe(math, description="Solves math problems", surfaces=["rest"])
```
   or per agent id in `config.yaml`, which wins over what the code declares:
```yaml
registry:
  agents:
    math:
      description: Solves math problems
      version: "1.2.0"        # quoted: YAML reads 1.2 or 2 as a number, which is refused
      owner: finance-platform
      tags: [calculation]
      surfaces: [rest]        # rest | a2a | mcp | agui; [] = none; omitted = every surface
```
   An unknown key under an agent, or under `registry`, stops the application at startup.

2. Choose the surfaces. An agent with no `surfaces` is on every surface. Each of `rest`, `a2a`,
   `mcp` and `agui` decides whether the agent can be reached that way. An agent kept off `rest` is
   left out of the catalog, a chat request naming it is a 404 (the answer an unknown agent gets), and
   a chat request naming no agent runs the first agent on `rest`. Messaging integrations, the CLI and
   a task an agent schedules itself are not governed by `surfaces`; a task created by a chat request
   keeps that request's surface for its occurrences. `visibility` (`private`, `internal`,
   `public`) says who may see an agent without holding a level on it once an `authorization`
   block exists (see Identity, "Granting access"); without that block it changes nothing.

3. Read the catalog: `GET /api/v1/agents?limit=50&tags=support` returns
   `{"agents": [<descriptor>...], "next_cursor": ...}`, ordered by id.

4. **Split deployments only**: share the registry so the IO process lists and serves agents the
   agent runner hosts, without importing the agent modules there:
```yaml
registry:
  type: redis               # redis | valkey | dynamodb (the same extras as the session store)
  redis:
    url: redis://localhost:6379
```
   - Start the runner first: A2A cards and MCP tools are built when the IO process starts.
   - Every agent runner on the input queue must host every agent the IO process serves.
   - Each process applies its own `registry.agents` block to what it reads, so put `surfaces`
     restrictions in one file both processes read (or declare them in code with
     `Module.describe`). The IO process decides what it lists and mounts, and answers the 404
     itself for a chat request naming an agent its registry does not know or keeps off `rest`;
     the agent runner checks again from its own copy of the descriptor. An IO process whose
     registry knows no agent at all queues every request and leaves the answer to the runner.
   - Descriptors do not expire and a `ttl` is refused at startup. After a deployment that renames
     or removes an agent, delete its record from the store.

---

#### Secret Resolution

**What it does:** `SecretManager.current().get("OPENAI_API_KEY")` resolves an
environment-variable-style key (`^[A-Z][A-Z0-9_]*$`) in a fixed order: the process environment, then a
TTL'd process cache, then the configured provider (`secret.provider.type`). A set, non-empty
environment variable always wins; an empty one counts as absent. A resolved value is **never written
back to `os.environ`** — hand it to the SDK explicitly. The capability is always on (no `enabled`
flag); the default `env` provider costs nothing.

**Ask:** Which provider — `env` (default; the process environment), `aws_ssm` (AWS SSM Parameter
Store; needs the `aws` extra and `secret.prefix`), `kubernetes` (Kubernetes Secrets mounted into the
pod as files; no extra), or a dotted path to your own `SecretProvider`
subclass?

**1. Install the extra (aws_ssm only):**

```bash
uv add "agentkernel[aws]"
```

**2. Add a `secret` block to `config.yaml`** (optional for `env`, which is the default):

```yaml
secret:
  provider:
    type: aws_ssm              # env (default) | aws_ssm | kubernetes | my_pkg.secrets.MyProvider
    # kubernetes:
    #   mount_path: /var/run/secrets/agentkernel   # only for Secrets mounted outside the Helm chart
  prefix: myproduct-dev-agents # required by aws_ssm; AWS Terraform injects AK_SECRET__PREFIX when ssm_enabled = true
  cache_ttl: 300               # seconds a provider hit is cached; 0 disables caching (rotation-pickup window)
```

With `aws_ssm`, the key `OPENAI_API_KEY` is read from the SSM parameter
`/ak/{prefix}/openai_api_key` (key lowercased, `GetParameter` with decryption). `prefix` must be a single
path segment. Create the parameters yourself as `SecureString`.

With `kubernetes`, the key is the file `<mount_path>/<secret-name>/OPENAI_API_KEY`, found across every
mounted Secret (the same key in two Secrets is an error). Data keys must be named exactly like the OAK key
(`OPENAI_API_KEY`). On the Helm chart, set `secretStore.enabled: true` and list the Secrets in
`secretStore.secrets`; see `examples/k8s/openai-queue-mode`.

**3. Resolve secrets in agent code instead of reading `os.environ`:**

```python
from agentkernel.secret import SecretManager
from agents import set_default_openai_key

# Required secret: a miss raises SecretNotFoundError at startup, not on the first model call
set_default_openai_key(SecretManager.current().get("OPENAI_API_KEY"))

def get_weather(city: str) -> str:
    # Optional secret: default=None turns a miss into None instead of raising
    api_key = SecretManager.current().get("WEATHER_API_KEY", default=None)
    ...
```

Errors: `SecretNotFoundError` (no layer has the key and no `default`), `SecretError` (the provider
failed — credentials, network, IAM; never masked by `default`), `ValueError` (malformed key). Use
`SecretManager.current().invalidate(key)` / `.clear()` to drop cached values. A custom provider
subclasses `agentkernel.secret.SecretProvider`, implements `get_secret(key) -> str | None`
(return `None` on a miss), and can be checked with the `agentkernel.secret.testing.SecretProviderContract`
pytest suite. See `examples/cli/openai-secret` (env), `examples/aws-serverless/openai` (aws_ssm) and
`examples/k8s/openai-queue-mode` (kubernetes).

#### A2UI

Let an agent answer with an *interface* rather than prose. It replies with an [A2UI](https://a2ui.org/)
document — JSON naming components your frontend already implements — and OAK labels it, so
the reply arrives as an object with `media_type` beside it instead of a string the client has to
parse a second time.

Two things make it work, and only the second is configuration. **OAK ships no component
catalog**: one listing components your frontend cannot draw is worse than none, because the model
emits them confidently and nothing renders.

1. Update `config.yaml`:
```yaml
a2ui:
  enabled: true
  agents:
    - expenses        # omit for every agent
```

2. Tell the agent the format and give it *your* catalog, in its instructions. Naming the agent above
   is the declaration that it emits A2UI; a reply from it that does not parse as JSON is left alone,
   so ordinary prose turns are unaffected:
```python
CATALOG = """
Reply with ONLY a JSON object in the A2UI format when the answer is better shown than described —
no prose around it, no markdown fence. One component MUST have "id": "root".

{"version": "v1.0", "createSurface": {"surfaceId": "<name>", "components": [...]}}

The components this client can draw, and nothing else:
  Card {"children": [ids]} | Text {"text"} | TextField {"label", "name"} | Button {"label"}

For anything that does not need an interface, reply with ordinary prose. Most turns are prose.
"""

expenses_agent = Agent(name="expenses", instructions=f"{YOUR_INSTRUCTIONS}\n\n{CATALOG}")
```

3. Read it on the client. `media_type` is the switch — present means `result` is the object:
```json
{"result": {"version": "v1.0", "createSurface": {...}},
 "media_type": "application/a2ui+json",
 "session_id": "user-123"}
```

4. Two limits worth knowing before you build on this. It does **not** reach a streamed run
   (a streaming `execution.mode`) — the hook runs on `Runtime.run`, and a warning says so on the first
   request. And it does **not** touch a reply from an agent you gave a framework `output_type`,
   since that schema is yours and OAK has never seen it; write your own post-hook there.
   See `examples/api/a2ui-openai` for a full demo including a small React renderer.

---

### What to Do Next

You've added new capabilities to your project. Here's what you might do next:

- **Add more tools & agents** → Use the `ak-build` skill to add new tools and specialist agents that leverage your new capabilities (e.g., agents that use guardrails or hooks).
- **Connect a messaging platform** → Use the `ak-add-integration` skill to add Slack, WhatsApp, Telegram, or other channels so users can interact with your enhanced agents.
- **Deploy to cloud** → Use the `ak-cloud-deploy` skill to deploy your agent (with all its capabilities) to AWS or Azure.
- **Set up testing** → Use the `ak-test` skill to verify your capabilities work correctly — especially guardrails and hooks.
- **Extend knowledge backends** → Contributors can use `.agents/skills/ak-dev-new-knowledgebase-integration/SKILL.md` to add new KnowledgeBase adapters.
