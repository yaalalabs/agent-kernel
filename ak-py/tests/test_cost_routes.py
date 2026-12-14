"""Cost management's REST routes (#954, spec.md "REST routes"), through RESTAPI.build_app with the static provider."""

from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

import pytest
from fastapi.testclient import TestClient

from agentkernel.api.http import RESTAPI
from agentkernel.core.config import AKConfig, _CostConfig
from agentkernel.core.util.error_util import GatewayAdminError, GatewayError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import (
    BudgetChange,
    BudgetChangeAuthorizer,
    CostManager,
    CostRESTRequestHandler,
    GatewayCapabilities,
    InMemoryUserKeyStore,
    LLMGateway,
    UsageRetrievalError,
)
from agentkernel.cost.model import ModelUsage, UsageReport, UserKey
from agentkernel.identity.authz.base import Decision
from agentkernel.identity.errors import CredentialError

ALICE = "static|alice"
AUTH = {"Authorization": "Bearer alice-secret"}
START = datetime(2026, 11, 1, tzinfo=UTC)


class _Gateway(LLMGateway):
    """Budgets and user/session usage filters, recorded; three rows of alice's usage, two to a page."""

    capabilities = GatewayCapabilities(user_keys=True, user_budgets=True, usage_filters=frozenset({"user", "session"}))
    built: list["_Gateway"] = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: list[tuple] = []
        self.fail: dict[str, Exception] = {}
        _Gateway.built.append(self)

    def _record(self, name, *args):
        self.calls.append((name, *args))
        if name in self.fail:
            raise self.fail[name]

    def route(self, model):
        return model, self._config.base_url

    def attribution_headers(self, attribution):
        return {}

    def error_from(self, error) -> GatewayError | None:
        return None

    def validate_duration(self, duration):
        if not duration.endswith("d"):
            raise ValueError("a duration is a number of days, such as 30d")

    def create_user_key(self, user_id, budget, key):
        self._record("create", user_id)
        return UserKey(key=key, alias=self.alias_for(user_id))

    def update_budget(self, user_id, budget, key):
        self._record("update", user_id, budget)
        return budget

    def fetch_usage(self, query):
        self._record("fetch", query)
        rows = [
            ModelUsage(user_id=ALICE, session_id="s1", input_tokens=10, currency="USD", timestamp=query.start + timedelta(minutes=i))
            for i in range(3)
            if query.user_id == ALICE and query.session_id in (None, "s1")
        ]
        offset = int(query.position or 0)
        page = rows[offset : offset + 2]
        return UsageReport.from_rows(query, "USD", page, str(offset + 2) if offset + 2 < len(rows) else None)


class _Allow(BudgetChangeAuthorizer):
    async def authorize(self, principal, change: BudgetChange) -> Decision:
        return Decision(allowed=True)


class _Deny(BudgetChangeAuthorizer):
    async def authorize(self, principal, change: BudgetChange) -> Decision:
        return Decision(allowed=False, reason="only ops may raise budgets")


class _Broken(BudgetChangeAuthorizer):
    async def authorize(self, principal, change: BudgetChange) -> Decision:
        raise RuntimeError("policy service down")


class _NoBudgets(_Gateway):
    capabilities = GatewayCapabilities(user_keys=True, usage_filters=frozenset({"user"}))


def _cost(gateway="_Gateway", authorizer="_Allow") -> _CostConfig:
    budget = {"authorizer": f"{__name__}.{authorizer}"} if authorizer else {}
    return _CostConfig.model_validate({"gateway": {"type": f"{__name__}.{gateway}", "base_url": "http://gw:4000"}, "budget": budget})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    CostManager.reset()
    _Gateway.built.clear()
    InMemoryUserKeyStore._entries.clear()
    monkeypatch.setattr(AKConfig.get(), "cost", _cost())
    yield
    CostManager.reset()
    InMemoryUserKeyStore._entries.clear()


@pytest.fixture
def api(static_identity):
    return TestClient(RESTAPI.build_app(handlers=[CostRESTRequestHandler()]))


@pytest.fixture
def gateway(api):
    return CostManager.get().gateway


def _put(api, **body):
    return api.put("/api/v1/cost/budgets", json={"user_id": ALICE, "max_budget": 20, "duration": "30d"} | body, headers=AUTH)


