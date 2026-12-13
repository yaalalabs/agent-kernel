from typing import Any

from agentkernel.api import RESTAPI
from agentkernel.core import ToolContext
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agents import Agent, ModelSettings
from fastapi import APIRouter, Request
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

OpenAIModule([assistant])

router = APIRouter()


@router.get("/whoami")
def whoami_route(request: Request) -> dict[str, Any]:
    """The caller, as the entra provider authenticated it; served under the custom router prefix, /custom/whoami."""
    principal = request.state.principal
    return {
        "subject": principal.subject,
        "provider": principal.provider,
        "namespace": principal.namespace,
        "tenant": principal.claims.get("tid"),
        "client": principal.claims.get("azp"),
    }


RESTAPI.add(router)

runner = RESTAPI.run
