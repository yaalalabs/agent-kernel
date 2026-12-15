"""The LLM gateway contract (#954, spec.md "LLM gateway"): what every gateway declares and does, and the factory."""

import decimal
import hashlib
import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from ...core.util.error_util import GatewayAdminError, GatewayError
from ...core.util.factory import AKConfigError, require_extra, resolve_dotted
from ...identity.http import ServiceHttp
from ...secret import SecretManager
from ..errors import UnsupportedCapabilityError
from ..model import Attribution, Budget, UsageQuery, UsageReport, UserKey

if TYPE_CHECKING:  # pragma: no cover
    from ...core.config import _CostConfig, _CostGatewayConfig

UsageFilter = Literal["user", "session", "request"]


class GatewayCapabilities(BaseModel):
    """What a gateway can do. An operation it does not declare raises UnsupportedCapabilityError."""

    model_config = ConfigDict(frozen=True)

    user_keys: bool = False  # creates a per-user key with a value Agent Kernel generates
    user_budgets: bool = False
    usage_filters: frozenset[UsageFilter] = frozenset()

    def derive(self, **update: Any) -> "GatewayCapabilities":
        """A re-validated copy with ``update`` applied (``model_copy`` skips validation)."""
        return type(self).model_validate({**self.model_dump(), **update})