class TestBudgets:
    def test_a_change_provisions_the_user_and_updates_the_budget(self, api, gateway):
        response = _put(api)
        assert response.status_code == 200 and response.json() == {"user_id": ALICE, "max_budget": 20.0, "duration": "30d"}
        assert [call[0] for call in gateway.calls] == ["create", "update"]
        key = CostManager.get().keys.known_key(ALICE)
        assert key and key not in response.text

    def test_a_bad_duration_is_400(self, api):
        assert _put(api, duration="1mo").status_code == 400

    def test_no_credential_is_401(self, api):
        assert api.put("/api/v1/cost/budgets", json={"user_id": ALICE, "max_budget": 20, "duration": "30d"}).status_code == 401

    @pytest.mark.parametrize(
        "authorizer, detail",
        [(None, "Budget changes are not enabled"), ("_Deny", "only ops may raise budgets"), ("_Broken", "Budget change could not be authorized")],
    )
    def test_a_refusal_is_403_and_provisions_nobody(self, static_identity, monkeypatch, authorizer, detail):
        monkeypatch.setattr(AKConfig.get(), "cost", _cost(authorizer=authorizer))
        api = TestClient(RESTAPI.build_app(handlers=[CostRESTRequestHandler()]))
        response = _put(api)
        assert (response.status_code, response.json()["detail"]) == (403, detail)
        assert not CostManager.get().gateway.calls

    def test_a_gateway_without_budgets_is_404(self, static_identity, monkeypatch):
        monkeypatch.setattr(AKConfig.get(), "cost", _cost(gateway="_NoBudgets"))
        api = TestClient(RESTAPI.build_app(handlers=[CostRESTRequestHandler()]))
        assert _put(api).status_code == 404

    def test_no_cost_block_is_404(self, api, monkeypatch):
        CostManager.reset()
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        response = _put(api)
        assert (response.status_code, response.json()["detail"]) == (404, "Cost management is not configured")

    def test_a_gateway_failure_is_a_bare_500(self, api, gateway):
        gateway.fail["update"] = GatewayAdminError("update budget", 502, "upstream said sk-secret")
        response = _put(api)
        assert (response.status_code, response.json()) == (500, {"error": "Internal server error"})

    def test_a_stored_key_that_does_not_decrypt_is_a_bare_500(self, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        async def unreadable(*args: Any, **kwargs: Any) -> NoReturn:
            raise CredentialError("stored credential could not be decrypted")

        monkeypatch.setattr(CostManager.get().keys, "akey_for", unreadable)
        response = _put(api)
        assert (response.status_code, response.json()) == (500, {"error": "Internal server error"})

    def test_another_key_store_failure_is_a_bare_500_without_its_text(self, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        async def unreachable(*args: Any, **kwargs: Any) -> NoReturn:
            raise ConnectionError("redis://user:password@cache.internal:6379 is unreachable")

        monkeypatch.setattr(CostManager.get().keys, "akey_for", unreachable)
        response = _put(api)
        assert (response.status_code, response.json()) == (500, {"error": "Internal server error"})
        assert "password" not in response.text


class TestUsage:
    def _get(self, api, **params):
        return api.get("/api/v1/cost/usage", params=params, headers=AUTH)

    def test_it_is_scoped_to_the_caller(self, api, gateway):
        response = self._get(api, start=START.isoformat(), end=(START + timedelta(days=1)).isoformat())
        assert response.status_code == 200 and len(response.json()["rows"]) == 2
        (query,) = [call[1] for call in gateway.calls if call[0] == "fetch"]
        assert query.user_id == ALICE

    def test_another_users_usage_is_403(self, api, gateway):
        assert self._get(api, user_id="static|bob").status_code == 403
        assert not gateway.calls

    def test_naming_yourself_is_fine(self, api):
        assert self._get(api, user_id=ALICE).status_code == 200

    def test_another_users_session_yields_nothing(self, api):
        assert self._get(api, session_id="bobs-session").json()["rows"] == []

    def test_a_filter_the_gateway_cannot_apply_is_400(self, api):
        assert self._get(api, request_id="req-1").status_code == 400

    def test_the_default_window_is_this_month(self, api, gateway):
        before = datetime.now(UTC)
        self._get(api)
        query = gateway.calls[-1][1]
        assert query.start == before.replace(day=1, hour=0, minute=0, second=0, microsecond=0) and query.end >= before

    def test_the_limit_is_clamped(self, api, gateway):
        self._get(api, limit="100000")
        assert gateway.calls[-1][1].limit == 200

    @pytest.mark.parametrize("params", [{"cursor": "not-a-cursor"}, {"limit": "many"}, {"start": "yesterday"}])
    def test_a_malformed_parameter_is_400(self, api, params):
        assert self._get(api, **params).status_code == 400

    def test_the_cursor_keeps_the_first_pages_window_and_the_user_filter(self, api, gateway):
        end = START + timedelta(days=1)
        first = self._get(api, start=START.isoformat(), end=end.isoformat()).json()
        second = self._get(api, start=(START + timedelta(days=5)).isoformat(), cursor=first["next_cursor"]).json()
        query = gateway.calls[-1][1]
        assert (query.start, query.end, query.user_id) == (START, end, ALICE)
        assert len(second["rows"]) == 1 and second["next_cursor"] is None

    def test_no_cost_block_is_404(self, api, monkeypatch):
        CostManager.reset()
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        assert self._get(api).status_code == 404

    def test_a_failed_read_is_a_bare_500(self, api, gateway):
        gateway.fail["fetch"] = UsageRetrievalError("fetch usage", 500, "database is down")
        response = self._get(api)
        assert (response.status_code, response.json()) == (500, {"error": "Internal server error"})


class TestMounting:
    def test_without_an_identity_block_it_refuses(self, monkeypatch):
        from agentkernel.identity import IdentityProviderFactory

        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: None))
        with pytest.raises(AKConfigError, match="identity block"):
            CostRESTRequestHandler()
