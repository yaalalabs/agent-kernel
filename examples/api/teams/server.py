from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agentkernel.teams import TeamsInboundAdapter
from agents import Agent as OpenAIAgent
from agents import ModelSettings
from openai.types.shared import Reasoning

general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and clear answers",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([general_agent])


if __name__ == "__main__":
    RESTGateway.run(handlers=[WebhookRESTRequestHandler(TeamsInboundAdapter())])
