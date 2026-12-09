from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this run acts as: the caller the identity provider authenticated."""
    principal = ToolContext.get().principal
    return (
        f"subject={principal.subject}; kind={principal.kind}; provider={principal.provider}; "
        f"namespace={principal.namespace or 'none'}; groups={','.join(principal.groups) or 'none'}"
    )


assistant = Agent(
    name="assistant",
    instructions=(
        "You report facts about the current caller. For every question call the whoami tool "
        "and repeat its answer verbatim on a single line. Never guess."
    ),
    tools=OpenAIToolBuilder.bind([whoami]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

# The description is what the agent's A2A card and its MCP tool publish. Which protocols the agent is
# served on is set in config.yaml (registry.agents.assistant.surfaces).
OpenAIModule([assistant]).describe(
    assistant, description="Reports who is calling: the principal the identity provider authenticated."
)

if __name__ == "__main__":
    # One process serves REST, A2A (/a2a/assistant) and MCP (/mcp). The `identity` block in
    # config.yaml authenticates all three: the same bearer token, the same principal in the tool.
    RESTGateway.run()
