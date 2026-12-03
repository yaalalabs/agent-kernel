"""``GatewayLiteLLM``: Agent Kernel's LiteLLM client bound to the configured gateway (spec §6).

Headers are built per call from the current run's context, never from ``litellm.headers`` (a module global shared by
concurrent runs). LiteLLM's ``acompletion`` runs ``completion`` in an executor inside ``copy_context()``, so the context
reaches sync calls made from a run too.
"""

import logging
from collections.abc import Mapping
from typing import Any, ClassVar

import litellm

from .gateway.base import LLMGateway
from .manager import CostManager
from .model import Attribution


class GatewayLiteLLM:
    """Sends LiteLLM calls to the gateway with the run's attribution headers, the gateway key and stream usage on."""

    _log = logging.getLogger("ak.cost.client")
    _warned_unattributed: ClassVar[bool] = False

    def __init__(self, gateway: LLMGateway | None = None) -> None:
        """
        :param gateway: The gateway to call; the configured one when omitted.
        :raises AKConfigError: If ``gateway`` is omitted and there is no ``cost`` block.
        """
        self.gateway = gateway if gateway is not None else CostManager.require().gateway

    def completion(
        self, *, model: str, messages: list, attribution: Attribution | None = None, extra_headers: dict[str, str] | None = None, **kwargs: Any
    ) -> Any:
        return litellm.completion(
            model=model, messages=messages, extra_headers=self.headers(attribution, extra_headers), **self.call_kwargs(model, kwargs)
        )

    async def acompletion(
        self, *, model: str, messages: list, attribution: Attribution | None = None, extra_headers: dict[str, str] | None = None, **kwargs: Any
    ) -> Any:
        return await litellm.acompletion(
            model=model, messages=messages, extra_headers=self.headers(attribution, extra_headers), **self.call_kwargs(model, kwargs)
        )

    def headers(self, attribution: Attribution | None = None, extra_headers: Mapping[str, str] | None = None) -> dict[str, str]:
        """The caller's headers with the attribution headers on top, so Agent Kernel's keys win.

        Attribution is the argument, else the current run's; a call with neither is sent unattributed, with one
        warning per process.
        """
        if attribution is None:
            manager = CostManager.get()
            attribution = manager.current_attribution() if manager is not None else None
        if attribution is None:
            if not GatewayLiteLLM._warned_unattributed:
                GatewayLiteLLM._warned_unattributed = True
                self._log.warning("LLM call outside any run sent unattributed")
            return dict(extra_headers or {})
        attributed = self.gateway.attribution_headers(attribution)
        # Header names are case-insensitive: a caller's "Langfuse-User-Id" must not ride alongside ours.
        owned = {name.lower() for name in attributed}
        return {**{k: v for k, v in (extra_headers or {}).items() if k.lower() not in owned}, **attributed}

    def call_kwargs(self, model: str, kwargs: dict) -> dict:
        """``kwargs`` with the gateway's base URL and key, and usage requested on streams."""
        config = self.gateway.config
        # Resolved per call (a rotated secret is picked up); a miss raises, else LiteLLM would send the provider's env key to the gateway.
        api_key = config.api_key or self.gateway.secrets.get(config.api_key_key)
        call = {**kwargs, "api_base": self.gateway.model_base_url(self._qualified(model, kwargs)), "api_key": api_key}
        if kwargs.get("stream"):
            call["stream_options"] = {**(kwargs.get("stream_options") or {}), "include_usage": True}
        return call

    @staticmethod
    def _qualified(model: str, kwargs: dict) -> str:
        """``model`` with its provider prefix, as gateways pick a base by it: ``claude-haiku-4-5`` is ``anthropic/...``
        to LiteLLM. A name LiteLLM cannot place is returned as given."""
        if "/" in model:
            return model
        try:
            return f"{litellm.get_llm_provider(model, custom_llm_provider=kwargs.get('custom_llm_provider'))[1]}/{model}"
        except litellm.BadRequestError:
            return model
