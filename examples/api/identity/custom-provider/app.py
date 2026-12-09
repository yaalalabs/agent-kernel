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
        f"namespace={principal.namespace or 'none'}; roles={','.join(principal.roles) or 'none'}; "
        f"key_id={principal.claims.get('key_id', 'none')}; tier={principal.claims.get('tier', 'none')}"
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

OpenAIModule([assistant])

if __name__ == "__main__":
    # Nothing here mentions API keys. The `identity` block in config.yaml names provider.ApiKeyProvider,
    # and every route authenticates through it.
    RESTGateway.run()
