"""Cost management binding for Google ADK (spec §7.2): a LiteLLM client routed through the cost gateway."""

from typing import Any

from google.adk.models.lite_llm import LiteLLMClient

from ...cost.client import GatewayLiteLLM
from ...cost.manager import CostManager


class GatewayLiteLLMClient(LiteLLMClient):
    """ADK's LiteLLM client sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as ``LiteLlm(model="openai/gpt-5", llm_client=GatewayLiteLLMClient())``. ADK uploads file parts for OpenAI
    and Azure models on its own, with ``LiteLlm``'s ``api_base`` / ``api_key`` or the environment, not this client.
    """

    def __init__(self) -> None:
        """:raises AKConfigError: Without a ``cost`` block."""
        CostManager.require()

    async def acompletion(self, model: Any, messages: Any, tools: Any, **kwargs: Any) -> Any:
        return await GatewayLiteLLM().acompletion(model=model, messages=messages, tools=tools, **kwargs)