class LLMGateway(ABC):
    """The gateway every model call goes through, and its admin API.

    Admin calls are synchronous and go through one ``httpx.Client`` kept for the gateway's life; a coroutine
    reaches them through ``asyncio.to_thread``. Settings come from the ``cost.gateway`` block given to the
    constructor; no method reads AKConfig.
    """

    capabilities: ClassVar[GatewayCapabilities]
    # False for a gateway whose admin API takes no credential: no admin key is read or sent.
    takes_admin_key: ClassVar[bool] = True
    _REDACTED: ClassVar[str] = "***"
    _DETAIL_LIMIT: ClassVar[int] = 500
    _log = logging.getLogger("ak.cost.gateway")

    def __init__(
        self,
        config: "_CostGatewayConfig",
        *,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """
        :param config: The ``cost.gateway`` block. A bring-your-own gateway reads its own settings from ``model_extra``.
        :param secrets: The secret manager the admin key is read through; the process-wide one when omitted.
        :param transport: An httpx transport for tests; None uses the network.
        """
        self._config = config
        self._instance_capabilities = type(self).capabilities
        self._admin_key = ""
        if self.takes_admin_key:
            self._admin_key = config.admin_key or self._secret_admin_key(config.admin_key_key, secrets)
        elif config.admin_key:
            self._log.warning(f"cost.gateway.admin_key is ignored: {type(self).__name__}'s admin API takes no credential")
        headers = {"Authorization": f"Bearer {self._admin_key}"} if self._admin_key else {}
        # Every caller shares the client, so it keeps no cookie an answer sets.
        self._admin = httpx.Client(
            base_url=self.admin_address,
            timeout=10.0,
            follow_redirects=False,
            cookies=ServiceHttp.no_cookies(),
            headers=headers,
            transport=transport,
        )

    @staticmethod
    def _secret_admin_key(name: str, secrets: SecretManager | None) -> str:
        """The admin key from the secret ``admin_key_key`` names; a missing secret is no key."""
        manager = secrets if secrets is not None else SecretManager.current()
        try:
            return manager.get(name, default=None) or ""
        except ValueError as e:
            raise AKConfigError(f"cost.gateway.admin_key_key: '{name}' is not a secret key: {e}") from e

    @property
    def admin_address(self) -> str:
        """Where admin calls go: ``admin_url``, else ``base_url``."""
        return self._config.admin_url or self._config.base_url

    @property
    def instance_capabilities(self) -> GatewayCapabilities:
        """The class's capabilities, possibly narrowed by ``startup_check``."""
        return self._instance_capabilities

    # model calls

    @abstractmethod
    def route(self, model: str) -> tuple[str, str]:
        """
        :param model: The model name the agent asked for.
        :return: The LiteLLM model string and the ``api_base`` the call is sent to.
        """

    @abstractmethod
    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        """The headers that tell the gateway who and what a call is charged to."""

    def attribution_body(self, attribution: Attribution) -> dict[str, Any]:
        """Extra completion kwargs carrying the attribution, for a gateway that reads it from the body."""
        return {}

    @abstractmethod
    def error_from(self, error: BaseException) -> GatewayError | None:
        """
        :param error: What a model call through the gateway raised.
        :return: The gateway's own status and message, or None when the error is not the gateway's answer.
        """

    @staticmethod
    def _envelope_error(error: BaseException) -> GatewayError | None:
        """
        The gateway's answer as the LiteLLM SDK raises it: the envelope's ``error`` object is kept as ``body``. Its
        ``.response`` has no body and its ``.message`` is prefixed by the SDK (gateway-verification.md 14).
        :return: The status and the gateway's own message, or None without a body (no gateway answer).
        """
        body, status = getattr(error, "body", None), getattr(error, "status_code", None)
        if isinstance(body, dict) and body.get("message") and isinstance(status, int):
            return GatewayError(status, str(body["message"]))
        return None

    # admin

    def startup_check(self) -> None:
        """Checks the gateway at startup, and may narrow ``instance_capabilities``."""

    def alias_for(self, user_id: str) -> str:
        """The user's key alias: user ids hold characters (``|``, ``:``, ``/``) gateways may not accept in a name."""
        return "ak-" + hashlib.sha256(user_id.encode()).hexdigest()[:32]

    def validate_duration(self, duration: str) -> None:
        """
        :raises ValueError: If the gateway cannot take ``duration`` as a budget period.
        """

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        """Creates the user's key with the value Agent Kernel generated. Idempotent for the same ``key``."""
        raise UnsupportedCapabilityError(f"{type(self).__name__} cannot create per-user keys")

    def converge_user_key(self, user_id: str, key: str) -> None:
        """Removes duplicate records of an active key, on a gateway whose create can duplicate one."""

    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget:
        raise UnsupportedCapabilityError(f"{type(self).__name__} cannot set per-user budgets")

    def current_budget(self, user_id: str, key: str) -> Budget | None:
        """The budget the gateway holds for the user, when it can say."""
        return None

    def revoke_user_key(self, user_id: str) -> None:
        raise UnsupportedCapabilityError(f"{type(self).__name__} cannot revoke per-user keys")

    def revoke_key_value(self, user_id: str, key: str) -> None:
        """Revokes the user's key only if it is ``key``: another key under the user's alias is left alone. A key already
        gone is not an error."""
        raise UnsupportedCapabilityError(f"{type(self).__name__} cannot revoke per-user keys")

    def fetch_usage(self, query: UsageQuery) -> UsageReport:
        raise UnsupportedCapabilityError(f"{type(self).__name__} cannot read usage back")

    def close(self) -> None:
        self._admin.close()

    def _request(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        accept: frozenset[int] = frozenset(),
        redact: Iterable[str] = (),
        error: type[GatewayAdminError] = GatewayAdminError,
        **kwargs: Any,
    ) -> httpx.Response:
        """
        Sends one admin call.
        :param operation: What the call does, for the error.
        :param accept: Non-2xx statuses the adapter handles itself; returned, not raised.
        :param redact: Values the call carried that must not reach the error's detail, such as a user key.
        :param error: The GatewayAdminError subclass raised, such as UsageRetrievalError for a usage read.
        :param kwargs: Passed to ``httpx.Client.request``.
        :raises GatewayAdminError: On no answer, or a non-2xx answer outside ``accept``.
        """
        redact = tuple(redact)
        try:
            response = self._admin.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise error(operation, None, self._redact(f"{type(e).__name__}: {e}", redact)) from None
        if response.status_code not in accept:
            self._raise_for_status(operation, response, redact, error)
        return response

    def _raise_for_status(
        self,
        operation: str,
        response: httpx.Response,
        redact: Iterable[str] = (),
        error: type[GatewayAdminError] = GatewayAdminError,
    ) -> None:
        """
        Turns a non-2xx answer into a GatewayAdminError whose detail has every key redacted. Does not log: the
        component that gives up on the error does.
        :raises GatewayAdminError: On a non-2xx answer.
        """
        if response.is_success:
            return
        raise error(operation, response.status_code, self._redact(self._detail(response), redact))

    @contextmanager
    def _reading(self, operation: str, status: int, error: type[GatewayAdminError] = GatewayAdminError) -> Iterator[None]:
        """
        Parses a 2xx answer. One that does not parse is the gateway's failure, never the caller's ValueError, which
        the routes answer as 400.
        :param status: The status of the answer being read.
        :raises GatewayAdminError: ``error``, when the answer is not the shape the adapter reads.
        """
        try:
            yield
        except (ValueError, KeyError, TypeError, AttributeError, decimal.InvalidOperation) as e:
            raise error(operation, status, self._redact(f"unreadable answer: {type(e).__name__}: {e}", ())) from None

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        """
        The gateway's own message: ``{"error": {"message"}}``, ``{"error": "..."}`` or ``{"detail": ...}``; a body
        that is not JSON as its text (Agentgateway answers errors in plain text); else the reason phrase.
        """
        try:
            body = response.json()
        except ValueError:
            return response.text.strip() or response.reason_phrase
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict) and error.get("message"):
                return str(error["message"])
            if isinstance(error, str) and error:
                return error
            if body.get("detail"):
                return str(body["detail"])
        return response.reason_phrase

    def _redact(self, text: str, values: Iterable[str]) -> str:
        """Replaces the admin key and ``values`` in an error detail, then cuts it at ``_DETAIL_LIMIT`` characters."""
        # Spans are found in the original text and merged, so a key inside another key is redacted whole.
        spans: list[list[int]] = []
        for value in filter(None, (self._admin_key, *values)):
            start = text.find(value)
            while start != -1:
                spans.append([start, start + len(value)])
                start = text.find(value, start + 1)
        merged: list[list[int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        for start, end in reversed(merged):
            text = text[:start] + self._REDACTED + text[end:]
        return text[: self._DETAIL_LIMIT]


class LLMGatewayFactory:
    """Builds the configured gateway and checks the configuration against what it can do."""

    _log = logging.getLogger("ak.cost.gateway")

    @classmethod
    def create(
        cls,
        config: "_CostConfig",
        *,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> LLMGateway:
        """
        :param config: The ``cost`` block.
        :param secrets: As LLMGateway.
        :param transport: As LLMGateway.
        :return: The gateway.
        :raises AKConfigError: For a type that does not resolve to an LLMGateway, or a configuration it cannot serve.
        """
        gateway_type = config.gateway.type
        gateway_class: type[LLMGateway]
        if gateway_type == "litellm":
            with require_extra("cost", "cost.gateway.type: litellm"):
                from .litellm import LiteLLMGateway

            gateway_class = LiteLLMGateway
        elif gateway_type == "agentgateway":
            with require_extra("cost", "cost.gateway.type: agentgateway"):
                from .agentgateway import AgentgatewayGateway

            gateway_class = AgentgatewayGateway
        else:
            gateway_class = resolve_dotted(gateway_type, base=LLMGateway)
        gateway = gateway_class(config.gateway, secrets=secrets, transport=transport)
        try:
            cls._check(config, gateway)
        except AKConfigError:
            gateway.close()
            raise
        if ServiceHttp.is_plain_to_another_host(gateway.admin_address):
            # Not refused: a mesh or a tunnel may encrypt the hop, which nothing here can see.
            cls._log.warning(
                "cost.gateway admin address is plain http to another host: the admin key and user keys travel unencrypted "
                "unless the network between them encrypts. Use https outside development"
            )
        return gateway

    @staticmethod
    def _check(config: "_CostConfig", gateway: LLMGateway) -> None:
        """
        :raises AKConfigError: For a configuration the gateway cannot serve.
        """
        gateway_type, capabilities = config.gateway.type, gateway.instance_capabilities
        if not capabilities.user_keys:
            raise AKConfigError(f"cost.gateway.type '{gateway_type}' cannot create per-user keys, which cost management needs")
        default = config.budget.default
        if default is not None:
            if not capabilities.user_budgets:
                raise AKConfigError(f"cost.budget.default is set, but cost.gateway.type '{gateway_type}' cannot set per-user budgets")
            try:
                gateway.validate_duration(default.duration)
            except ValueError as e:
                raise AKConfigError(f"cost.budget.default.duration '{default.duration}' is not a budget period the gateway takes: {e}") from e
