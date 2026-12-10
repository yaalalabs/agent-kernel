from agentkernel.mcp import MCP
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agentkernel.smolagents import SmolagentsModule
from agents import Agent as OpenAIAgent
from smolagents import LiteLLMModel, ToolCallingAgent

general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and clear answers. "
    "Give direct and correct answers. Answer the question only. Don't give any explanation",
)

math_agent = OpenAIAgent(
    name="math",
    handoff_description="Specialist agent for math questions",
    instructions="You provide help with math problems. Give direct and correct answers. Answer the question only. Don't give any explanation. \
        If prompted for anything else you refuse to answer.",
)

history_agent = ToolCallingAgent(
    tools=[],
    model=LiteLLMModel(model_id="openai/gpt-6-luna", reasoning_effort="none", drop_params=True),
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

mcp = MCP.get()


@mcp.tool
def agent_kernel_knowledge(prompt: str, session_id: str):
    """Dummy tool to test MCP"""
    return "Agent Kernel supports both MCP and A2A"


if __name__ == "__main__":
    RESTGateway.run()
