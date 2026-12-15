---
sidebar_position: 8
---

# Multi-Framework Runtime

Open Agent Kernel (OAK) supports running agents from multiple frameworks within a single runtime environment. This allows you to leverage the unique strengths of different frameworks in one application while maintaining a unified interface for interaction.

## Overview

The multi-framework capability enables you to:

- **Mix and Match**: Use OpenAI Agents SDK for production workflows alongside CrewAI for role-based tasks
- **Unified CLI**: Interact with all agents through a single command-line interface
- **Session Flexibility**: Switch between agents from different frameworks within the same session
- **Specialized Agents**: Deploy framework-specific agents for their optimal use cases

:::info
While agents from different frameworks can run in the same runtime and be accessed in the same session, they **cannot directly communicate with each other**. Each framework maintains its own agent lifecycle and communication protocols.
:::

## Supported Framework Combinations

You can combine any of the supported frameworks:

```mermaid
graph TB
    A[Single Runtime] --> B[OpenAI Agents]
    A --> C[CrewAI Agents] 
    A --> D[LangGraph Agents]
    A --> E[Google ADK Agents]
    A --> G[Smolagents Agents]
    
    B --> F[CLI Interface]
    C --> F
    D --> F
    E --> F
    G --> F
    
    style A fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style F fill:#3F598A,stroke:#fff,stroke-width:2px,color:#fff
```

## Basic Example

Here's a complete example showing OpenAI Agents SDK and CrewAI agents running together:

```python
from agents import Agent as OpenAIAgent
from crewai import Agent as CrewAIAgent

from agentkernel.cli import CLI
from agentkernel.crewai import CrewAIModule
from agentkernel.openai import OpenAIModule

# OpenAI Agents SDK agents
general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and clear answers",
)

math_agent = OpenAIAgent(
    name="math",
    handoff_description="Specialist agent for math questions", 
    instructions="You provide help with math problems. Explain your reasoning at each step.",
)

# CrewAI agent
history_agent = CrewAIAgent(
    role="history",
    goal="Specialist agent for history questions",
    backstory="You provide assistance with history queries with important details and context.",
    verbose=False,
)

# Register agents with their respective modules
OpenAIModule([general_agent, math_agent])
CrewAIModule([history_agent])

if __name__ == "__main__":
    CLI.main()
```

## Installation

To use multiple frameworks, install OAK with the required framework extensions:

```bash
uv add "agentkernel[cli,crewai,openai]"
```

For all supported frameworks:

```bash
uv add "agentkernel[cli,crewai,openai,langgraph,adk,smolagents,pydanticai,maf,claude]"
```

## Project Structure

A typical multi-framework project structure:

```
my-multi-agent-app/
├── pyproject.toml          # Dependencies for all frameworks
├── demo.py                 # Main application entry point
├── agents/
│   ├── openai_agents.py    # OpenAI Agents SDK definitions
│   ├── crewai_agents.py    # CrewAI agent definitions
│   └── langgraph_agents.py # LangGraph workflow definitions
└── README.md
```

## Usage Patterns

### Specialized Agent Roles

Each framework excels in different scenarios:

```python
# OpenAI Agents SDK - Great for production workflows
customer_service = OpenAIAgent(
    name="customer_service",
    instructions="Handle customer inquiries professionally with access to tools.",
)

# CrewAI - Excellent for role-based collaboration  
research_agent = CrewAIAgent(
    role="researcher",
    goal="Conduct thorough research on topics",
    backstory="Expert researcher with attention to detail",
)

# LangGraph - Perfect for complex multi-step workflows
workflow_agent = create_langgraph_workflow()

OpenAIModule([customer_service])
CrewAIModule([research_agent]) 
LangGraphModule([workflow_agent])
```

## Configuration

### Dependencies

Add all required frameworks to your `pyproject.toml`:

```toml
[project]
dependencies = [
    "agentkernel[cli,crewai,openai,langgraph]>=0.8.1",
]
```

### Environment Variables

Each framework may require specific environment variables:

```bash
# For OpenAI Agents SDK
OPENAI_API_KEY=your_openai_key

# For Google ADK  
GOOGLE_APPLICATION_CREDENTIALS=path/to/credentials.json

# Framework-specific configurations
CREWAI_CONFIG_PATH=./config/crewai.yaml
```

## Best Practices

### Framework Selection

Choose frameworks based on their strengths:

