from typing import Any

from agentkernel.api import RESTAPI
from agentkernel.core import ToolContext
from agentkernel.gcp import CloudRun, CloudRunAgentRunner
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agents import Agent, ModelSettings
from fastapi import APIRouter, Request
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this run acts as: the Firebase user whose id token the identity provider validated."""
    principal = ToolContext.get().principal
    return f"subject={principal.subject}; provider={principal.provider}; email={principal.claims.get('email', 'none')}"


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

router = APIRouter()


@router.get("/whoami")
def whoami_route(request: Request) -> dict[str, Any]:
    """The caller, as the firebase provider authenticated it; served under the custom router prefix, /custom/whoami."""
    principal = request.state.principal
    return {
        "subject": principal.subject,
        "provider": principal.provider,
        "namespace": principal.namespace,
        "email": principal.claims.get("email"),
        "sign_in_provider": (principal.claims.get("firebase") or {}).get("sign_in_provider"),
    }


RESTAPI.add(router)


def main() -> None:
    """The edge: authenticates each request, publishes chat requests to Pub/Sub, and answers with the reply."""
    CloudRun.run()


def runner() -> None:
    """The agent runner: serves the requests Pub/Sub pushes, each with the principal the edge authenticated."""
    CloudRunAgentRunner.run()
