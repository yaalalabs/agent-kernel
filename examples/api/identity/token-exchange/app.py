import os

import httpx
from agentkernel.core import ToolContext
from agentkernel.identity import CredentialError
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

# Where the orders API (orders_api.py) answers.
ORDERS_API = os.environ.get("ORDERS_API_URL", "http://localhost:8090")


async def list_orders() -> str:
    """List the caller's orders, as the orders API reports them."""
    try:
        # A token for the orders API, which Keycloak exchanged for the caller's own. The caller's token never
        # leaves this process, and this code never sees it.
        token = await ToolContext.get().credentials.token_for("orders-api")
    except CredentialError as error:
        return f"Cannot reach the orders API: {error}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(f"{ORDERS_API}/orders", headers={"Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        return f"The orders API refused the call: HTTP {response.status_code}"
    answer = response.json()
    return (
        f"orders={','.join(answer['orders']) or 'none'}; customer={answer['customer']}; "
        f"requested-by={answer['requested_by']}"
    )


orders = Agent(
    name="orders",
    instructions=(
        "You answer questions about the caller's orders. For every question call the list_orders tool "
        "and repeat its answer verbatim on a single line. Never guess."
    ),
    tools=OpenAIToolBuilder.bind([list_orders]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([orders])

if __name__ == "__main__":
    # Nothing here handles a credential. config.yaml validates the caller's token, keeps it for the run, and
    # names the exchanger and the client the agent exchanges as.
    RESTGateway.run()
