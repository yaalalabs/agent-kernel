from agent_framework import Agent
from agent_framework.openai import OpenAIChatClient
from agentkernel.maf import MAFModule, MAFToolBuilder
from agentkernel.pipeline import RESTGateway


def get_weather(location: str) -> str:
    """Return a fixed example weather report for the requested location."""
    return f"The weather in {location} is 72 degrees and sunny."


client = OpenAIChatClient(model="gpt-6-luna")

maf_agent = Agent(
    client,
    default_options={"reasoning": {"effort": "none"}},
    instructions="You are a helpful support agent. Use the tools provided.",
    name="support",
    tools=MAFToolBuilder.bind([get_weather]),
)

MAFModule([maf_agent])

# Entry point referenced by the Dockerfile (from app import runner; runner()).
runner = RESTGateway.run

if __name__ == "__main__":
    runner()
