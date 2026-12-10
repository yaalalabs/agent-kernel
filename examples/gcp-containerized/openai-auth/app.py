from typing import Any

from agentkernel.api import RESTAPI
from agentkernel.gcp import CloudRun, CloudRunAgentRunner
from agentkernel.openai import OpenAIModule
from agents import Agent, ModelSettings
from fastapi import APIRouter, Request
from openai.types.shared import Reasoning

math_agent = Agent(
    name="math",
    handoff_description="Specialist agent for math questions",
    instructions="You provide help with math problems. Explain your reasoning at each step and include examples. \
        If prompted for anything else you refuse to answer.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

history_agent = Agent(
    name="history",
    handoff_description="Specialist agent for historical questions",
    instructions="You provide assistance with historical queries. Explain important events and context clearly.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

triage_agent = Agent(
    name="triage",
    instructions="You determine which agent to use based on the user's question.",
    handoffs=[history_agent, math_agent],
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

router = APIRouter()


@router.get("/app")
def get_app():
    return {"name": "gcp-containerized-openai-auth", "version": "1.0.0"}


@router.post("/app_info")
def post_app_info():
    return {"info": "Agent Kernel containerized example with GCP JWT authentication"}


@router.get("/whoami")
def whoami(request: Request) -> dict[str, Any]:
    """The caller, as provider.ForwardedCallerProvider authenticated it from the token API Gateway forwarded."""
    principal = request.state.principal
    return {
        "subject": principal.subject,
        "provider": principal.provider,
        "namespace": principal.namespace,
        "email": principal.claims.get("email"),
    }


RESTAPI.add(router)

OpenAIModule([triage_agent, math_agent, history_agent])


def main() -> None:
    """The edge: takes chat requests, publishes them to Pub/Sub, and answers with the reply."""
    CloudRun.run()


def runner() -> None:
    """The agent runner: serves the requests Pub/Sub pushes and publishes each reply."""
    CloudRunAgentRunner.run()
