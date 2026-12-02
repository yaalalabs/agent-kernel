"""Cost management binding for the OpenAI Agents SDK (spec §7.1): a LiteLLM model routed through the cost gateway."""

from agents.extensions.models.litellm_model import LitellmModel
from agents.model_settings import ModelSettings

from ...cost.client import GatewayLiteLLM


class GatewayLitellmModel(LitellmModel):
    """``LitellmModel`` sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as an agent's model: ``Agent(..., model=GatewayLitellmModel("openai/gpt-5"))``.
    """

    def __init__(self, model: str, should_replay_reasoning_content=None) -> None:
        """
        :param model: The LiteLLM model name, e.g. ``"openai/gpt-5"``.
        :raises AKConfigError: Without a ``cost`` block.
        """
        call = GatewayLiteLLM().call_kwargs(model, {})
        super().__init__(model, base_url=call["api_base"], api_key=call["api_key"], should_replay_reasoning_content=should_replay_reasoning_content)

    @property
    def api_key(self) -> str:
        """The gateway key, read on every call so a rotated secret is picked up."""
        return GatewayLiteLLM().call_kwargs(self.model, {})["api_key"]

    @api_key.setter
    def api_key(self, value: str | None) -> None:
        pass  # LitellmModel.__init__ assigns it; the gateway owns the key

    def _merge_headers(self, model_settings: ModelSettings) -> dict:
        return GatewayLiteLLM().headers(extra_headers=super()._merge_headers(model_settings))