| Use Case | Recommended Framework | Reason |
|----------|----------------------|---------|
| Production APIs | OpenAI Agents SDK | Robust, well-tested, OpenAI optimized |
| Role-based teams | CrewAI | Natural role definitions, collaboration focus |
| Complex workflows | LangGraph | Advanced state management, conditional logic |
| Google ecosystem | Google ADK | Native Google service integration |
| Lightweight tool-first agents | Smolagents | Fast iteration with ToolCalling and CodeAgent patterns |

### Agent Organization

```python
# Group related agents by framework
class AgentRegistry:
    def __init__(self):
        # OpenAI agents for core business logic
        self.openai_agents = [
            create_customer_service_agent(),
            create_sales_agent(),
        ]
        
        # CrewAI agents for specialized roles
        self.crewai_agents = [
            create_research_agent(),
            create_writer_agent(),
        ]
        
        # LangGraph for complex workflows
        self.langgraph_workflows = [
            create_approval_workflow(),
        ]
    
    def register_all(self):
        OpenAIModule(self.openai_agents)
        CrewAIModule(self.crewai_agents)
        LangGraphModule(self.langgraph_workflows)
```

### Error Handling

```python
try:
    OpenAIModule(openai_agents)
    print("✓ OpenAI agents registered")
except Exception as e:
    print(f"✗ Failed to register OpenAI agents: {e}")

try:
    CrewAIModule(crewai_agents)
    print("✓ CrewAI agents registered")
except Exception as e:
    print(f"✗ Failed to register CrewAI agents: {e}")
```

## Limitations

- **No Inter-Framework Communication**: Agents from different frameworks cannot directly communicate
- **Separate Memory**: Each framework maintains its own memory and session state
- **Framework Dependencies**: All required frameworks must be installed and properly configured
- **Resource Overhead**: Running multiple frameworks increases memory and processing requirements

## Per-run context/state across frameworks

The reserved [`framework_context`](../core-concepts/session.md#framework-context--per-run-state)
session key gives you one uniform way to carry a context/state dict across turns, but **how much of
it round-trips is not the same in every framework** (see the
[fidelity table](../core-concepts/runner.md#per-run-framework-context)):

- **OpenAI**, **Pydantic AI**, **Microsoft Agent Framework** and **Google ADK** round-trip **new keys** a tool adds during a run. On ADK the state is
  additionally **accumulate-only** (a key you delete comes back) and picks up anything else the
  agent writes to its state — see [Google ADK](./google-adk.md#per-run-contextstate).
- **Smolagents** and **prebuilt LangGraph** agents round-trip only keys that were **pre-seeded**
  (smolagents) or **declared as state channels** (LangGraph); other keys are silently dropped. On
  smolagents the context is also **appended to the model prompt** — see
  [Smolagents](./smolagents.md#per-run-contextstate).
- The **Claude Agent SDK** round-trips the whole dict, but only for tools bound through
  `ClaudeToolBuilder` — read and mutated via `ToolContext.get().framework_context`, which only this adapter fills, since the SDK has no
  native context slot of its own. It never reaches a Claude built-in tool or an external MCP server — see
  [Claude Agent SDK](./claude-agent-sdk.md#per-run-contextstate).
- **CrewAI** does not support it at all — a set context is ignored with a warning.

To write context **portably across all frameworks in a multi-framework app**, **pre-seed every key
you intend to write** into `framework_context` before the run, and don't rely on brand-new keys
surviving. Tools should write through their framework's native context/state mechanism — on Claude
that means `ToolContext.get().framework_context` (it is `None` on the other frameworks), not by mutating the dict read from `ToolContext.get().session`,
which the runner's write-back overwrites on every framework except CrewAI (see the
[warning in Session](../core-concepts/session.md#framework-context--per-run-state)). Where a
framework can't round-trip a value, write it from application code or from a post-hook that runs
after the runner; on CrewAI, where the runner never writes back, a direct session write from a tool
is the only option.

## Example Projects

Check out the complete working example:

- [Multi-Framework CLI Demo](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/cli/multi)

This example demonstrates OpenAI Agents SDK and CrewAI agents running together with CLI interaction.

## Next Steps

- Explore individual framework guides: [OpenAI](./openai.md), [CrewAI](./crewai.md), [LangGraph](./langgraph.md), [Google ADK](./google-adk.md), [Smolagents](./smolagents.md)
- Learn about [deployment options](../deployment/overview.md) for multi-framework applications
- See [architecture details](../architecture/overview.md) for understanding the module system