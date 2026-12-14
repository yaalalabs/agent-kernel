---
sidebar_position: 1
---

# Examples Overview

The Open Agent Kernel repository includes a comprehensive set of examples demonstrating different **multi-cloud deployment patterns**, frameworks, and integrations for **AWS, Azure, and GCP**. All examples are located in the [examples](https://github.com/yaalalabs/agent-kernel/tree/develop/examples) directory and are organized by deployment method and use case.

## Directory Structure

The examples are organized into the following main categories:

### 📁 API Examples (`/examples/api`)

Examples demonstrating OAK's API capabilities and integrations:

- **`a2a/`** - Agent-to-Agent (A2A) compatibility examples
  - `multi/` - Multi-agent runtime with Smolagents and OpenAI agents exposed as A2A compatible
- **`mcp/`** - Model Context Protocol (MCP) integration examples
  - `multi/` - Multi-agent runtime with agents exposed as MCP tools
- **`agui/`** - AG-UI protocol example: an OpenAI Agents SDK agent driven by a React/Vite frontend
  over a streamed AG-UI event surface, with shared state and client-context tools
- **`a2ui-openai/`** - A2UI example: an OpenAI Agents SDK agent replying with declarative A2UI interfaces
  (`application/a2ui+json` payloads) rendered by a React/Vite frontend, with the `a2ui` config block enabled
- **`hitl/`** - Human-in-the-loop example: an OpenAI Agents SDK agent with a gated tool and a
  LangGraph agent asking multiple-choice and free-text questions, both paused and resumed from a
  minimal React AG-UI frontend
- **`slack/`** - Slack integration example
- **`whatsapp/`** - WhatsApp integration example
- **`instagram/`** - Instagram integration example
- **`telegram/`** - Telegram integration example
- **`schedule-openai/`** - Deferred and recurring chats: a chat request carrying a `schedule` block is registered instead of run (HTTP 202), with the in-process `local` provider, an `in_memory` task store, the `/api/v1/schedules` management routes, and an agent that can schedule work itself
- **`cost-litellm/`** - Cost management through a LiteLLM proxy in Docker Compose: each user's own key and budget, the `/api/v1/cost` budget and usage routes, a sample budget rule, and an app sending its own end users' questions; runs with no provider key on a priced mock model
- **`cost-agentgateway/`** - The same through Agentgateway: runtime keys in hybrid storage, the attribution header mapping, a private admin port, and the gateway's 429 budget refusal
- **`claude/`** - Claude Agent SDK subagents and a bound tool served through the REST chat endpoint
- **`claude-hitl/`** - Claude Agent SDK tool approval: pause a REST request, approve or deny it, and resume the same session
- **`claude-streaming/`** - Claude Agent SDK token streaming over SSE (`rest_streaming`), including a bound tool's call, arguments and result as stream events
- **`crewai-streaming/`** - CrewAI token streaming over SSE (`rest_streaming`), with text deltas and message boundaries
- **`smolagents-streaming/`** - smolagents token streaming over SSE (`rest_streaming`), including the `final_answer` tool call and its result
- **`identity/`** - Identity: `oidc-keycloak/` (the `oidc` provider against a Keycloak realm, with Auth0 and Okta configurations), `custom-provider/` (a provider of your own for signed API keys), `principal-in-tools/` (the caller in tools and hooks), `protocols/` (bearer tokens over MCP and A2A) and `token-exchange/` (a tool calling a downstream API with a token Keycloak exchanged for it) ([Identity and Access](../advanced/identity-and-access.md))
- **`authorization/`** - Authorization: one example per backend over the same policy (`static/`, `casbin/`, `openfga/`, `authzen/`), `existing-model/` (an OpenFGA model in an enterprise's own names, reached through a `mapping`) and `custom-engine/` (an `EngineAuthorizer` subclass for a policy service of its own)

### 📁 CLI Examples (`/examples/cli`)

Command-line interface examples for local development and testing:

- **`adk/`** - Google ADK (Agent Development Kit) agents with CLI interaction
- **`crewai/`** - CrewAI framework integration examples
- **`guardrail/`** - Content safety and compliance validation examples
  - `openai/` - OpenAI Guardrails integration with LangGraph agents
- **`langgraph/`** - LangGraph framework integration examples
- **`logfire/`** - Pydantic Logfire tracing over the OpenAI Agents SDK example
- **`cloudwatch/`** - AWS CloudWatch tracing (OpenTelemetry to X-Ray) over the OpenAI Agents SDK example
- **`maf/`** - Microsoft Agent Framework (MAF) integration examples
- **`multi/`** - Multi-agent examples combining different frameworks
- **`openai/`** - OpenAI Agent SDK integration examples
- **`openai-dynamic/`** - OpenAI Agent SDK agents registered dynamically at runtime
- **`openai_structured/`** - OpenAI Agent SDK agent returning structured (Pydantic) output
- **`openai-identity/`** - The CLI as a signed-in caller: a bearer token in `AK_CLI_TOKEN` or `--token`, authenticated once through the `identity` block
- **`openai-secret/`** - Secrets resolved through `SecretManager` with the default `env` provider: a required model key read at startup and an optional tool key that degrades gracefully (see the [Secret Resolution](../advanced/secrets.md) guide)
- **`pydanticai/`** - Pydantic AI framework integration examples
- **`claude/`** - Claude Agent SDK integration example: a triage agent delegating to subagents, with an OAK tool
- **`smolagents/`** - HuggingFace smolagents `CodeAgent` integration examples
- **`knowledgebase/openai/`** - OpenAI Agents knowledge base demos split into `chromadb/`, `neo4j/`, `starburst/`, `okf/` (Open Knowledge Format markdown bundle), and `multi/`

Per-run framework context/state demos — a grocery assistant that carries a cart across turns through the reserved `framework_context` session key, one per framework, using each framework's native context mechanism (see the [Session](../core-concepts/session.md) guide):

- **`openai_context/`** - OpenAI Agents SDK, via `RunContextWrapper.context`
- **`langgraph_context/`** - LangGraph, via a declared state channel on a custom state schema
- **`adk_context/`** - Google ADK, via `ToolContext.state`
- **`pydanticai_context/`** - Pydantic AI, via `RunContext.deps`
- **`claude_context/`** - Claude Agent SDK, via `ToolContext.get().framework_context` in bound Python tools
- **`maf_context/`** - Microsoft Agent Framework, via `FunctionInvocationContext.session.state`

Per-agent native run options demos, one per framework plus a per-run factory variant: each declares that framework's turn-limit option and progress-hook option through `Module.run_options` and appends a deterministic `Run stats:` line to every reply (see the [Runner](../core-concepts/runner.md#native-run-options) guide):

- **`openai-run-options/`** - OpenAI Agents SDK, `max_turns`, `RunHooks` and a `RunConfig` with `call_model_input_filter`
- **`openai-dynamic-run-options/`** - OpenAI Agents SDK, a `Module.run_options` factory computing a `RunConfig` and `max_turns` per run beside static keywords
- **`langgraph-run-options/`** - LangGraph, a `RunnableConfig` with `callbacks` and `recursion_limit`
- **`adk-run-options/`** - Google ADK, `plugins` and a `RunConfig` with `max_llm_calls`
- **`pydanticai-run-options/`** - Pydantic AI, `UsageLimits` and an `event_stream_handler`
- **`maf-run-options/`** - Microsoft Agent Framework, `options` (`max_tokens`) and `function_invocation_kwargs`, with progress from the native chat and function middleware
- **`crewai-run-options/`** - CrewAI, a `Crew` `step_callback` and `max_rpm`
- **`smolagents-run-options/`** - smolagents, `max_steps` (progress via the native `step_callbacks` constructor argument)
- **`claude-run-options/`** - Claude Agent SDK, `max_turns` and a native `PostToolUse` hook via `hooks=`

### 📁 Sandbox Examples (`/examples/sandbox`)

Sandbox capability examples (execute code/commands in an isolated, permission-bounded environment). See the [Sandbox](../advanced/sandbox.md) guide:

- **`basic/`** - Enable the sandbox, run code, persist a workspace across turns, manage named sessions
- **`profiles/`** - Multiple named workload profiles (provider + scope routing: a docker-backed workspace and a local throwaway sandbox)
- **`policy/`** - Policy/permissions on the docker provider: an enforced envelope (network deny, resource limits), the fail-closed `strict` model for what docker cannot enforce (egress allowlist), and a profile that permits package installs
- **`docker/`** - The docker provider: container-isolated execution, package installs, and enforced network policy (requires a Docker daemon)
- **`daytona/`** - The daytona provider: cloud container sandboxes with enforced network and resource policy and native idle auto-stop (requires a Daytona API key)
- **`e2b/`** - The e2b provider: Firecracker micro-VM sandboxes with a stateful Jupyter kernel (variables persist across executions) and enforced network policy (requires an E2B API key)
- **`identity/`** - Sandbox code running under the authenticated end user's identity, end-to-end over REST (custom pre-hook, principal resolver, and bring-your-own provider)
- **`identity-provider/`** - Sandbox code running as the caller with configuration alone: an `identity` block, `identity.mode: user` and the default principal resolver, with an `authorization` block keeping each session and its sandbox with the caller who opened it
- **`boxd/`** - The boxd provider: isolated micro-VM sandboxes with enforced network and resource policy; idle machines go to standby (requires a boxd API key)
- **`ec2-ssm/`** - The ec2_ssm provider (mode-3 attach): execute code on an existing EC2 instance over SSM (manual; requires a real instance and AWS credentials)
- **`broker-kafka/`** - The queue broker flavor over Kafka: a two-process split where the worker runs read-only kubectl pods in a kind cluster via the kubernetes provider, with RBAC as the security boundary (requires Docker, kind, kubectl)
- **`broker-nats/`** - The queue broker fully in-cluster: pipeline plus sandbox worker deployed by the ak-k8s Helm chart over NATS, with sandbox pods in a hardened namespace (requires a micro-cluster and Helm)

### 📁 Memory Examples (`/examples/memory`)

Session, cache, and memory-backend examples. See the [Choosing a Memory Backend](../core-concepts/memory-backends.md) guide for help picking one:

- **`key-value-cache/`** - Volatile and non-volatile caches shared between hooks and agent tools
- **`redis/`** - OpenAI agents on AWS Lambda with Redis sessions
- **`valkey/`** - OpenAI agents on AWS Lambda with Valkey sessions
- **`dynamodb/`** - OpenAI agents on AWS Lambda with DynamoDB sessions
- **`cosmos/`** - OpenAI agents on Azure Functions with Cosmos DB sessions

### 📁 Containerized Examples (`/examples/containerized`)

Docker-based deployment examples:

- **`openai/`** - OpenAI agents running in Docker containers with REST API access

### 📁 AWS Containerized Examples (`/examples/aws-containerized`)

AWS ECS/Fargate deployment examples:

- **`adk/`** - Google ADK agents deployed on AWS container services
- **`crewai/`** - CrewAI agents deployed on AWS container services
- **`openai-dynamodb-scalable/`** - OpenAI agents on AWS ECS with SQS queue mode for scalable, asynchronous request processing and DynamoDB response storage; the OpenAI key is read from SSM Parameter Store (`ssm_enabled`, `secret.provider.type: aws_ssm`)
- **`openai-sse-queue-mode/`** - OpenAI agents on AWS ECS in queue mode streaming token-by-token over SSE (`execution.mode: rest_streaming`) through the REST API gateway, with a Redis/Valkey response store
- **`openai-websocket/`** - OpenAI agents on AWS ECS over a WebSocket API in direct (non-queue) mode: one service authenticates `$connect`, runs the agent inline, and pushes the reply back over the same connection
- **`openai-websocket-scalable/`** - OpenAI agents on AWS ECS over a WebSocket API in queue mode: the REST/IO service enqueues chat frames and pushes responses, while a separately-scalable Agent Runner service processes them from SQS
- **`openai-stream/`** - OpenAI agents on AWS ECS over a WebSocket API in direct (non-queue) mode with `execution.mode: websocket_streaming`: the reply is delivered token-by-token as `STREAM_CHUNK` messages instead of one final `CHAT_RESPONSE`
- **`openai-stream-queue-mode/`** - OpenAI agents on AWS ECS over a WebSocket API in queue mode with `execution.mode: websocket_streaming`: the Agent Runner streams token-by-token chunks onto the Output Queue so it can scale independently of ingress
- **`openai-schedule/`** - Deferred and recurring chats on AWS ECS: EventBridge Scheduler owns the timers and delivers each occurrence into the Input Queue, with a DynamoDB schedule store and the `/api/v1/schedules` management routes on the REST service

### 📁 AWS Serverless Examples (`/examples/aws-serverless`)

AWS Lambda serverless deployment examples:

- **`adk/`** - Google ADK agents running on AWS Lambda
- **`crewai/`** - CrewAI agents running on AWS Lambda
- **`langgraph/`** - LangGraph agents running on AWS Lambda
- **`openai/`** - OpenAI agents running on AWS Lambda, with the OpenAI key read from SSM Parameter Store (`ssm_enabled`, `secret.provider.type: aws_ssm`)
- **`openai-auth/`** - The authorizer Lambda (`APIGatewayAuthorizer`) on the `static` provider, with an Auth0 `oidc` configuration documented beside it
- **`openai-cognito/`** - Amazon Cognito tokens checked by the authorizer Lambda through the `cognito` provider, on a user pool the example's Terraform creates
- **`websocket-openai/`** - OpenAI agents with WebSocket API for real-time bidirectional communication
- **`streaming-openai/`** - OpenAI agents with WebSocket event streaming (`execution.mode: websocket_streaming`)
- **`schedule-openai/`** - Deferred and recurring chats on AWS Lambda: EventBridge Scheduler delivers each occurrence into the Input Queue for the agent-runner Lambda, backed by a DynamoDB schedule store
- **`slack-openai/`** - Slack messaging integration on AWS Lambda: webhooks are served by the request-handler Lambda and replies are delivered by the response-handler Lambda
- **`a2a-mcp-openai/`** - A2A and MCP on AWS Lambda: the request-handler Lambda serves both through `LambdaProtocolHost` and the agent runs behind the Input Queue; the A2A and MCP routes carry no authorizer and the request handler authenticates them; ships real-deployment tests
- **`openai-langfuse-trace-evaluation/`** - Evaluation on production traffic: an OpenAI agent on AWS Lambda (queue mode) traced to Langfuse, whose traces are read back with `Trace.fetch_traces()`, graded by Opik LLM judges behind `/eval` and `/check` routes, and stored in DynamoDB

### 📁 Azure Containerized Examples (`/examples/azure-containerized`)

Azure Container Apps deployment examples:

- **`adk/`** - Google ADK agents deployed on Azure Container Apps
- **`crewai/`** - CrewAI agents deployed on Azure Container Apps
- **`openai-cosmos/`** - OpenAI agents on Azure Container Apps with Cosmos DB session storage
- **`openai-queue-mode/`** - OpenAI agents in queue mode on Azure Container Apps, with Azure Service Bus as the queue transport (separate API and agent-runner apps)
- **`openai-entra/`** - Microsoft Entra ID tokens on Azure Container Apps through the `entra` provider, with the API's app registration created by the example's Terraform

### 📁 Azure Serverless Examples (`/examples/azure-serverless`)

Azure Functions serverless deployment examples:

- **`adk/`** - Google ADK agents running on Azure Functions
- **`crewai/`** - CrewAI agents running on Azure Functions
- **`langgraph/`** - LangGraph agents running on Azure Functions
- **`openai/`** - OpenAI agents running on Azure Functions

### 📁 GCP Serverless Examples (`/examples/gcp-serverless`)

GCP Cloud Run serverless deployment examples (scale-to-zero). All run in queue mode: an edge service and an agent-runner service over Pub/Sub.

- **`openai/`** - OpenAI agents on Cloud Run with Redis sessions
- **`openai-auth/`** - OpenAI agents with JWT authentication via API Gateway, and the caller recovered in the app from `X-Forwarded-Authorization` by a provider of their own
- **`openai-firestore/`** - OpenAI agents with Firestore session storage
- **`openai-queue-mode/`** - Queue mode: an edge service and a push-driven agent-runner service over Pub/Sub, both scaling to zero

### 📁 GCP Containerized Examples (`/examples/gcp-containerized`)

GCP Cloud Run containerized deployment examples (always-on). Both run in queue mode: an edge service and an agent-runner service over Pub/Sub.

- **`openai/`** - OpenAI agents on Cloud Run with Redis sessions
- **`openai-auth/`** - OpenAI agents with JWT authentication via API Gateway, and the caller recovered in the app from `X-Forwarded-Authorization` by a provider of their own
- **`openai-firebase/`** - Firebase Authentication (Identity Platform) through the `firebase` provider, in queue mode

## Supported Frameworks

OAK supports multiple AI agent frameworks:

| Framework | Description | Examples Available |
|-----------|-------------|-------------------|
| **Google ADK** | Google's Agent Development Kit | CLI, AWS Containerized, AWS Serverless, Azure Containerized, Azure Serverless |
| **CrewAI** | Multi-agent orchestration framework | CLI, AWS Containerized, AWS Serverless, Azure Containerized, Azure Serverless, API |
| **LangGraph** | Graph-based agent framework | CLI, AWS Serverless, Azure Serverless |
| **OpenAI Agent SDK** | OpenAI's official agent framework | CLI, Containerized, AWS Serverless, AWS Containerized, Azure Serverless, Azure Containerized, GCP Serverless, GCP Containerized, API |
| **Pydantic AI** | Type-safe agent framework from the Pydantic team | CLI, API |
| **Claude Agent SDK** | Anthropic's Claude Code agent harness | CLI, API |
| **Microsoft Agent Framework** | Microsoft's unified agent framework, successor to AutoGen and Semantic Kernel | CLI, API |
| **smolagents** | HuggingFace's code-first agent framework | CLI |

## Deployment Patterns

### Local Development
- **CLI Examples**: Perfect for local development, testing, and prototyping
- Run agents directly from command line with immediate feedback

### API Integration
- **A2A Compatibility**: Enable agent-to-agent communication
- **MCP Integration**: Expose agents as Model Context Protocol tools
- **REST API**: Standard HTTP API for agent interaction

### Container Deployment (Multi-Cloud)
- **Docker**: Containerized agents with REST API endpoints
- **AWS ECS/Fargate**: Scalable container deployment on AWS
- **Azure Container Apps**: Scalable container deployment on Azure
- **GCP Cloud Run (Containerized)**: Always-on container deployment on GCP

### Serverless Deployment (Multi-Cloud)
- **AWS Lambda**: Event-driven, serverless agent execution on AWS
- **Azure Functions**: Event-driven, serverless agent execution on Azure
- **GCP Cloud Run (Serverless)**: Scale-to-zero agent execution on GCP
- Cost-effective for sporadic workloads
- Automatic scaling based on demand across all cloud platforms

## Getting Started

Each example includes:
- **README.md**: Detailed setup and usage instructions
- **build.sh**: Dependency installation script
- **Demo files**: Working example implementations
- **Tests**: Validation and testing capabilities

### Quick Start Steps

1. **Choose your deployment pattern** (CLI, Containerized, or Serverless)
2. **Select your preferred framework** (ADK, CrewAI, LangGraph, or OpenAI)
3. **Navigate to the example directory**
4. **Follow the README instructions** for setup and execution

### Common Setup Pattern

Most examples follow this pattern:
```bash
# Install dependencies
./build.sh

# For local development
./build.sh local

# Run the example
python demo.py  # or server.py for API examples
```

## Integration Features

### A2A (Agent-to-Agent) Compatibility
Enable agent-to-agent communication by setting `a2a.enabled = True` in your configuration.

### MCP (Model Context Protocol) Support
Expose agents as MCP tools by setting:
```python
mcp.enabled = True
mcp.expose_agents = True
```

### Multi-Agent Runtimes
Several examples demonstrate running multiple agent frameworks within a single OAK runtime, showcasing the platform's flexibility and interoperability.

## Prerequisites

Depending on the example you choose, you may need:
- Python 3.12+ with UV package manager
- Docker (for containerized examples)
- **AWS CLI and credentials** (for AWS examples)
- **Azure CLI and credentials** (for Azure examples)
- **GCP CLI (`gcloud`) and credentials** (for GCP examples)
- **Terraform** (for multi-cloud infrastructure deployment)
- Valid API keys for the respective AI services (OpenAI, etc.)

## Use Cases: Skills-Driven End-to-End Agents

The [`use-cases/`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases) directory contains complete agent projects built end-to-end using OAK skills and a coding assistant. Each use case starts from a `SPEC.md` describing the agent's purpose and requirements, then uses the `ak-init`, `ak-build`, `ak-add-capabilities`, `ak-cloud-deploy`, and `ak-test` skills to generate all project files.

### Available Use Cases

- **`waste-sorting-assistant/`**: A waste sorting advisor agent that recommends disposal categories (recycle, compost, landfill, hazardous waste) based on item material and the user's local recycling rules. Includes OpenAI Agents SDK integration, session memory for region-specific rules, and AWS Lambda deployment with DynamoDB-backed session persistence.
- **`mathru-phm-companion/`**: A WhatsApp maternal health companion that helps expectant mothers track clinic schedules and report symptoms, and helps their assigned Public Health Midwife triage escalations. Includes multi-agent handoffs via the OpenAI Agents module, WhatsApp integration, phone-number-keyed session memory, input/output guardrails, and a SQLite-backed store for registrations and escalations.

### How to Use the Use Cases

See [`use-cases/README.md`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases/README.md) for the full workflow, from installing OAK skills to asking a coding assistant to generate a complete project from a `SPEC.md`.

Unlike the `examples/` directory (which demonstrates specific deployment patterns and integrations), the `use-cases/` directory shows complete domain-specific agents that were built by a coding agent using the OAK skills pack.

## Next Steps

- Browse the specific framework examples that match your use case
- Start with CLI examples for local development
- Progress to containerized or serverless deployments for production
- Explore multi-agent examples for complex orchestration scenarios
- See [`use-cases/`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases) for complete agents built with OAK skills

For detailed implementation guides, refer to the individual README files in each example directory.
