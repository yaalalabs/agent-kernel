from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this run acts as: the caller whose token the identity provider validated."""
    principal = ToolContext.get().principal
    return (
        f"subject={principal.subject}; provider={principal.provider}; namespace={principal.namespace or 'none'}; "
        f"groups={','.join(sorted(principal.groups)) or 'none'}; roles={','.join(principal.roles) or 'none'}; "
        f"username={principal.claims.get('preferred_username', 'none')}; email={principal.claims.get('email', 'none')}"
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
    # Nothing here names an issuer or validates a token. The `identity` block in config.yaml does:
    # the same app runs against Keycloak (config.yaml), Auth0 (config.auth0.yaml) or Okta
    # (config.okta.yaml), chosen with AK_CONFIG_PATH_OVERRIDE.
    RESTGateway.run()
