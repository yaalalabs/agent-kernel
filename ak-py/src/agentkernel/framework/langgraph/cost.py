"""Cost management binding for LangChain / LangGraph (spec §7.6): a ``ChatLiteLLM`` routed through the cost gateway."""

from typing import Any, Self

from langchain_litellm import ChatLiteLLM
from pydantic import model_validator

from ...cost.client import GatewayLiteLLM
from ...cost.manager import CostManager


class GatewayChatLiteLLM(ChatLiteLLM):
    """``ChatLiteLLM`` sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as a LangGraph model: ``create_agent(GatewayChatLiteLLM(model="openai/gpt-5"), tools=[...])``.
    """

    def __init__(self, **kwargs: Any) -> None:
        """:raises AKConfigError: Without a ``cost`` block."""
        CostManager.require()  # before pydantic, so the error is not wrapped in a ValidationError
        super().__init__(**kwargs)

    @model_validator(mode="after")
    def _send_to_gateway(self) -> Self:
        # ChatLiteLLM makes every model call through client.completion / client.acompletion.
        self.client = GatewayLiteLLM()
        return self
