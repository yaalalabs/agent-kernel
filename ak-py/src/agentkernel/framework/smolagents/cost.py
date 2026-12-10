"""smolagents binding for cost management (#954, spec.md "Framework bindings").

``GatewayLiteLLMModel`` is smolagents' ``LiteLLMModel`` whose client is the gateway's stand-in for the ``litellm``
module, so ``generate`` and ``generate_stream`` send through ``GatewayLiteLLM`` per call.
"""

from smolagents import LiteLLMModel

from ...cost.client import GatewayLiteLLMModule


class GatewayLiteLLMModel(LiteLLMModel):
    """
    ``LiteLLMModel`` whose calls go through the cost gateway as the user of the run in progress.

    The model holds no key: each call takes the user's own, so one instance is shared across runs. ``api_key`` and
    ``api_base`` are ignored by the gateway client. Needs a ``cost`` block. smolagents' own retry still applies: an
    error whose text says 429 or rate limit is retried before it reaches the caller.
    """

    def create_client(self) -> GatewayLiteLLMModule:
        return GatewayLiteLLMModule()
