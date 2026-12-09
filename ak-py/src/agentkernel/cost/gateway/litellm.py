"""LiteLLM Proxy as the LLM gateway (#954, spec.md "LiteLLMGateway"). Shapes verified against LiteLLM 1.105.7."""

import hashlib
import json
import re
from datetime import UTC, datetime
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


class LiteLLMGateway(LLMGateway):
    """Per-user budgets live on LiteLLM's user; each user has one key Agent Kernel generates, named by its alias."""

    capabilities = GatewayCapabilities(user_keys=True, user_budgets=True, usage_filters=frozenset({"user", "session"}))

    _DURATION: ClassVar[re.Pattern] = re.compile(r"\d+(s|m|h|d|w|mo)")
    _DATE_FORMAT: ClassVar[str] = "%Y-%m-%d %H:%M:%S"
    _CUSTOM_KEYS_OFF: ClassVar[str] = "general_settings.disable_custom_api_keys must be false: Agent Kernel generates each user's key value"

    def __init__(
        self,
        config: "_CostGatewayConfig",
        *,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(config, secrets=secrets, transport=transport)
        if not self._admin_key:
            # Every admin route needs the master key; without it provisioning fails on the first user, not at startup.
            self.close()
            raise AKConfigError(f"cost.gateway: LiteLLM needs an admin key: set admin_key, or the secret '{config.admin_key_key}'")

    def route(self, model: str) -> tuple[str, str]:
        return f"litellm_proxy/{model}", self._config.base_url

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        headers = {}
        if attribution.session_id:
            # The header alone sets the session under both `missing_session_id` values (gateway-verification.md 1-3).
            headers["x-litellm-session-id"] = attribution.session_id
        ids = {"ak_agent_id": attribution.agent_id, "ak_request_id": attribution.request_id}
        metadata = {name: value for name, value in ids.items() if value}
        if metadata:
            headers["x-litellm-spend-logs-metadata"] = json.dumps(metadata)
        return headers

    def error_from(self, error: BaseException) -> GatewayError | None:
        return self._envelope_error(error)

    def validate_duration(self, duration: str) -> None:
        if not self._DURATION.fullmatch(duration):
            raise ValueError("LiteLLM takes a number followed by s, m, h, d, w or mo, such as 30d or 1mo")

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        alias = self.alias_for(user_id)
        self._create_user(user_id, budget)
        try:
            response = self._request(
                "create user key",
                "POST",
                "/key/generate",
                json={"user_id": user_id, "key_alias": alias, "key": key},
                accept=frozenset({400}),
                redact=(key,),
            )
        except GatewayAdminError as e:
            # LiteLLM refusing a key value it did not generate (key_management_endpoints.py:490-503).
            if e.status_code != 403 or "custom api key" not in e.detail.lower():
                raise
            raise GatewayAdminError(e.operation, e.status_code, f"{e.detail}. {self._CUSTOM_KEYS_OFF}") from None
        # The key row is an upsert with an empty update, so a re-send never fails on the token, and a 200 leaves a
        # token another user holds as it is; a 400 is the alias already taken. Either way the key is this user's only
        # when LiteLLM holds it active for them (gateway-verification.md 6).
        if not self._holds(user_id, key):
            if response.status_code == 400:
                detail = self._detail(response)
                if "already exists" in detail:
                    detail = f"{detail}. LiteLLM does not hold this key active for {alias}; revoke the user's key to recover"
            else:
                detail = f"LiteLLM does not hold this key active for {alias}"
            raise GatewayAdminError("create user key", response.status_code, self._redact(detail, (key,)))
        return UserKey(key=key, alias=alias)

    def _create_user(self, user_id: str, budget: Budget | None) -> None:
        body: dict[str, Any] = {"user_id": user_id, "auto_create_key": False}
        if budget is not None:
            body |= {"max_budget": budget.max_budget, "budget_duration": budget.duration}
        response = self._request("create user", "POST", "/user/new", json=body, accept=frozenset({409}))
        if response.status_code == 409 and "already exists" not in self._detail(response):
            self._raise_for_status("create user", response)

    def _holds(self, user_id: str, key: str) -> bool:
        """Whether LiteLLM holds ``key`` active for this user. Asked by the key's hash, so the value is in no URL or log."""
        digest = hashlib.sha256(key.encode()).hexdigest()
        response = self._request("look up user key", "GET", "/key/info", params={"key": digest}, accept=frozenset({404}))
        with self._reading("look up user key", response.status_code):
            info = (response.json().get("info") or {}) if response.status_code == 200 else {}
            return info.get("status") == "active" and info.get("user_id") == user_id

    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget:
        body = {"user_id": user_id, "max_budget": budget.max_budget, "budget_duration": budget.duration}
        self._request("update budget", "POST", "/user/update", json=body)
        return budget

    def current_budget(self, user_id: str, key: str) -> Budget | None:
        response = self._request("read budget", "GET", "/user/info", params={"user_id": user_id}, accept=frozenset({404}))
        with self._reading("read budget", response.status_code):
            info = (response.json().get("user_info") or {}) if response.status_code == 200 else {}
            if info.get("max_budget") is None or not info.get("budget_duration"):
                return None
            return Budget(max_budget=info["max_budget"], duration=info["budget_duration"])

    def revoke_user_key(self, user_id: str) -> None:
        # A key already gone is not an error: this is the operator's recovery.
        self._request("revoke user key", "POST", "/key/delete", json={"key_aliases": [self.alias_for(user_id)]}, accept=frozenset({404}))

    def revoke_key_value(self, user_id: str, key: str) -> None:
        # By the key's hash, which /key/delete takes as well as the key, so the value is in no request.
        digest = hashlib.sha256(key.encode()).hexdigest()
        self._request("revoke user key", "POST", "/key/delete", json={"keys": [digest]}, accept=frozenset({404}), redact=(key,))

    def fetch_usage(self, query: UsageQuery) -> UsageReport:
        if query.request_id:
            raise UnsupportedCapabilityError("LiteLLM cannot filter usage by request id")
        page = int(query.position or 1)  # a tampered cursor is a ValueError, which the routes answer as 400
        if page < 1:
            raise ValueError("Invalid usage cursor")
        params: dict[str, Any] = {
            # LiteLLM's bounds are inclusive at second precision; rows outside [start, end) are dropped below.
            "start_date": query.start.strftime(self._DATE_FORMAT),
            "end_date": query.end.strftime(self._DATE_FORMAT),
            "page": page,
            "page_size": query.limit,
            "sort_by": "startTime",
            "sort_order": "asc",
        }
        if query.user_id:
            params["user_id"] = query.user_id
        if query.session_id:
            params["session_id"] = query.session_id
        response = self._request("fetch usage", "GET", "/spend/logs/v2", params=params, error=UsageRetrievalError)
        with self._reading("fetch usage", response.status_code, UsageRetrievalError):
            body = response.json()
            data, total_pages = body["data"], body["total_pages"]
            if not isinstance(data, list):
                raise TypeError(f"data is a {type(data).__name__}, not a list")
            if not isinstance(total_pages, int) or isinstance(total_pages, bool) or total_pages < 0:
                raise ValueError(f"total_pages is {total_pages!r}, not a nonnegative integer")
            rows = [row for row in map(self._row, data) if query.start <= row.timestamp < query.end]
            next_position = str(page + 1) if page < total_pages else None
        return UsageReport.from_rows(query, "USD", rows, next_position)

    @classmethod
    def _row(cls, row: dict[str, Any]) -> ModelUsage:
        """One spend-log row (``proxy/schema.prisma`` LiteLLM_SpendLogs)."""
        metadata = row.get("metadata") or {}
        ak = (metadata.get("spend_logs_metadata") if isinstance(metadata, dict) else None) or {}
        spend = row.get("spend")
        return ModelUsage(
            user_id=row.get("user") or None,
            session_id=row.get("session_id"),
            agent_id=ak.get("ak_agent_id"),
            request_id=ak.get("ak_request_id"),
            model=row.get("model_group") or row.get("model"),
            input_tokens=row.get("prompt_tokens"),
            output_tokens=row.get("completion_tokens"),
            cost=None if spend is None else Decimal(str(spend)),
            currency="USD",
            timestamp=cls._utc(row["startTime"]),
        )

    @staticmethod
    def _utc(value: str) -> datetime:
        # LiteLLM stores UTC; a timestamp without an offset is read as UTC.
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
