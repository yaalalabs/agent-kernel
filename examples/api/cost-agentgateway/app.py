import os

from agentkernel.api import RESTAPI, AgentRESTRequestHandler
from agentkernel.cost import CostRESTRequestHandler
from agentkernel.openai import GatewayLitellmModel, OpenAIModule
from agents import Agent

assistant_agent = Agent(
    name="assistant",
    instructions="You are a helpful assistant. Give short and direct answers.",
    # Every call goes to the gateway in config.yaml with the caller's own key, so it counts against their budget.
    # gpt-4o-mini is the real model (Agentgateway calls OpenAI); app_test.py sets ak-mock, a priced fixed reply.
    model=GatewayLitellmModel(os.environ.get("COST_EXAMPLE_MODEL", "gpt-4o-mini")),
)

OpenAIModule([assistant_agent])

if __name__ == "__main__":
    # The chat routes, plus the cost routes: PUT /api/v1/cost/budgets (through the rule in budget_rules.py) and
    # GET /api/v1/cost/usage (the caller's own usage). Nothing mounts the cost routes implicitly.
    RESTAPI.run(handlers=[AgentRESTRequestHandler(), CostRESTRequestHandler()])
