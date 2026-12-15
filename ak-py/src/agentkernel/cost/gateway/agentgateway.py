"""Agentgateway as the LLM gateway (#954, spec.md "AgentgatewayGateway"). Shapes verified against Agentgateway 1.8.1."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

import httpx

from ...core.util.error_util import GatewayAdminError, GatewayError
from ...core.util.factory import AKConfigError
from ...secret import SecretManager
from ..errors import UnsupportedCapabilityError, UsageRetrievalError
from ..model import Attribution, Budget, ModelUsage, UsageQuery, UsageReport, UserKey
from .base import GatewayCapabilities, LLMGateway

if TYPE_CHECKING:  # pragma: no cover
    from ...core.config import _CostGatewayConfig


class AgentgatewayGateway(LLMGateway):
    """Each user's key is an ``llm.apiKey`` record named by its alias, holding the user and the budget.

    The admin API needs ``storage.mode: hybrid`` and an ``llm.policies.apiKey`` block; it takes no credential, so its
    port must stay off any network untrusted callers can reach. No admin key is read or sent: ``admin_key`` is ignored
    with a warning, and the secret ``admin_key_key`` names is never read.
    """

    capabilities = GatewayCapabilities(user_keys=True, user_budgets=True, usage_filters=frozenset({"user", "session", "request"}))
    takes_admin_key = False

    _KEYS: ClassVar[str] = "/api/config/resources/llm.apiKey"
    _LOGS: ClassVar[str] = "/api/logs/search"
    _BUDGET_NAME: ClassVar[str] = "ak-budget"
    _TESTED_VERSION: ClassVar[str] = "1.8.1"
    _DURATION: ClassVar[re.Pattern] = re.compile(r"\d+(s|m|h|d)")
    # query field -> (usage filter, the log attribute it matches)
    _FILTERS: ClassVar[dict[str, tuple[str, str]]] = {
        "user_id": ("user", "agentgateway.user"),
        "session_id": ("session", "agentgateway.session"),
        "request_id": ("request", "ak.request_id"),
    }
    _NO_LOG_STORE: ClassVar[str] = "request log storage is not running"

    _checked: bool = False

    def __init__(
        self,
        config: "_CostGatewayConfig",
        *,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not config.admin_url:
            # base_url's port serves the admin routes only behind the UI login (gateway-verification.md 12).
            raise AKConfigError("cost.gateway.admin_url is required for Agentgateway: its admin port, e.g. http://agentgateway:15000")
        super().__init__(config, secrets=secrets, transport=transport)

    # model calls

    def route(self, model: str) -> tuple[str, str]:
        return f"openai/{model}", self._config.base_url.rstrip("/").removesuffix("/v1") + "/v1"

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        # The operator maps these to agentgateway.session, agentgateway.group and ak.request_id; the user comes from
        # the key's metadata.user.
        ids = {"x-ak-session-id": attribution.session_id, "x-ak-agent-id": attribution.agent_id, "x-ak-request-id": attribution.request_id}
        return {name: value for name, value in ids.items() if value}

    def error_from(self, error: BaseException) -> GatewayError | None:
        return self._envelope_error(error)

    def validate_duration(self, duration: str) -> None:
        if not self._DURATION.fullmatch(duration):
            raise ValueError("Agentgateway takes a number followed by s, m, h or d, such as 720h or 30d")

    # startup

    def startup_check(self) -> None:
        """Refuses a gateway without the apiKey policy; narrows usage when its log store is off. Unreachable is logged
        and checked again on the first admin call."""
        try:
            self._ensure_checked()
        except GatewayAdminError as e:
            if e.status_code is not None:
                raise
            self._log.error(f"Agentgateway admin API at {self.admin_address} is unreachable; checked again on the first admin call: {e.detail}")

    def _ensure_checked(self) -> None:
        if self._checked:
            return
        try:
            self._request("check key policy", "GET", self._KEYS)
        except GatewayAdminError as e:
            if e.status_code == 409 and "llm.policies.apiKey" in e.detail:
                raise AKConfigError("cost.gateway: Agentgateway refuses runtime keys without an llm.policies.apiKey block in its config") from None
            raise
        try:
            self._request("check usage store", "POST", self._LOGS, json={"limit": 1})
        except GatewayAdminError as e:
            if e.status_code is None:
                raise
            if self._NO_LOG_STORE in e.detail:
                self._instance_capabilities = self._instance_capabilities.derive(usage_filters=frozenset())
                self._log.warning("Agentgateway has no request log store, so usage cannot be read back. Configure its database to read usage")
            else:
                # The probe only narrows usage; any other answer must not stop key provisioning. A usage read reports it.
                self._log.warning(f"Agentgateway's usage store could not be checked ({e.status_code}): {e.detail}")
        self._checked = True

    # keys and budgets

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        # Every collection PUT creates a new record, whatever it matches (gateway-verification.md 8): create only
        # when the alias has none, then converge, so concurrent senders all end on one record.
        self._ensure_checked()
        alias = self.alias_for(user_id)
        if not self._records(alias):
            self._request("create user key", "PUT", self._KEYS, json={"resources": [{"value": self._value(user_id, key, budget)}]}, redact=(key,))
        self.converge_user_key(user_id, key)
        return UserKey(key=key, alias=alias)

    def converge_user_key(self, user_id: str, key: str) -> None:
        """Deletes every record for the user's alias that holds ``key``, but the oldest. Duplicates split the budget
        counter. A record holding another key is left for ``revoke_user_key``."""
        self._ensure_checked()
        alias = self.alias_for(user_id)
        # shortcut: assumes a PUT is visible to the next GET (hybrid storage, verified on 1.8.1); re-verify against a
        # live gateway if its config writes become asynchronous.
        kept, *others = self._records(alias) or [None]
        if kept is None:
            raise GatewayAdminError("converge user key", None, f"Agentgateway holds no key record for {alias}")
        if kept["value"].get("key") != key:
            raise GatewayAdminError("converge user key", None, f"Agentgateway holds a different key for {alias}; revoke the user's key to recover")
        for duplicate in others:
            if duplicate["value"].get("key") == key:
                # Another sender may delete the same duplicate: a 404 is success. Same key value, so not a revoke.
                self._request("converge user key", "DELETE", f"{self._KEYS}/{duplicate['id']}", accept=frozenset({404}))

    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget:
        # An update replaces the whole record, so the key value is sent again. Keeping the budget's name and window
        # keeps the usage counted so far.
        record = self._kept(user_id)
        if record["value"].get("key") != key:
            # The key was rotated since the caller read it: writing it back would replace the new key with the old.
            alias = self.alias_for(user_id)
            raise GatewayAdminError("update budget", None, f"Agentgateway holds a different key for {alias}; read the user's key again")
        self._request("update budget", "PUT", f"{self._KEYS}/{record['id']}", json={"value": self._value(user_id, key, budget)}, redact=(key,))
        return budget

    def current_budget(self, user_id: str, key: str) -> Budget | None:
        # The record holds what was set (`window.rolling`); /api/budgets/status gives the window in milliseconds.
        self._ensure_checked()
        records = self._records(self.alias_for(user_id))
        with self._reading("read budget", 200):
            for entry in (records[0]["value"].get("budgets") or []) if records else []:
                duration = (entry.get("window") or {}).get("rolling")
                if entry.get("name") == self._BUDGET_NAME and duration:
                    return Budget(max_budget=entry["limit"]["amount"], duration=duration)
        return None

    def revoke_user_key(self, user_id: str) -> None:
        self._ensure_checked()
        for record in self._records(self.alias_for(user_id)):
            self._request("revoke user key", "DELETE", f"{self._KEYS}/{record['id']}", accept=frozenset({404}))

    def revoke_key_value(self, user_id: str, key: str) -> None:
        self._ensure_checked()
        for record in self._records(self.alias_for(user_id)):
            if record["value"].get("key") == key:
                self._request("revoke user key", "DELETE", f"{self._KEYS}/{record['id']}", accept=frozenset({404}))

    def _records(self, alias: str) -> list[dict[str, Any]]:
        """The ``llm.apiKey`` records named ``alias``, oldest first."""
        # shortcut: lists the whole llm.apiKey collection per call (1.8.1 has no name filter and no paging); switch to
        # a server-side filter if Agentgateway adds one.
        response = self._request("list user keys", "GET", self._KEYS)
        with self._reading("list user keys", response.status_code):
            resources = response.json().get("resources") or []
            records = [r for r in resources if ((r.get("value") or {}).get("metadata") or {}).get("name") == alias]
            return sorted(records, key=self._created)

    @staticmethod
    def _created(record: dict[str, Any]) -> tuple[str, str, str]:
        # Trailing zeros are trimmed from the fraction, so "…13.15Z" sorts before "…13.1Z" as one string; split
        # off the fraction without the Z and each part compares in order.
        stamp, _, fraction = (record.get("createdAt") or "").rstrip("Z").partition(".")
        return stamp, fraction, str(record.get("id"))

    def _kept(self, user_id: str) -> dict[str, Any]:
        self._ensure_checked()
        alias = self.alias_for(user_id)
        records = self._records(alias)
        if not records:
            raise GatewayAdminError("update budget", None, f"Agentgateway holds no key record for {alias}")
        return records[0]

    def _value(self, user_id: str, key: str, budget: Budget | None) -> dict[str, Any]:
        value: dict[str, Any] = {"key": key, "metadata": {"name": self.alias_for(user_id), "user": user_id}}
        if budget is not None:
            value["budgets"] = [
                {
                    "name": self._BUDGET_NAME,
                    "limit": {"unit": "USD", "amount": budget.max_budget},
                    "window": {"rolling": budget.duration},
                    "onBudgetExceeded": "Block",
                }
            ]
        return value

    # usage

    def fetch_usage(self, query: UsageQuery) -> UsageReport:
        try:
            self._ensure_checked()
        except GatewayAdminError as e:
            # A usage read fails as a usage read; the check stays pending, so the next call tries it again.
            raise UsageRetrievalError(e.operation, e.status_code, e.detail) from None
        filters = {}
        for field, (usage_filter, attribute) in self._FILTERS.items():
            value = getattr(query, field)
            if value:
                if usage_filter not in self.instance_capabilities.usage_filters:  # narrowed: the log store is off
                    raise UnsupportedCapabilityError(f"Agentgateway cannot filter usage by {usage_filter}: its request log store is off")
                filters[attribute] = value
        body: dict[str, Any] = {
            "timeRange": {"from": query.start.isoformat(), "to": query.end.isoformat()},  # `to` is exclusive
            "filters": {"attributes": filters},
            "includeAttributes": True,
            "limit": query.limit,
        }
        if query.position:
            body["cursor"] = query.position
        try:
            response = self._request("fetch usage", "POST", self._LOGS, json=body, error=UsageRetrievalError)
        except UsageRetrievalError as e:
            if e.status_code != 422:
                raise
            # The logs API is undocumented and its request types deny unknown fields: a 422 means it changed.
            detail = f"{e.detail}. The logs API changed: Agent Kernel is tested with Agentgateway {self._TESTED_VERSION}"
            raise UsageRetrievalError(e.operation, 422, detail) from None
        with self._reading("fetch usage", response.status_code, UsageRetrievalError):
            answer = response.json()
            rows = [self._row(log) for log in answer["logs"]]
            next_position = answer.get("nextCursor")
            if next_position is not None and not isinstance(next_position, str):
                raise TypeError(f"nextCursor is a {type(next_position).__name__}, not a string")
            next_position = next_position or None
        return UsageReport.from_rows(query, "USD", rows, next_position)

    @staticmethod
    def _row(log: dict[str, Any]) -> ModelUsage:
        """One request-log row (``log_store.rs`` LogEntry). It has no cached-token count."""
        attributes = log.get("attributes") or {}
        usage = log.get("usage") or {}
        cost = log.get("cost")
        return ModelUsage(
            user_id=attributes.get("agentgateway.user"),
            session_id=attributes.get("agentgateway.session"),
            agent_id=attributes.get("agentgateway.group"),
            request_id=attributes.get("ak.request_id"),
            model=(log.get("genAi") or {}).get("requestModel"),
            input_tokens=usage.get("inputTokens"),
            output_tokens=usage.get("outputTokens"),
            cost=None if cost is None else Decimal(str(cost)),
            currency="USD",
            timestamp=log["completedAt"],
        )
