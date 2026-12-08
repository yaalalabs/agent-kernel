from agentkernel.cli import CLI
from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this session acts as: the caller the identity provider authenticated."""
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

OpenAIModule([assistant])

if __name__ == "__main__":
    # The CLI takes the credential from --token or, better, from AK_CLI_TOKEN (which keeps it out of
    # `ps` and the shell history). It is authenticated once, before the first prompt, through the
    # `identity` block in config.yaml, and every prompt of the session then runs as that principal.
    CLI.main()
