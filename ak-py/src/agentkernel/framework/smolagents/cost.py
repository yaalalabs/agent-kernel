"""Cost management binding for smolagents (spec §7.3): a LiteLLM model routed through the cost gateway."""

from typing import Any

from smolagents import LiteLLMModel

from ...cost.client import GatewayLiteLLM


class GatewayLiteLLMModel(LiteLLMModel):
    """``LiteLLMModel`` sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as an agent's model: ``CodeAgent(tools=[...], model=GatewayLiteLLMModel(model_id="openai/gpt-5"))``.
    """

    def __init__(self, *args: Any, client: Any = None, **kwargs: Any) -> None:
        """
        :raises ValueError: If ``client`` is given: smolagents would call it instead of the gateway's.
        """
        if client is not None:
            raise ValueError("GatewayLiteLLMModel builds its own gateway client; do not pass client")
        super().__init__(*args, **kwargs)

    def create_client(self) -> Any:
        """The client ``generate`` and ``generate_stream`` call ``completion`` on: the gateway's, not LiteLLM's.

        :raises AKConfigError: Without a ``cost`` block (``create_client`` runs in the constructor).
        """
        return GatewayLiteLLM()
