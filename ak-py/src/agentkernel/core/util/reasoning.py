import logging
from collections.abc import Callable
from typing import Any

# Models that only run in thinking mode: LiteLLM maps reasoning_effort="none" to thinkingBudget=0 for them,
# which the provider rejects instead of ignoring (https://ai.google.dev/gemini-api/docs/thinking).
_CANNOT_DISABLE_REASONING = ("gemini-2.5-pro",)


def reasoning_off_params(model: str) -> dict[str, str]:
    """
    LiteLLM params that turn reasoning off for a capped or deterministic call, where the model can.
    Reasoning models get reasoning_effort="none" (LiteLLM maps it per provider). Models without reasoning,
    and reasoning models that cannot turn it off, get nothing, so the call is sent as if the setting didn't exist.
    A model counts as unable to turn it off when it is listed in _CANNOT_DISABLE_REASONING or when LiteLLM's
    model info marks supports_none_reasoning_effort as false (e.g. gpt-5 and gpt-5-mini, which reject "none").
    :param model: LiteLLM model name, e.g. "gpt-6-luna" or "gemini/gemini-2.5-flash".
    :return: Keyword arguments to merge into the LiteLLM call.
    """
    try:
        import litellm  # optional dependency — without it there's no LiteLLM call to tune
    except ImportError:
        return {}
    if not litellm.supports_reasoning(model=model):
        return {}
    if any(name in model.lower() for name in _CANNOT_DISABLE_REASONING):
        return {}
    try:
        none_supported = litellm.get_model_info(model=model).get("supports_none_reasoning_effort")
    except Exception:
        none_supported = None  # no model info: leave it to the reasoning check above
    if none_supported is False:
        return {}
    return {"reasoning_effort": "none"}


class DirectReasoningOffCall:
    """
    Sends a capped or deterministic model call with reasoning turned off where the model can, for callers that
    reach the provider through its own SDK (e.g. the OpenAI client under openai-guardrails) rather than LiteLLM.

    LiteLLM's model info is the only source that knows which models accept reasoning_effort="none"; the model
    name doesn't tell (gpt-6-luna accepts it, gpt-6-astra rejects it). So when LiteLLM knows the model its answer
    is used, as for reasoning_off_params. When LiteLLM is not installed or doesn't know the model, the call asks
    for "none" and, if the provider rejects the parameter, is sent again without it. A rejecting model is
    remembered on the instance, so it costs one rejected call per model and process, not one per call.
    """

    def __init__(self):
        self._log = logging.getLogger("ak.core.reasoning")
        self._rejecting_models: set[str] = set()

    def create[T](self, create: Callable[..., T], model: str, **kwargs: Any) -> T:
        """
        Calls create with the model and kwargs, plus reasoning_effort="none" where the model accepts it.
        :param create: The provider SDK's call, e.g. client.chat.completions.create.
        :param model: The model name the call is sent with.
        :param kwargs: The call's other keyword arguments.
        :return: Whatever create returns.
        """
        known = self._litellm_params(model)
        if known is not None:
            return create(model=model, **kwargs, **known)
        if model in self._rejecting_models:
            return create(model=model, **kwargs)
        try:
            return create(model=model, **kwargs, reasoning_effort="none")
        except Exception as e:
            if not self._rejects_reasoning_effort(e):
                raise
            self._log.info('Model %s rejects reasoning_effort="none"; sending its calls without it', model)
            self._rejecting_models.add(model)
            return create(model=model, **kwargs)

    @staticmethod
    def _litellm_params(model: str) -> dict[str, str] | None:
        """
        LiteLLM's answer for the model, or None when LiteLLM is not installed or has no info on the model.
        :param model: The model name.
        :return: The params reasoning_off_params gives, or None when LiteLLM cannot tell.
        """
        try:
            import litellm  # optional dependency
        except ImportError:
            return None
        try:
            litellm.get_model_info(model=model)
        except Exception:
            return None
        return reasoning_off_params(model)

    @staticmethod
    def _rejects_reasoning_effort(error: Exception) -> bool:
        """
        Whether the provider refused the call because of the reasoning_effort parameter: a 400 that names it, which
        OpenAI sends both for a model without reasoning and for one that doesn't accept "none".
        :param error: The error the call raised.
        :return: True when the call can be sent again without reasoning_effort.
        """
        if getattr(error, "status_code", None) != 400:
            return False
        return getattr(error, "param", None) == "reasoning_effort" or "reasoning_effort" in str(error)
