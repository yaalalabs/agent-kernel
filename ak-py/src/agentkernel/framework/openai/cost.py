"""openai-agents binding for cost management (#954, spec.md "Framework bindings").

``GatewayLitellmModel`` is openai-agents' ``LitellmModel`` with its one ``litellm.acompletion`` call sent through
``GatewayLiteLLM``: the calling user's key, the gateway's route and Agent Kernel's attribution, per call.
"""

import types
from typing import Any

from agents.extensions.models.litellm_model import LitellmModel

from ...cost.client import GatewayLiteLLM

_FETCH = LitellmModel._fetch_response
# The binding rebuilds LitellmModel's own _fetch_response over a different `litellm` global, so it follows the installed
# openai-agents instead of a copy of it; it fails loudly if a later version stops calling through that global.
if "litellm" not in _FETCH.__code__.co_names or _FETCH.__closure__:
    raise ImportError(
        "GatewayLitellmModel does not support this openai-agents version: LitellmModel._fetch_response no longer calls the module's litellm"
    )


class _GatewayLitellm:
    """The ``litellm`` module as ``_fetch_response`` sees it: ``acompletion`` goes through the gateway, the rest is litellm."""

    def __init__(self, module: types.ModuleType):
        self._module = module

    async def acompletion(self, *, model: str, messages: list, **kwargs: Any) -> Any:
        return await GatewayLiteLLM().acompletion(model, messages, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)


class GatewayLitellmModel(LitellmModel):
    """
    ``LitellmModel`` whose calls go through the cost gateway as the user of the run in progress.

    The model holds no key: each call takes the user's own, so one instance is shared across runs. The framework's
    ``api_key`` and ``base_url`` are ignored by the gateway client. Needs a ``cost`` block.
    """

    # shortcut: the globals are copied at import, so a later reassignment of a litellm_model module global is not seen;
    # rebuild per call if openai-agents ever patches its module state at runtime.
    _fetch_response = types.FunctionType(
        _FETCH.__code__,
        {**_FETCH.__globals__, "litellm": _GatewayLitellm(_FETCH.__globals__["litellm"])},
        _FETCH.__name__,
        _FETCH.__defaults__,
        _FETCH.__closure__,
    )
    _fetch_response.__kwdefaults__ = _FETCH.__kwdefaults__
    _fetch_response.__qualname__ = "GatewayLitellmModel._fetch_response"
