"""openai-agents binding for cost management (#954, spec.md "Framework bindings").

``GatewayLitellmModel`` is openai-agents' ``LitellmModel`` with its one ``litellm.acompletion`` call sent through
``GatewayLiteLLM``: the calling user's key, the gateway's route and Agent Kernel's attribution, per call.
"""

from agents.extensions.models.litellm_model import LitellmModel

from ...cost.client import GatewayLiteLLMModule


class GatewayLitellmModel(LitellmModel):
    """
    ``LitellmModel`` whose calls go through the cost gateway as the user of the run in progress.

    The model holds no key: each call takes the user's own, so one instance is shared across runs. The framework's
    ``api_key`` and ``base_url`` are ignored by the gateway client. Needs a ``cost`` block.
    """

    # The installed method, over a `litellm` whose acompletion is the gateway's (`_fetch_response` makes the SDK's only
    # call, for get_response and stream_response alike).
    _fetch_response = GatewayLiteLLMModule.rebound(LitellmModel._fetch_response)
