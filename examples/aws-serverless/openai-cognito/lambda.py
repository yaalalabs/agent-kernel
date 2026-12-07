from typing import Any

from agentkernel.aws import Lambda
from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.secret import SecretManager
from agents import Agent, set_default_openai_key

# OPENAI_API_KEY from the environment when set, else from SSM (/ak/<prefix>/openai_api_key). The value is
# handed to the SDK in memory; it is never written back to os.environ.
set_default_openai_key(SecretManager.current().get("OPENAI_API_KEY"))


def whoami() -> str:
    """Report who this run acts as: the Cognito user whose access token the authorizer validated."""
    principal = ToolContext.get().principal
    return (
        f"subject={principal.subject}; provider={principal.provider}; "
        f"groups={','.join(sorted(principal.groups)) or 'none'}; username={principal.claims.get('username', 'none')}"
    )


assistant = Agent(
    name="assistant",
    instructions=(
        "You report facts about the current caller. For every question call the whoami tool "
        "and repeat its answer verbatim on a single line. Never guess."
    ),
    tools=OpenAIToolBuilder.bind([whoami]),
    model="openai/gpt-4.1-mini",
)

OpenAIModule([assistant])


@Lambda.register("/whoami", method="GET")
def whoami_route(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """The caller, as the authorizer Lambda established it from the Cognito access token."""
    principal = Lambda.principal(event)
    return {
        "subject": principal.subject,
        "provider": principal.provider,
        "namespace": principal.namespace,
        "groups": sorted(principal.groups),
        "username": principal.claims.get("username"),
        "client_id": principal.claims.get("client_id"),
    }


handler = Lambda.handler
