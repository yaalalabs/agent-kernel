from agentkernel.api import RESTAPI, AgentRESTRequestHandler
from agentkernel.cost import UsageRESTRequestHandler
from agentkernel.openai import GatewayLitellmModel, OpenAIModule
from agents import Agent

assistant_agent = Agent(
    name="assistant",
    instructions="You are a helpful assistant. Give short and direct answers.",
    # Sent to the gateway in the `cost` block of config.yaml, billed to the caller of the run.
    model=GatewayLitellmModel("openai/gpt-4.1-mini"),
)

OpenAIModule([assistant_agent])

if __name__ == "__main__":
    # The chat routes, plus GET /api/v1/usage: the caller's own usage and cost, read from the gateway.
    RESTAPI.run(handlers=[AgentRESTRequestHandler(), UsageRESTRequestHandler()])
