"""The agent, shared by both Container Apps.

The agent runner (app_agent_runner.py) executes it. The edge (app.py) registers it too, so its agent list,
request checks and authorization policy see the same name. Named app_agents rather than agents so it does not
shadow the openai-agents ``agents`` package it imports.
"""

from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIToolBuilder
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this run acts as: the caller whose Entra ID access token the identity provider validated."""
    principal = ToolContext.get().principal
    return (
        f"subject={principal.subject}; provider={principal.provider}; "
        f"tenant={principal.claims.get('tid', 'none')}; client={principal.claims.get('azp', 'none')}"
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
