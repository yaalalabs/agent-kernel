---
name: ak-init
description: >
  Scaffold a new Open Agent Kernel project from scratch. This skill guides you through
  choosing an agent framework, defining tools, selecting a deployment target, and
  generating a complete project with all necessary files. Designed for users who
  want to build a new AI agent using the OAK library.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: user
---

# Scaffold an Open Agent Kernel Project

Use this skill to create a new AI agent project powered by Open Agent Kernel (OAK).

## Instructions for the Agent

When the user wants to create a new agent project, follow this interactive workflow:

### Step 1: Gather Requirements

Ask the user the following questions (adapt based on context):

1. **Agent framework**: Which agent framework would you like to use?
   - **OpenAI Agents SDK** (recommended for most use cases — best tool support, handoffs between agents)
   - **CrewAI** (multi-agent collaboration with roles and tasks)
   - **LangGraph** (complex workflow graphs with state management)
   - **Google ADK** (Google's Agent Development Kit)
   - **Smolagents** (lightweight agent framework with managed-agent routing)
   - **Pydantic AI** (provider-agnostic — native OpenAI/Anthropic/Google/Bedrock/… support with `FallbackModel` failover)
   - **Microsoft Agent Framework** (Microsoft's unified successor to AutoGen and Semantic Kernel — works with any MAF chat client: OpenAI, Azure OpenAI, Anthropic, …)
   - **Claude Agent SDK** (Anthropic's Claude Code harness — built-in file/shell/web tools, subagents; Claude models only, needs `ANTHROPIC_API_KEY` or Bedrock/Vertex; heavier: one CLI process per run)

2. **Agent purpose**: What should your agent(s) do? (e.g., "customer support bot", "code review assistant", "data analysis agent")

3. **Tools**: Does your agent need any custom tools? (e.g., "fetch weather data", "query a database", "search the web")

4. **Multi-agent**: Do you need multiple specialized agents with a triage/routing agent?

5. **Deployment mode**: How will you run the agent?
   - **CLI** (interactive terminal — great for development and testing)
   - **REST API** (FastAPI server — for web apps, webhooks, integrations)
   - **AWS Lambda** (serverless on AWS)
   - **AWS ECS/Fargate** (containerized on AWS)
   - **Azure Functions** (serverless on Azure)
   - **Azure Container Apps** (containerized on Azure)
   - **GCP Cloud Run Serverless** (scale-to-zero on GCP)
   - **GCP Cloud Run Containerized** (always-on on GCP)
   - **Docker** (generic container, runs anywhere)

6. **Session persistence**: How should conversation state be stored?
   - **In-memory** (default, no persistence — fine for CLI and development)
   - **Redis** (recommended for production — works with all deployment targets)
   - **DynamoDB** (AWS-native, recommended for AWS serverless)
   - **Cosmos DB** (Azure-native, recommended for Azure serverless)
   - **Firestore** (GCP-native, recommended for GCP Cloud Run)

### Step 2: Generate the Project

Based on the answers, generate the following project structure:

```
<project-name>/
├── pyproject.toml         # Dependencies and project metadata
├── build.sh               # Build script
├── config.yaml            # Agent Kernel configuration
├── <main-file>.py         # Agent definition (demo.py or app.py; AWS Lambda splits it into three lambda_*.py files)
├── tool.py                # Custom tool functions (if needed)
├── <main-file>_test.py    # Test file
├── README.md              # Project documentation
└── deploy/                # Deployment files (if cloud deployment selected)
    ├── main.tf
    ├── variables.tf
    ├── outputs.tf
    ├── terraform.tfvars
    ├── deploy.sh
    ├── Dockerfile          # For containerized deployments
    └── backend.tf
```

### Step 3: Generate File Contents

#### pyproject.toml

```toml
[project]
name = "<project-name>"
version = "0.1.0"
description = "<description>"
readme = "README.md"
requires-python = ">=3.12"
dependencies = [
    "agentkernel[<extras>]>=0.10.2",
]

[dependency-groups]
dev = [
    "agentkernel[test]>=0.10.2",
    "black>=23.0.0",
    "isort>=5.0.0",
    "mypy>=1.0.0",
]

[tool.uv]
package = false

[tool.isort]
profile = "black"
line_length = 120

[tool.black]
line-length = 120
target-version = ["py312"]
```

**Extras selection**:
- CLI mode: `agentkernel[cli,<framework>]`
- API mode: `agentkernel[<framework>,api]`
- Smolagents framework extra: `smolagents`
- Pydantic AI framework extra: `pydanticai` (installs the provider-agnostic `pydantic-ai-slim` core only — also add a provider, e.g. `pydantic-ai-slim[openai]`)
- Microsoft Agent Framework extra: `maf` (installs the provider-agnostic `agent-framework-core` only — also add a provider package, e.g. `agent-framework-openai`)
- Claude Agent SDK framework extra: `claude` (bundles the Claude Code CLI; no Node.js needed)
- With messaging: add `slack`, `whatsapp`, etc.
- With session store: add `redis`, `aws` (for DynamoDB), `azure` (for Cosmos DB)
- With tracing: add `langfuse`, `openllmetry`, `logfire`, or `cloudwatch`

#### Agent definition file

**For OpenAI framework (CLI mode)**:

```python
from agentkernel.cli import CLI
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agents import Agent

# Import custom tools if needed
# from tool import my_tool

# Define specialized agents
<agent_name> = Agent(
    name="<name>",
    instructions="<instructions for this agent>",
    # tools=OpenAIToolBuilder.bind([my_tool]),  # if tools needed
)

# Define triage agent (if multi-agent)
triage_agent = Agent(
    name="triage",
    instructions="You determine which agent to use based on the user's question.",
    handoffs=[<agent_name>],
)

# Register with Agent Kernel
OpenAIModule([triage_agent, <agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For OpenAI framework (API mode)**:

```python
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agents import Agent

<agent_name> = Agent(
    name="<name>",
    instructions="<instructions>",
)

OpenAIModule([<agent_name>])

if __name__ == "__main__":
    # No execution.queues block: the whole pipeline runs in this one process on the in-memory queue
    RESTGateway.run()
```

**For OpenAI framework (AWS Lambda)**: three Lambdas behind SQS. Only the agent runner loads the agents.

```python
# lambda_request_handler.py: accepts the request and puts it on the input queue
from agentkernel.aws import Lambda

handler = Lambda.handler
```

```python
# lambda_agent_runner.py: runs the agent for each queued request
from agentkernel.aws import ServerlessAgentRunner
from agentkernel.openai import OpenAIModule
from agents import Agent

<agent_name> = Agent(
    name="<name>",
    instructions="<instructions>",
)

OpenAIModule([<agent_name>])

handler = ServerlessAgentRunner.handle
```

```python
# lambda_response_handler.py: stores each reply for the request handler to return
from agentkernel.aws import ResponseHandler

handler = ResponseHandler.handle
```

Add the queue and the response store to `config.yaml` (Terraform injects the queue URLs; see `ak-cloud-deploy`):

```yaml
execution:
  mode: rest_sync
  queues:
    type: sqs
  response_store:
    type: dynamodb   # or redis / valkey
```

**For LangGraph framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.langgraph import LangGraphModule
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

model = ChatOpenAI(model="gpt-4o-mini", temperature=0.0)

<agent_name> = create_react_agent(
    name="<name>",
    tools=[],
    model=model,
    prompt="<instructions>",
)

LangGraphModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For CrewAI framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.crewai import CrewAIModule
from crewai import Agent

<agent_name> = Agent(
    role="<role>",     # role= is the agent identifier in Agent Kernel
    goal="<goal>",
    backstory="<backstory>",
    verbose=False,
)

# Pass agents directly — Agent Kernel builds the Crew and Task internally per run
CrewAIModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For Google ADK framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.adk import GoogleADKModule
from google.adk.agents import Agent

<agent_name> = Agent(
    name="<name>",
    model="gemini-2.0-flash",
    instruction="<instructions>",
)

GoogleADKModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For Smolagents framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.smolagents import SmolagentsModule, SmolagentsToolBuilder
from smolagents import LiteLLMModel, ToolCallingAgent

model = LiteLLMModel(model_id="openai/gpt-4o")

<agent_name> = ToolCallingAgent(
    tools=SmolagentsToolBuilder.bind([]),
    model=model,
    name="<name>",
    description="<instructions>",
)

SmolagentsModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For Pydantic AI framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.pydanticai import PydanticAIModule, PydanticAIToolBuilder
from pydantic_ai import Agent

# Provider-agnostic: swap the model string for "anthropic:...", "google-gla:...", etc.
# (install the matching provider extra, e.g. pydantic-ai-slim[anthropic]).
<agent_name> = Agent(
    model="openai:gpt-4o-mini",
    name="<name>",                # required — AK registers agents by name eagerly
    description="<short description>",  # set it: the default for the agent's catalog entry, A2A card and MCP tool text
    instructions="<instructions>",
    tools=PydanticAIToolBuilder.bind([]),
)

PydanticAIModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For Microsoft Agent Framework**:

```python
from agent_framework import Agent
from agent_framework.openai import OpenAIChatClient
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.maf import MAFModule, MAFToolBuilder

# Swap the client for any other MAF provider (install its package, e.g. agent-framework-anthropic).
<agent_name> = Agent(
    OpenAIChatClient(model="gpt-6-luna"),
    name="<name>",                # required — AK registers agents by name immediately
    description="<short description>",  # set it: the default for the agent's catalog entry, A2A card and MCP tool text
    instructions="<instructions>",
    tools=MAFToolBuilder.bind([]),
)

MAFModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

**For Claude Agent SDK framework**:

```python
from agentkernel.cli import CLI  # or RESTGateway (agentkernel.pipeline)
from agentkernel.claude import ClaudeAgentSpec, ClaudeModule, ClaudeToolBuilder
from claude_agent_sdk import ClaudeAgentOptions

# The SDK has no named agent object: ClaudeAgentSpec adds the name, description and tools,
# and passes ClaudeAgentOptions through unchanged. Claude models only (ANTHROPIC_API_KEY or Bedrock/Vertex).
<agent_name> = ClaudeAgentSpec(
    name="<name>",
    description="<short description>",
    options=ClaudeAgentOptions(
        model="sonnet",
        system_prompt="<instructions>",
        tools=[],                   # no built-in Claude Code tools (Bash, file edits, ...) on the server
        setting_sources=[],         # ignore ~/.claude settings and CLAUDE.md
        permission_mode="dontAsk",  # deny any tool call that is not explicitly approved
        verbatim_prompts=True,      # no @path file expansion or slash commands from request text
    ),
    tools=ClaudeToolBuilder.bind([]),
)

ClaudeModule([<agent_name>])

if __name__ == "__main__":
    CLI.main()
```

> **Gotcha (Claude Agent SDK):** Keep `tools=[]`, `setting_sources=[]` and an explicit `permission_mode` for any server deployment: the SDK's defaults give the model Bash and file tools on the host. Each run starts a Claude Code CLI process (~0.5 s, a few hundred MB), so deploy as a container (Lambda needs a container image with raised memory and timeout).

#### Custom tools (tool.py)

```python
from agentkernel.core import ToolContext


def <tool_name>(<params>) -> str:
    """<Tool description — this becomes the tool's description for the LLM>"""
    # Access session context if needed:
    # context = ToolContext.get()
    # session = context.session

    # Tool implementation
    return "<result>"
```

For OpenAI framework, bind tools using: `tools=OpenAIToolBuilder.bind([<tool_name>])`
For other frameworks, use their native tool binding mechanism.

#### config.yaml

```yaml
# Session configuration (if not in-memory)
session:
  type: redis          # redis | dynamodb | cosmosdb
  cache: 256           # LRU cache size (optional)
  redis:
    prefix: "ak:<project>:"
    url: "redis://localhost:6379"

# Tracing (optional)
# trace:
#   enabled: true
#   type: langfuse     # langfuse | openllmetry | logfire | cloudwatch
```

#### test-config.yaml

Test harness configuration is **not** part of `config.yaml` — it lives in its own file, loaded
only when tests run (a `test:` section left in `config.yaml` is ignored):

```yaml
mode: score          # score | llm | fallback (default: fallback)
```

#### build.sh

```bash
#!/bin/bash
uv venv && uv sync
```

#### Test file

```python
import pytest
import pytest_asyncio
from agentkernel.test import Test

pytestmark = pytest.mark.asyncio(loop_scope="session")

@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def test_client():
    test = Test("<main-file>.py")
    await test.start()
    try:
        yield test
    finally:
        await test.stop()

@pytest.mark.order(1)
async def test_basic_response(test_client):
    await test_client.send("<sample question>")
    await test_client.expect(["<expected answer pattern>"])
```

### Step 4: Provide Setup Instructions

After generating the project, tell the user:

1. Set the required API key as environment variable:
   - OpenAI: `export OPENAI_API_KEY=sk-...`
   - Google: `export GOOGLE_API_KEY=...`
2. Run `chmod +x build.sh && ./build.sh` to set up the environment
3. Activate: `source .venv/bin/activate`
4. Run: `python <main-file>.py`
5. For tests: `uv run pytest`

---

### What to Do Next

Your project is scaffolded and running. Here's the natural progression:

- **Add tools & agents** → Use the `ak-build` skill to add new tools, specialist agents, and handoffs to your project. This is the skill you'll use most often as you iterate.
- **Add guardrails or tracing** → Use the `ak-add-capabilities` skill to add input/output guardrails, observability tracing, session persistence, MCP, A2A, hooks, or multimodal support.
- **Connect a messaging platform** → Use the `ak-add-integration` skill to add Slack, WhatsApp, Telegram, or other messaging channels.
- **Deploy to cloud** → Use the `ak-cloud-deploy` skill to deploy to AWS or Azure with Terraform.
- **Set up testing** → Use the `ak-test` skill to configure test modes and write agent tests.
