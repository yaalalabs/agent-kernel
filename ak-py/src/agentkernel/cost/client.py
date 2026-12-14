"""Agent Kernel's gateway-bound LiteLLM client (#954, spec.md "Gateway client").

``GatewayLiteLLM`` is the only place a model call through the gateway is made. Every call gets the user's own key, the
gateway's route and Agent Kernel's attribution, built per call and never stored on the client or the ``litellm``
module; a gateway refusal comes back as ``GatewayError`` with the key redacted, and a brand-new key's first-call 401 is
retried once.
"""

import asyncio
import time
import types
from typing import TYPE_CHECKING, Any, ClassVar

from ..core.config import AKConfig
from ..core.util.error_util import GatewayError
from ..core.util.factory import AKConfigError, require_extra
from .attribution import AttributionResolver
from .model import Attribution

if TYPE_CHECKING:  # pragma: no cover
    from .manager import CostManager


class GatewayLiteLLM:
    """LiteLLM's ``completion`` / ``acompletion``, sent through the configured gateway as the calling user."""

    _REDACTED: ClassVar[str] = "[redacted]"
    # Agentgateway applies writes asynchronously, so a key created a moment ago can get 401 on its first call.
    _RETRY_AFTER: ClassVar[float] = 2.0
    _NEW_KEY_WINDOW: ClassVar[float] = 10.0
    # Caller kwargs that would send a call around the gateway: their own client, other deployments, a direct fallback.
    _ROUTING_KWARGS: ClassVar[tuple[str, ...]] = ("client", "fallbacks", "model_list")
    _CREDENTIAL_HEADERS: ClassVar[frozenset[str]] = frozenset({"authorization", "api-key", "x-api-key"})

    def __init__(self, manager: "CostManager | None" = None):
        """
        :param manager: The cost manager; the process's own (``CostManager.get()``) when omitted.
        :raises AKConfigError: If no manager is given and there is no ``cost`` block.
        """
        if manager is None:
            from .manager import CostManager

            manager = CostManager.get()
        if manager is None:
            raise AKConfigError("GatewayLiteLLM needs cost management: add a cost block to the configuration")
        self._manager = manager

    @classmethod
    def if_enabled(cls) -> "GatewayLiteLLM | None":
        """
        The client on the process's cost manager, or None without a ``cost`` block: the one switch Agent Kernel's own
        LLM calls take. Without the block nothing of ``cost`` beyond this module is imported (no ``httpx``).

        :raises AKConfigError: If the ``cost`` block cannot be built.
        """
        if AKConfig.get().cost is None:
            return None
        from .manager import CostManager

        return cls(CostManager.get())

    # per-call settings

    def call_kwargs(self, model: str, *, user_id: str | None = None, session_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """
        The LiteLLM kwargs for one call, built from the run in progress (or the user and session named).

        :raises GatewayAttributionError: Outside a run, without an explicit ``user_id``.
        :raises ValueError: If ``client``, ``fallbacks`` or ``model_list`` is given.
        """
        kwargs = self._routable(kwargs)
        attribution = AttributionResolver.current(user_id=user_id, session_id=session_id)
        return self._build(attribution, self._manager.keys.key_for(attribution.user_id), model, kwargs)

    async def acall_kwargs(self, model: str, *, user_id: str | None = None, session_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """``call_kwargs`` for async callers: a key not cached yet is provided on a worker thread."""
        kwargs = self._routable(kwargs)
        attribution = AttributionResolver.current(user_id=user_id, session_id=session_id)
        return self._build(attribution, await self._manager.keys.akey_for(attribution.user_id), model, kwargs)

    def _build(self, attribution: Attribution, key: str, model: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        gateway = self._manager.gateway
        route, api_base = gateway.route(model)
        built = self._merged(dict(kwargs), gateway.attribution_body(attribution))
        attribution_headers = gateway.attribution_headers(attribution)
        # A caller's header named like one of ours, in any case, would be sent beside it: ours must be the only one.
        ours = frozenset(name.lower() for name in attribution_headers)
        if kwargs.get("headers"):
            built["headers"] = self._without_credentials(kwargs["headers"], ours)
        built["extra_headers"] = {**self._without_credentials(kwargs.get("extra_headers") or {}, ours), **attribution_headers}
        if built.get("stream"):
            built["stream_options"] = {**(built.get("stream_options") or {}), "include_usage": True}
        # Agent Kernel's values always win: a framework forwards its own api_key and base_url, which would send the call
        # under another key or past the gateway. The route names the provider, so a caller's custom_llm_provider would
        # send the gateway's prefix as part of the model name.
        built.pop("base_url", None)
        built.pop("custom_llm_provider", None)
        built.update(model=route, api_key=key, api_base=api_base)
        return built

    @classmethod
    def _routable(cls, kwargs: dict[str, Any]) -> dict[str, Any]:
        """
        ``kwargs`` without an empty routing kwarg (LiteLLM dispatches even ``model_list=[]``); checked before any key is
        looked up or created.

        :raises ValueError: If ``client``, ``fallbacks`` or ``model_list`` is given.
        """
        for name in cls._ROUTING_KWARGS:
            if kwargs.get(name):
                raise ValueError(f"{name} can't be used with cost management: it would send the call around the LLM gateway")
        return {name: value for name, value in kwargs.items() if name not in cls._ROUTING_KWARGS}

    @staticmethod
    def _without_credentials(headers: dict[str, Any], also: frozenset[str] = frozenset()) -> dict[str, Any]:
        """``headers`` without a credential of the caller's, which would win over the user's key, nor a header named
        in ``also`` (lower case), in any case."""
        dropped = GatewayLiteLLM._CREDENTIAL_HEADERS | also
        return {name: value for name, value in headers.items() if name.lower() not in dropped}

    @classmethod
    def _merged(cls, base: dict[str, Any], ours: dict[str, Any]) -> dict[str, Any]:
        """``base`` with ``ours`` deep-merged in, ``ours`` winning."""
        for name, value in ours.items():
            held = base.get(name)
            base[name] = cls._merged(dict(held), value) if isinstance(held, dict) and isinstance(value, dict) else value
        return base

    # the call

    def completion(self, model: str, messages: list, *, user_id: str | None = None, session_id: str | None = None, **kwargs: Any) -> Any:
        """
        ``litellm.completion`` through the gateway.

        :raises GatewayError: If the gateway refused the call: its status and its own message, the key redacted.
        :raises GatewayAttributionError: Outside a run, without an explicit ``user_id``.
        :raises ValueError: If ``client``, ``fallbacks`` or ``model_list`` is given.
        """
        kwargs = self._routable(kwargs)
        with require_extra("cost", "cost management"):
            import litellm

        attribution = AttributionResolver.current(user_id=user_id, session_id=session_id)
        call = self._build(attribution, self._manager.keys.key_for(attribution.user_id), model, kwargs)
        try:
            return self._sent(litellm.completion, messages, call)
        except Exception as e:
            if not self._retries(e, attribution.user_id):
                self._raise_converted(e, call)
                raise
        time.sleep(self._RETRY_AFTER)
        try:
            return self._sent(litellm.completion, messages, call)
        except Exception as e:
            self._raise_converted(e, call)
            raise

    async def acompletion(self, model: str, messages: list, *, user_id: str | None = None, session_id: str | None = None, **kwargs: Any) -> Any:
        """``completion`` for async callers, through ``litellm.acompletion``."""
        kwargs = self._routable(kwargs)
        with require_extra("cost", "cost management"):
            import litellm

        attribution = AttributionResolver.current(user_id=user_id, session_id=session_id)
        call = self._build(attribution, await self._manager.keys.akey_for(attribution.user_id), model, kwargs)
        try:
            return await self._sent(litellm.acompletion, messages, call)
        except Exception as e:
            if not self._retries(e, attribution.user_id):
                self._raise_converted(e, call)
                raise
        await asyncio.sleep(self._RETRY_AFTER)
        try:
            return await self._sent(litellm.acompletion, messages, call)
        except Exception as e:
            self._raise_converted(e, call)
            raise

    @staticmethod
    def _sent(send: Any, messages: list, call: dict[str, Any]) -> Any:
        # shortcut: with stream=True, a refusal is raised here, before the stream opens; an error while iterating an
        # open stream is not converted. Wrap the stream if a gateway ever fails mid-stream.
        return send(messages=messages, **call)

    def _retries(self, error: Exception, user_id: str) -> bool:
        """A 401 on a key this process created (or found being created) a moment ago: the gateway may not have it yet."""
        return getattr(error, "status_code", None) == 401 and self._manager.keys.created_within(user_id, self._NEW_KEY_WINDOW)

    def _raise_converted(self, error: Exception, call: dict[str, Any]) -> None:
        """Raises the gateway's own refusal as ``GatewayError``, the key redacted; returns for any other error."""
        found = self._manager.gateway.error_from(error)
        if found is not None:
            raise GatewayError(found.status_code, found.message.replace(call["api_key"], self._REDACTED)) from None


class GatewayLiteLLMModule:
    """
    Stands in for the ``litellm`` module where a framework makes its call through it: ``completion`` and
    ``acompletion`` go through ``GatewayLiteLLM()``, resolved per call; any other attribute is litellm's own.

    A framework that keeps the module on a client attribute gets an instance; one that calls the module global inside a
    method gets that method rebuilt over it (``rebound``).
    """

    def completion(self, **kwargs: Any) -> Any:
        return GatewayLiteLLM().completion(**kwargs)

    async def acompletion(self, **kwargs: Any) -> Any:
        return await GatewayLiteLLM().acompletion(**kwargs)

    def __getattr__(self, name: str) -> Any:
        with require_extra("cost", "cost management"):
            import litellm

        return getattr(litellm, name)

    @classmethod
    def rebound(cls, function: types.FunctionType) -> types.FunctionType:
        """
        ``function`` with its ``litellm`` global replaced by the stand-in: the installed framework's own code, so a
        binding follows its patch releases instead of a copy of them.

        :raises ImportError: If ``function`` no longer reads a ``litellm`` global, or has a closure: the installed
            framework moved its call and the binding would send nothing through the gateway.
        """
        name = f"{function.__module__}.{function.__qualname__}"
        if "litellm" not in function.__code__.co_names or function.__closure__:
            raise ImportError(f"Cost binding: {name} no longer calls the module's litellm; this framework version is not supported")
        # shortcut: the globals are copied once, so a later reassignment of one of the module's globals is not seen;
        # rebuild per call if a framework ever replaces its module state after import.
        rebuilt = types.FunctionType(function.__code__, {**function.__globals__, "litellm": cls()}, function.__name__, function.__defaults__)
        rebuilt.__kwdefaults__ = function.__kwdefaults__
        rebuilt.__qualname__ = function.__qualname__
        return rebuilt
