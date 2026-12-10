"""google-adk binding for cost management (#954, spec.md "Framework bindings").

``GatewayLiteLLMClient`` is the client ADK's ``LiteLlm`` makes every model call through, sent through
``GatewayLiteLLM``: ``LiteLlm(model="...", llm_client=GatewayLiteLLMClient())``.
"""

from typing import Any

from google.adk.models.lite_llm import LiteLLMClient

from ...cost.client import GatewayLiteLLM


class GatewayLiteLLMClient(LiteLLMClient):
    """
    ADK's LiteLLM client whose calls go through the cost gateway as the user of the run in progress.

    It holds no key, so one client is shared across runs. Needs a ``cost`` block. ADK's file uploads for OpenAI and
    Azure models do not go through this client and so not through the gateway.
    """

    async def acompletion(self, model: Any, messages: Any, tools: Any, **kwargs: Any) -> Any:
        return await GatewayLiteLLM().acompletion(model, messages, tools=tools, **kwargs)

    def completion(self, model: Any, messages: Any, tools: Any, stream: bool = False, **kwargs: Any) -> Any:
        return GatewayLiteLLM().completion(model, messages, tools=tools, stream=stream, **kwargs)
