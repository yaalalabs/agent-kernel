"""The agents, shared by both ECS services.

The agent runner service (app_agent_runner.py) runs them. The rest service (server.py) loads them too,
because MCP builds one tool per agent from the agents this process knows. Named app_agents rather than
agents so it does not shadow the openai-agents ``agents`` package it imports.
"""

from agentkernel.openai import OpenAIModule
from agentkernel.secret import SecretManager
from agentkernel.smolagents import SmolagentsModule
from agents import Agent as OpenAIAgent
from agents import ModelSettings, set_default_openai_key
from openai.types.shared import Reasoning
from smolagents import LiteLLMModel, ToolCallingAgent

# OPENAI_API_KEY from the environment when set, else from SSM (/ak/<prefix>/openai_api_key). The value is
# handed to both SDKs in memory; it is never written back to os.environ.
openai_key = SecretManager.current().get("OPENAI_API_KEY")
set_default_openai_key(openai_key)

general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and clear answers. "
    "Give direct and correct answers. Answer the question only. Don't give any explanation",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

math_agent = OpenAIAgent(
    name="math",
    handoff_description="Specialist agent for math questions",
    instructions="You provide help with math problems. Do not provide reasoning or step-by-step explanations. Just give the final answer. \
         If prompted for anything else, refuse to answer.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

history_agent = ToolCallingAgent(
    tools=[],
    model=LiteLLMModel(model_id="openai/gpt-6-luna", reasoning_effort="none", drop_params=True, api_key=openai_key),
    name="history",
    description="Specialist agent for history questions. You provide assistance with history queries. "
    "Give direct and correct answers. Answer the question only. Don't give any explanation",
)

# What each agent publishes about itself: its MCP tool description, its A2A card description and its
# catalog entry. Declared here because an agent's instructions are never published.
OpenAIModule([general_agent, math_agent]).describe(
    general_agent, description="Answers general questions with short, clear answers."
).describe(math_agent, description="Solves math problems.")
SmolagentsModule([history_agent]).describe(history_agent, description="Answers questions about history.")
