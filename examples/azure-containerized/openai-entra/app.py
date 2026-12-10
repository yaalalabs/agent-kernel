"""The edge Container App: the REST API behind APIM, plus the Service Bus output-queue consumer.

It authenticates each request with the entra provider, puts each chat request on the input queue, consumes
replies from the output queue into the Redis response store, and answers the waiting REST call from there.
The agent runs in the agent runner app (app_agent_runner.py); it is registered here too, so this process
knows its name.
"""

from typing import Any

from agentkernel.api import RESTAPI
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from fastapi import APIRouter, Request

from app_agents import assistant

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


def main():
    RESTGateway.run()


if __name__ == "__main__":
    main()
