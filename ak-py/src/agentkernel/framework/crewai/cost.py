"""CrewAI binding for cost management (#954, spec.md "Framework bindings").

``GatewayCrewLLM`` is CrewAI's ``LLM`` held on its LiteLLM path, with the four methods that call ``litellm`` rebuilt over
the gateway's stand-in, so each call goes through ``GatewayLiteLLM`` per call.

Refused: CrewAI's structured output (a ``response_model`` call, which ``Task(output_pydantic=...)`` makes) goes through
instructor over ``litellm.completion`` itself (``crewai/utilities/internal_instructor.py``), which would bypass the
gateway, so ``call`` / ``acall`` refuse it before any request. ``CrewAIRunner`` refuses ``output_pydantic`` /
``output_json`` with cost on for the same reason.
"""

import inspect
from typing import Any

from crewai import llm as crewai_llm
from crewai.llm import LLM

from ...core.util.factory import require_extra
from ...cost.client import GatewayLiteLLMModule
from .crewai import STRUCTURED_OUTPUT_REFUSED

# CrewAI loads litellm and its types into its module globals on first use; the rebuilt methods copy those globals, so
# they are loaded first.
with require_extra("cost", "cost management"):
    if not crewai_llm._ensure_litellm():
        import litellm  # noqa: F401  raises the missing-extra error


class GatewayCrewLLM(LLM):
    """
    CrewAI's ``LLM`` whose calls go through the cost gateway as the user of the run in progress.

    Always on CrewAI's LiteLLM path (``is_litellm=True``), so a model CrewAI would hand to a native SDK still goes
    through the gateway; CrewAI's ``llm_overlay`` remapping does not apply to it. It holds no key: each call takes the
    user's own, so one instance is shared across runs. Needs a ``cost`` block.
    """

    def __new__(cls, model: str, is_litellm: bool = True, **kwargs: Any) -> "GatewayCrewLLM":
        return super().__new__(cls, model, True, **kwargs)

    def __init__(self, model: str, is_litellm: bool = True, **kwargs: Any) -> None:
        super().__init__(model, True, **kwargs)

    def call(self, *args: Any, **kwargs: Any) -> Any:
        self._refuse_structured_output(LLM.call, args, kwargs)
        return super().call(*args, **kwargs)

    async def acall(self, *args: Any, **kwargs: Any) -> Any:
        self._refuse_structured_output(LLM.acall, args, kwargs)
        return await super().acall(*args, **kwargs)

    def _refuse_structured_output(self, method: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        if inspect.signature(method).bind(self, *args, **kwargs).arguments.get("response_model") is not None:
            raise ValueError(STRUCTURED_OUTPUT_REFUSED)

    _handle_streaming_response = GatewayLiteLLMModule.rebound(LLM._handle_streaming_response)
    _handle_non_streaming_response = GatewayLiteLLMModule.rebound(LLM._handle_non_streaming_response)
    _ahandle_streaming_response = GatewayLiteLLMModule.rebound(LLM._ahandle_streaming_response)
    _ahandle_non_streaming_response = GatewayLiteLLMModule.rebound(LLM._ahandle_non_streaming_response)

    # CrewAI's copies build a plain LLM (kickoff_for_each, train and test copy the agents); the copy keeps the binding.
    def __copy__(self) -> "GatewayCrewLLM":
        copied = super().__copy__()
        copied.__class__ = type(self)
        return copied

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> "GatewayCrewLLM":
        copied = super().__deepcopy__(memo)
        copied.__class__ = type(self)
        return copied
