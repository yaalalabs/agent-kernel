"""LangChain / LangGraph binding for cost management (#954, spec.md "Framework bindings").

``GatewayChatLiteLLM`` is langchain-litellm's ``ChatLiteLLM`` whose client is the gateway's stand-in for the
``litellm`` module, so every call it makes (``invoke``, ``ainvoke``, ``stream``, ``astream``) goes through
``GatewayLiteLLM`` per call.
"""

from langchain_litellm import ChatLiteLLM
from pydantic import model_validator

from ...cost.client import GatewayLiteLLMModule


class GatewayChatLiteLLM(ChatLiteLLM):
    """
    ``ChatLiteLLM`` whose calls go through the cost gateway as the user of the run in progress.

    The model holds no key: each call takes the user's own, so one instance is shared across runs. Its own
    ``api_key`` and ``api_base`` are ignored by the gateway client. Needs a ``cost`` block.
    """

    @model_validator(mode="after")
    def _through_the_gateway(self) -> "GatewayChatLiteLLM":
        # ChatLiteLLM's own validator sets `client` to the litellm module on every build.
        self.client = GatewayLiteLLMModule()
        return self
