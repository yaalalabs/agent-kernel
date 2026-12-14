---
sidebar_position: 3
---

# Agent Skills

Open Agent Kernel (OAK) ships with **Agent Skills**: structured guides that coding agents (GitHub Copilot, Claude Code, Codex, etc.) can follow to help you build, extend, and deploy AI agents. Skills use the [Agent Skills Open Standard](https://agentskills.io) (SKILL.md format) for cross-agent compatibility.

## What Are Agent Skills?

Agent Skills are machine-readable guides that coding agents discover and follow automatically. Instead of reading documentation yourself and translating it into code, you describe what you want in natural language and the coding agent reads the relevant skill to generate correct, idiomatic code for OAK.

Each skill is a `SKILL.md` file with:
- **YAML frontmatter**: name, description, metadata for discovery (~100 tokens)
- **Markdown body**: step-by-step instructions, code templates, checklists (under 5000 tokens)
- **Reference files** (some skills): long material kept beside `SKILL.md`, which the agent reads only when the skill points to it

## Installing Skills

The `ak` CLI (installed with `agentkernel`) can copy bundled skills into your project:

```bash
# List available skills
ak skill list

# List supported coding assistants and their skill directories
ak skill assistants

# Install all skills (default: GitHub Copilot → .agents/skills/)
ak skill install

# Install for a specific coding assistant
ak skill install --assistant claude    # → .claude/commands/
ak skill install --assistant cursor    # → .cursor/rules/
ak skill install --assistant windsurf  # → .windsurf/rules/
ak skill install --assistant codex     # → .codex/skills/
ak skill install --assistant aider     # → .aider/skills/

# Install a single skill
ak skill install ak-init --assistant claude

# Update previously installed skills to latest version
ak skill update
ak skill update --assistant claude
```

### Supported Assistants

| Assistant  | Directory          | Description                          |
|------------|--------------------|--------------------------------------|
| `copilot`  | `.agents/skills`   | GitHub Copilot (VS Code / JetBrains) |
| `claude`   | `.claude/commands`  | Claude Code (Anthropic)              |
| `cursor`   | `.cursor/rules`    | Cursor IDE                           |
| `windsurf` | `.windsurf/rules`  | Windsurf (Codeium)                   |
| `codex`    | `.codex/skills`    | Codex CLI (OpenAI)                   |
| `aider`    | `.aider/skills`    | Aider                                |

Once installed, skills are automatically discovered by the corresponding coding agent.

## Giving Your Assistant the Docs

Skills tell a coding assistant how to do a task. To let it look things up as well, point it at the docs. The site publishes them in the [llms.txt](https://llmstxt.org) format, which is written for AI assistants:

| File | What it holds | Use it when |
|------|---------------|-------------|
| [`llms.txt`](https://kernel.yaala.ai/llms.txt) | A summary of OAK and a link to every docs page, with one line on each | The assistant can open links: it reads the index and fetches the pages it needs |
| [`llms-full.txt`](https://kernel.yaala.ai/llms-full.txt) | Every docs page in one file | The assistant cannot browse, or you want the whole docs in one upload |

Paste the address into a chat, or add it as a docs source where your tool supports that:

```text
https://kernel.yaala.ai/llms.txt
```

`llms-full.txt` is large (over 1 MB), more than many assistants can read in one message, so upload it as a file or give it to a tool that indexes documents. Both files describe the latest release and are rebuilt with the site.

## Available User Skills

These skills are bundled with the `agentkernel` PyPI package and help you build agent projects:

### ak-init

Interactively scaffold a new OAK project. Covers all supported frameworks (OpenAI Agents SDK, CrewAI, LangGraph, Google ADK, Smolagents, Pydantic AI, Claude Agent SDK) and all deployment modes (CLI, REST API, AWS Lambda, Azure Functions, containerized).

**Example prompts:**
- *"Create a new agent project using CrewAI for AWS Lambda"*
- *"Scaffold a LangGraph project with REST API"*

### ak-build

Add tools, agents, and handoffs to an existing project. The workhorse skill for iterative development: it reads your project's framework, existing agents, and config, then generates context-aware code for new tools, agents, and routing.

**Example prompts:**
- *"Add a weather lookup tool to my agent"*
- *"Add a support agent and wire it into the triage handoffs"*
- *"Add a new tool that accesses session state"*

### ak-add-integration

Add messaging platform integrations to an existing project. Covers Slack, WhatsApp, Messenger, Instagram, Telegram, Teams, and Gmail with complete configuration and setup instructions.

**Example prompts:**
- *"Add Slack integration to my agent"*
- *"Set up WhatsApp and Telegram for my project"*

### ak-cloud-deploy

Deploy your agent to AWS, Azure, GCP, or any Kubernetes cluster. Generates complete Terraform configurations for six cloud deployment modes, plus Helm-chart deployments to on-prem/baremetal/EKS Kubernetes (the `ak-deployment/ak-k8s` chart: io-handler + agent-runner Deployments over NATS/Kafka/SQS, optional WebSocket gateway tier, KEDA queue-depth autoscaling). Terraform modes: AWS Serverless (Lambda), AWS Containerized (ECS Fargate), Azure Serverless (Functions), Azure Containerized (Container Apps), GCP Serverless (Cloud Run scale-to-zero), and GCP Containerized (Cloud Run always-on). AWS serverless templates also cover `rest`, `rest_polling`, `websocket`, `websocket_streaming`, queue/scalable mode, an API Gateway authorizer (`APIGatewayAuthorizer`, one line) that authenticates through the `identity` block in `config.yaml`, and external artifact sources (`lambda_package_s3` for S3 ZIP, `ecr_image_uri` for pre-built ECR images). AWS containerized supports `ecr_image_uri` for pre-built ECR images alongside local Docker builds, plus a scalable SQS queue mode (`queue_mode = true`) that splits the deployment into a REST/IO ECS service (`IOHandler`, or `AWSWebsocketAPI` in WebSocket mode) and a separate Agent Runner ECS service (`AgentRunner`) with REST and websocket execution modes and DynamoDB-backed response storage.

**Example prompts:**
- *"Deploy my agent to AWS Lambda"*
- *"Set up Azure Container Apps deployment"*
- *"Deploy my agent to GCP Cloud Run"*
- *"Deploy my agent to our on-prem Kubernetes cluster"*

### ak-add-capabilities

Add advanced capabilities: guardrails (OpenAI Moderation, AWS Bedrock, CloudWatch), tracing (Langfuse, OpenLLMetry, Logfire), session persistence (Redis, DynamoDB, Cosmos DB, Firestore), knowledge base tools (ChromaDB, Neo4j, Starburst, Open Knowledge Format bundles, and custom adapters), MCP server, A2A server, AG-UI server, custom hooks, multimodal support, conversation thread support (in-memory, Redis, Valkey, DynamoDB, Firestore, Cosmos DB), sandbox code execution (per-profile language and package-install permissions), scheduling (deferred/recurring chat execution, agent-facing scheduling tools), identity and authentication (one configured identity provider: `oidc` for Auth0, Keycloak or Okta, `cognito`, `entra`, `firebase`, `static`, or your own, plus an optional role mapper), access control (an `authorization` block that grants callers a level on agents, with the grants in configuration or in Casbin, OpenFGA or an AuthZEN decision point), credentials for downstream calls (a tool calling another service as the caller, through OAuth 2.0 token exchange), and human-in-the-loop (pausing a run for a person's approval or answer, and resuming from their decision).

**Example prompts:**
- *"Add OpenAI guardrails to my agent"*
- *"Add Auth0 authentication to my agent"*
- *"Set up Redis session persistence"*
- *"Enable Langfuse tracing"*

### ak-test

Set up testing and debug common issues. Covers test modes (score, llm, fallback), pluggable `AKEvaluator` backends (built-in DeepEval, or bring-your-own), CLI and API test patterns, and 8 common debugging scenarios with solutions.

**Example prompts:**
- *"Set up automated testing for my agent"*
- *"My agent session isn't persisting across requests"*

## Developer Skills: Accelerating Contributions with AI

OAK doesn't just expose its capabilities as skills for users; it also exposes its internals as skills for contributors. The `.agents/skills/` folder at the repository root contains thirty-one developer skills that teach coding assistants how to work on the OAK codebase itself.

When a contributor opens the repository in a coding assistant (Copilot, Claude Code, Cursor, etc.), these skills are automatically discovered. The assistant immediately understands the architecture, adapter patterns, testing conventions, and code quality standards, eliminating the onboarding curve for new contributors.

| Skill | What It Teaches Your Coding Assistant |
|---|---|
| `ak-dev-architecture` | Core abstractions (`Session`, `Agent`, `Runner`, `Module`, `Runtime`, `AgentService`, `ChatService`), design principles, the house patterns every new feature follows (pluggable by default, reuse of existing configuration over new knobs, classes over script-style functions), adapter pattern, messaging integrations (the `integration/adapter` seam: `InboundAdapter`/`OutboundAdapter`, `WebhookRESTRequestHandler`, `PollerRunner`), execution flow, the unified queue execution pipeline (`agentkernel.pipeline`: `QueueMessage`/`QueueTransport`/`ConsumerLoop`, the `in_memory` transport, `RequestProducer`, `AgentRunner`/`ResponseHandler`/`RequestHandler`/`IOHandler`, the `RESTAPI.run` delegation rule, and the relocation shims), and the AWS ECS containerized deployment on the shared pipeline classes (`IOHandler`, `AgentRunner`, `AWSWebsocketAPI`, `AWSWebSocketHandler`, `ECSSQSConsumer`, `RawQueueConsumer`, `ThreadRunner`), everything needed to understand the codebase |
| `ak-dev-new-framework-integration` | Step-by-step guide to add a new agent framework adapter (beyond OpenAI, CrewAI, LangGraph, Google ADK, Smolagents, Pydantic AI, Claude Agent SDK): subclass creation, dependency wiring, exports, tests |
| `ak-dev-new-messaging-integration` | How to add a new messaging platform integration (beyond Slack, WhatsApp, Messenger, Instagram, Telegram, Teams, Gmail): writing the `InboundAdapter`/`OutboundAdapter` pair, hosting it (`WebhookRESTRequestHandler` or `PollerRunner`), webhook verification, attachments, configuration, and examples |
| `ak-dev-new-knowledgebase-integration` | How to add a new knowledge base backend (beyond ChromaDB, Neo4j, Starburst, Open Knowledge Format): declare capabilities, implement the matching `KnowledgeBase` operations, reuse `DocumentStore` for document-shaped backends, wire dependencies, add contract tests/docs/examples |
| `ak-dev-new-guardrail-provider` | How to add a new content safety provider (beyond OpenAI, Bedrock, Walled AI): input/output guardrails, factory registration, configuration |
| `ak-dev-new-tracing-provider` | How to add a new observability backend (beyond Langfuse, OpenLLMetry, Logfire, CloudWatch): `BaseTrace` interface, traced runners (and traced realtime runners for voice calls), factory wiring |
| `ak-dev-new-multimodal-storage` | How to add a new multimodal attachment storage backend (beyond in-memory, Redis, DynamoDB): storage interface, config wiring, tests, and docs |
| `ak-dev-new-sandbox-provider` | How to add a new sandbox code-execution backend (beyond `local_subprocess`, `docker`, `kubernetes`, `e2b`, `daytona`, `ec2_ssm`, `boxd`): implement the `Sandbox`/`SandboxProvider` ABCs, declare capabilities honestly (including `install_packages` and language support), factory registration, config block, contract tests |
| `ak-dev-new-queue-transport` | How to add a new queue transport to the execution pipeline (beyond `in_memory`, SQS, Kafka, NATS JetStream, Google Cloud Pub/Sub, Azure Service Bus): the queue-semantics contract, `QueueTransport`/`TransportConsumer` implementation, factory registration, config and extras, the `QueueTransportContract` suite (fake and live-broker), the transport example, and Helm chart wiring |
| `ak-dev-new-evaluator-provider` | How to add a new built-in test evaluator provider (beyond DeepEval, Opik and JEV): implement `AKEvaluator`'s `evaluate_by_score`/`evaluate_by_llm`, factory registration, optional dependency extras, tests |
| `ak-dev-new-secret-provider` | How to add a new built-in secret provider (beyond `env`, `aws_ssm` and `kubernetes`): the `SecretProvider` contract (provider owns addressing, `None` on miss, `SecretError` on failure, no caching), factory registration behind `require_extra`, config reuse of `secret.prefix`, the `SecretProviderContract` suite, and Terraform grant wiring |
| `ak-dev-new-llm-gateway` | How to add a new built-in LLM gateway to cost management (beyond `litellm` and `agentgateway`): when a dotted-path `LLMGateway` subclass is enough, verifying the gateway first, the `LLMGateway` contract (declared capabilities, an idempotent `create_user_key`, `error_from` returning the gateway's own refusal, one usage page per call), factory registration behind `require_extra("cost")`, the `LLMGatewayContract` suite over a mock and against the real gateway, and the example, docs and changelog |
| `ak-dev-new-identity-provider` | How to add a new identity provider (beyond `oidc`, `cognito`, `entra`, `firebase` and `static`; Auth0, Keycloak and Okta are `oidc` configurations): the `IdentityProvider` contract (`authenticate` raising `AuthenticationError`, `security_scheme`, never writing `roles`), the config sub-block, factory registration behind `require_extra("auth")`, the dotted-path bring-your-own route, the role mapper, the `IdentityProviderContract`/`RoleMapperContract` suites, and docs, skills and example expectations |
| `ak-dev-new-authorizer` | How to add a new built-in authorizer (beyond `static`, `casbin`, `openfga` and `authzen`; a policy held elsewhere is a dotted-path `Authorizer` first, and `cedar` is the one reserved name): the `Authorizer` contract (`agent_level`, `check_tool`, the list forms, `validate`), the `EngineAuthorizer` base a policy engine's adapter extends (one question, asked in the names a `mapping` gives), what the access gate does with a missing level (404 or 403 by visibility), the config section, replacing a reserved name with a factory branch, the `AuthorizerContract` and `EngineToolContract` test suites, and docs |
| `ak-dev-bench-architecture` | Map of the `ak-bench` benchmark harness (`benchmark/`): how a run flows, where each piece lives, the extension seams, the rules every harness change follows, and the end-to-end workflow that picks the step-by-step skill below |
| `ak-dev-bench-new-fetcher` | How to add a fetcher to `ak-bench` (worker counts, CPU/memory, queue depth, TRACE lines or cost from a platform): `fetch()` only, timestamps and tiers, thread safety, config, host binding, cloud-free tests |
| `ak-dev-bench-new-host` | How to add a host to `ak-bench` (a platform the benchmarked app is deployed to and measured on): the host bundle and its fetcher schedules, `HostRegistry` entry, deployment folder, host settings, tests |
| `ak-dev-bench-new-client-driver` | How to add a `ClientDriver` to `ak-bench` for another execution mode or message type (WebSocket streaming, REST async, SSE): the driver contract, reply matching, trace stages, factory registration, tests against a mock server |
| `ak-dev-bench-change-harness` | How to add a feature to the shared `ak-bench` code (new measured data, CSV column, graph, config key, CLI command, step-flow change, benchmarked-app change) while keeping existing results and configs working |
| `ak-dev-sync-skills-from-branch` | How to inspect branch commits plus uncommitted changes, then add/update/remove developer and user skills so the skill trees stay aligned with the implemented capability set |
| `ak-dev-sync-docs-from-branch` | How to inspect branch commits plus uncommitted changes, then update root docs, package docs, website docs, deployment READMEs, and example READMEs so documentation matches the implemented behavior |
| `ak-dev-sync-changelog-from-branch` | How to decide whether a branch changes anything users of OAK would notice, then add `changelog.d/<issue>.<type>.md` fragments written for users (never an edit to `CHANGELOG.md`) and check them the way the Changelog Check workflow and the release will |
| `ak-dev-sync-skills-and-docs-from-commit` | How to process a specific commit hash (typically merged to develop), update dev/user skills and documentation based on that commit delta, and support automation PR flows with loop prevention |
| `ak-dev-sdlc` | The development flow from a GitHub issue to a merged pull request: which stage an issue is in and which skill runs next, plus the rules every stage shares (issue gate, review stops, definition of done, develop sync, consistency, writing rules, handover block) |
| `ak-dev-create-issue` | How to capture the requirements for a change and create or complete its GitHub issue in the standard structure: summary, problem, numbered requirements, design and technical requirements, and a checkable definition of done |
| `ak-dev-write-spec` | How to spec a planned change under `docs/specs/<issue-number>-<short-title>/` from its issue, in three ordered stages: a design spec (`design.md`) with the design decisions and the definition of done, an implementation spec (`spec.md`) written for the agent that implements it, and an iteration-by-iteration plan (`plan.md`) with a progress list, plus an optional `research/` subfolder for the investigation the design cites |
| `ak-dev-implement-issue` | How to implement an issue on its branch: follow the plan iteration by iteration (or the issue's requirements when no spec set is needed), verify each iteration, then run the docs, skills and changelog syncs |
| `ak-dev-raise-pr` | How to raise the pull request for a finished branch: merge `develop` and re-check the work, verify every definition-of-done item with evidence, bring the issue and the spec documents in line with what was built, then push and open the PR with a complete description |
| `ak-dev-review-pr` | Given a PR number or URL, fetch it and its linked issue with the GitHub CLI, review the delta against the issue's requirements and definition of done, the spec documents, and the architecture, code-quality, testing and security rules, check that issue, PR description, docs and code agree, and post a single batched review with short, plainly worded inline comments |
| `ak-dev-testing-conventions` | Pytest patterns, async testing, mocking external services, pluggable `AKEvaluator` test backends, CI/CD test workflows |
| `ak-dev-code-quality` | Formatting with `black`/`isort`, ruff typing rules, Python style rules (classes over script-style functions, configuration-field rules), commit conventions, PR checklist, review workflow |

### How Contributors Benefit

A first-time contributor doesn't need to spend hours reading source code to understand how OAK is structured. They simply ask their coding assistant:

- *"Add support for a new agent framework called X"* → The assistant reads `ak-dev-new-framework-integration` and generates the complete adapter module with correct subclasses, exports, and tests.
- *"Add a new tracing provider for Datadog"* → The assistant reads `ak-dev-new-tracing-provider` and implements the `BaseTrace` interface, creates traced runners, and wires the factory.
- *"Add Microsoft Teams integration"* → The assistant reads `ak-dev-new-messaging-integration` and scaffolds the handler, webhook routes, config, and example.
- *"Add a new sandbox provider for X"* → The assistant reads `ak-dev-new-sandbox-provider` and implements the `Sandbox`/`SandboxProvider` ABCs, declares capabilities honestly, and wires the factory, config, and contract tests.
- *"Add a RabbitMQ transport for queue mode"* → The assistant reads `ak-dev-new-queue-transport` and implements the `QueueTransport`/`TransportConsumer` ABCs against the queue-semantics contract, wires the factory, config, and extras, and runs the `QueueTransportContract` suite against a fake and a live broker.
- *"Take issue #123 to a pull request"* → The assistant loads `ak-dev-sdlc`, finds the stage the issue is in, and runs the next skill: spec, implementation, then the pull request.

The skills carry the same architectural knowledge the core team has: patterns, conventions, where things go, how components interact. Contributors ship features faster because their coding assistant already understands the codebase.

## Example Workflow

1. **Install skills** into your project:
   ```bash
   ak skill install
   ```

2. **Open your project** in VS Code (with Copilot), Claude Code, or Codex

3. **Ask in natural language**, for example:
   - *"Scaffold a new agent project using CrewAI for AWS Lambda"*
   - *"Add Slack and WhatsApp integrations"*
   - *"Deploy to Azure Container Apps"*
   - *"Add Langfuse tracing and Redis session store"*

4. The coding agent reads the relevant skill and **generates all the code**, configuration, and infrastructure files for you.

## Real-World Use Cases

The [`use-cases/`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases) directory in the repository contains complete agent projects built using this exact workflow. Each project starts from a `SPEC.md` describing the agent's purpose, and the coding assistant uses the OAK skills to generate all code, configuration, and deployment files.

**Example: Waste Sorting Assistant**

The [`waste-sorting-assistant`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases/waste-sorting-assistant) is a domain-specific agent that recommends waste disposal categories based on item material and local recycling rules. It demonstrates:
- OpenAI Agents SDK agent with custom tools
- OAK session memory for region-specific rules
- AWS Lambda deployment with DynamoDB-backed session persistence

**Example: Mathru — Maternal Health Companion**

The [`mathru-phm-companion`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases/mathru-phm-companion) is a WhatsApp agent that helps expectant mothers track clinic schedules and report symptoms, and helps their assigned Public Health Midwife triage escalations. It demonstrates:
- Multi-agent handoffs via the OpenAI Agents module, with role-based routing
- WhatsApp integration as the sole user interface, with session memory keyed on the sender's phone number
- Input/output guardrails for content safety
- A SQLite-backed store for registrations and escalations

See [`use-cases/README.md`](https://github.com/yaalalabs/agent-kernel/tree/develop/use-cases/README.md) for the full workflow to build your own agent from a spec file.

## Compatibility

Agent Skills work with any coding agent that supports the [Agent Skills Open Standard](https://agentskills.io), including:

- **GitHub Copilot** (VS Code, JetBrains)
- **Claude Code**
- **OpenAI Codex**
- **Cursor**
- **Windsurf**

Skills are discovered automatically when placed in `.agents/skills/` in your project root.
