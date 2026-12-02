"""Cost management binding for smolagents (spec §7.3): a LiteLLM model routed through the cost gateway."""

from typing import Any

from smolagents import LiteLLMModel

from ...cost.client import GatewayLiteLLM


class GatewayLiteLLMModel(LiteLLMModel):
    """``LiteLLMModel`` sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as an agent's model: ``CodeAgent(tools=[...], model=GatewayLiteLLMModel(model_id="openai/gpt-5"))``.
    """

    def create_client(self) -> Any:
        """The client ``generate`` and ``generate_stream`` call ``completion`` on: the gateway's, not LiteLLM's.

        :raises AKConfigError: Without a ``cost`` block (``create_client`` runs in the constructor).
        """
        return GatewayLiteLLM()
