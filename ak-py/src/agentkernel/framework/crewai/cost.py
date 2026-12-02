"""Cost management binding for CrewAI (spec §7.4): an LLM routed through the cost gateway."""

from typing import Any

from crewai import LLM

from ...cost.client import GatewayLiteLLM
from ...cost.manager import CostManager

STRUCTURED_OUTPUT_REFUSAL = (
    "GatewayCrewLLM does not support structured output (response_model, output_pydantic, output_json): CrewAI sends "
    "those calls through instructor, which would bypass the cost gateway"
)


class GatewayCrewLLM(LLM):
    """A CrewAI ``LLM`` sent to the cost gateway, with the running call's attribution headers on every request.

    Use it as an agent's ``llm``: ``Agent(..., llm=GatewayCrewLLM(model="openai/gpt-5"))``. It always takes CrewAI's
    LiteLLM path; a native provider SDK would not reach the gateway. Structured output is refused, since CrewAI makes
    those calls through instructor, outside this class.
    """

    def __new__(cls, model: str, is_litellm: bool = True, **kwargs: Any) -> "GatewayCrewLLM":
        # Without is_litellm, LLM.__new__ hands back a native-provider model instead of this subclass.
        return super().__new__(cls, model, is_litellm=True, **kwargs)

    def __init__(self, model: str, **kwargs: Any) -> None:
        """
        :param model: The LiteLLM model name, e.g. ``"openai/gpt-5"``.
        :raises AKConfigError: Without a ``cost`` block.
        """
        CostManager.require()
        kwargs.pop("is_litellm", None)
        super().__init__(model=model, is_litellm=True, **kwargs)

    def _prepare_completion_params(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        params = super()._prepare_completion_params(*args, **kwargs)
        params.pop("base_url", None)  # api_base below is the gateway; LiteLLM would prefer a caller's base_url
        client = GatewayLiteLLM()
        params = client.call_kwargs(self.model, params)
        params["extra_headers"] = client.headers(extra_headers=params.get("extra_headers"))
        return params

    # CrewAI and its converter always pass response_model by keyword.
    def call(self, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("response_model") is not None:
            raise NotImplementedError(STRUCTURED_OUTPUT_REFUSAL)
        return super().call(*args, **kwargs)

    async def acall(self, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("response_model") is not None:
            raise NotImplementedError(STRUCTURED_OUTPUT_REFUSAL)
        return await super().acall(*args, **kwargs)
