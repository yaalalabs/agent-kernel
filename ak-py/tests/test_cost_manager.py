"""The cost manager (#954, spec.md "Cost manager"): built once from the cost block, usage reads, budget changes."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest

from agentkernel.core.config import AKConfig, _CostConfig
from agentkernel.core.model import Principal
from agentkernel.core.util.error_util import GatewayAdminError, GatewayError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.core.util.pagination import MAX_PAGE_SIZE
from agentkernel.cost import (
    Budget,
    BudgetChange,
    BudgetChangeAuthorizer,
    CostManager,
    GatewayCapabilities,
    InMemoryUserKeyStore,
    LLMGateway,
    UnsupportedCapabilityError,
    UsageRetrievalError,
)
from agentkernel.cost.model import UsageReport, UserKey
from agentkernel.identity.authz.base import Decision
from agentkernel.identity.errors import CredentialError

ADMIN = Principal(subject="ops", provider="static", namespace="static", roles=["cost-admin"])
ALICE = "https://issuer.example|alice"
NEW = Budget(max_budget=20, duration="30d")
GATEWAY = f"{__name__}._RecordingGateway"


class _RecordingGateway(LLMGateway):
    """A gateway with no admin API: every call is recorded on the class, which the factory builds."""

    capabilities = GatewayCapabilities(user_keys=True, user_budgets=True, usage_filters=frozenset({"user", "session"}))
    built: list["_RecordingGateway"] = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: list[tuple] = []
        self.budgets: dict[str, Budget] = {}
        self.fail: dict[str, Exception] = {}
        self.closed = False
        _RecordingGateway.built.append(self)

    def _record(self, name: str, *args) -> None:
        self.calls.append((name, *args))
        if name in self.fail:
            raise self.fail[name]

    def route(self, model: str) -> tuple[str, str]:
        return model, self._config.base_url

    def attribution_headers(self, attribution) -> dict[str, str]:
        return {}

    def error_from(self, error: BaseException) -> GatewayError | None:
        return None

    def validate_duration(self, duration: str) -> None:
        if not duration.endswith("d"):
            raise ValueError("a duration is a number of days, such as 30d")

    def startup_check(self) -> None:
        self._record("startup_check")

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        self._record("create", user_id, budget)
        if budget is not None:
            self.budgets[user_id] = budget
        return UserKey(key=key, alias=self.alias_for(user_id))

    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget:
        self._record("update", user_id, budget)
        self.budgets[user_id] = budget
        return budget

    def current_budget(self, user_id: str, key: str) -> Budget | None:
        self._record("current", user_id)
        return self.budgets.get(user_id)

    def fetch_usage(self, query) -> UsageReport:
        self._record("fetch", query)
        return UsageReport.from_rows(query, "USD", [], "7" if query.position is None else None)

    def close(self) -> None:
        self.closed = True
        super().close()

    def named(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]


class _Ceiling(BudgetChangeAuthorizer):
    seen: list[BudgetChange] = []

    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        _Ceiling.seen.append(change)
        if change.budget.max_budget > 100:
            return Decision(allowed=False, reason="a budget may not exceed 100")
        return Decision(allowed=True)


class _Broken(BudgetChangeAuthorizer):
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        raise RuntimeError("the policy service is down")


def _config(**overrides) -> _CostConfig:
    block = {
        "gateway": {"type": GATEWAY, "base_url": "http://gateway.localhost:4000"},
        "budget": {"default": {"max_budget": 10, "duration": "30d"}, "authorizer": f"{__name__}._Ceiling"},
    }
    return _CostConfig.model_validate(block | overrides)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    CostManager.reset()
    _RecordingGateway.built.clear()
    _Ceiling.seen.clear()
    InMemoryUserKeyStore._entries.clear()  # the in-memory store is the process's; each test starts without keys
    monkeypatch.setattr(AKConfig.get(), "cost", _config())
    yield
    CostManager.reset()


@pytest.fixture
def manager() -> CostManager:
    return CostManager.get()


@pytest.fixture
def gateway(manager) -> _RecordingGateway:
    return manager.gateway


class TestBuilding:
    def test_no_cost_block_is_no_manager(self, monkeypatch):
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        assert CostManager.get() is None

    def test_it_is_built_once_and_checks_the_gateway_once(self):
        first = CostManager.get()
        assert CostManager.get() is first and first.gateway.named("startup_check") == [("startup_check",)]

    def test_reset_closes_the_gateway_and_the_next_get_builds_again(self):
        first = CostManager.get()
        CostManager.reset()
        assert first.gateway.closed and CostManager.get() is not first

    def test_the_parts_are_built_from_the_block(self, manager):
        assert isinstance(manager.gateway, _RecordingGateway) and isinstance(manager.authorizer, _Ceiling)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"key_store": {"type": "mongo"}},
            {"budget": {"authorizer": f"{__name__}.ALICE"}},
        ],
    )
    def test_a_part_that_cannot_be_built_closes_the_gateway(self, monkeypatch, overrides):
        monkeypatch.setattr(AKConfig.get(), "cost", _config(**overrides))
        with pytest.raises(AKConfigError):
            CostManager.get()
        assert _RecordingGateway.built[-1].closed and CostManager._instance is None

    def test_a_failing_startup_check_closes_the_gateway(self, monkeypatch):
        monkeypatch.setattr(_RecordingGateway, "startup_check", lambda self: (_ for _ in ()).throw(AKConfigError("no policy")))
        with pytest.raises(AKConfigError, match="no policy"):
            CostManager.get()
        assert _RecordingGateway.built[-1].closed

    def test_it_warns_without_a_default_budget_or_an_identity_block(self, monkeypatch, caplog):
        monkeypatch.setattr(AKConfig.get(), "cost", _config(budget={}))
        monkeypatch.setattr(AKConfig.get(), "identity", None)
        with caplog.at_level(logging.WARNING, logger="ak.cost.manager"):
            CostManager.get()
        assert "users are created without a budget" in caplog.text and "every caller is anonymous" in caplog.text

    def test_it_does_not_warn_with_both(self, monkeypatch, caplog):
        monkeypatch.setattr(AKConfig.get(), "identity", object())  # any identity block
        with caplog.at_level(logging.WARNING, logger="ak.cost.manager"):
            CostManager.get()
        assert not [r for r in caplog.records if r.name == "ak.cost.manager"]


class TestUsage:
    def test_the_default_window_is_this_month_until_now(self, manager, gateway):
        before = datetime.now(UTC)
        manager.usage_sync(user_id=ALICE)
        _, query = gateway.named("fetch")[0]
        assert query.start == before.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        assert before <= query.end <= datetime.now(UTC)

    def test_the_limit_is_clamped(self, manager, gateway):
        manager.usage_sync(user_id=ALICE, limit=10_000)
        assert gateway.named("fetch")[0][1].limit == MAX_PAGE_SIZE

    def test_a_filter_the_gateway_cannot_apply_raises_before_any_call(self, manager, gateway):
        with pytest.raises(UnsupportedCapabilityError, match="request"):
            manager.usage_sync(user_id=ALICE, request_id="req-1")
        assert not gateway.named("fetch")

    def test_a_cursor_keeps_the_first_pages_window(self, manager, gateway):
        start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 8, tzinfo=UTC)
        first = manager.usage_sync(user_id=ALICE, start=start, end=end)
        manager.usage_sync(user_id=ALICE, start=start + timedelta(days=3), cursor=first.next_cursor)
        query = gateway.named("fetch")[1][1]
        assert (query.start, query.end, query.position) == (start, end, "7")

    def test_a_bad_cursor_is_a_value_error(self, manager):
        with pytest.raises(ValueError):
            manager.usage_sync(user_id=ALICE, cursor="not-a-cursor")

    def test_a_failed_read_is_logged_and_raised(self, manager, gateway, caplog):
        gateway.fail["fetch"] = UsageRetrievalError("fetch usage", 500, "database is down")
        with caplog.at_level(logging.ERROR, logger="ak.cost.manager"), pytest.raises(UsageRetrievalError):
            manager.usage_sync(user_id=ALICE)
        assert "fetch usage (500): database is down" in caplog.text

    def test_the_async_read_is_the_same(self, manager):
        report = asyncio.run(manager.usage(user_id=ALICE))
        assert report.query.user_id == ALICE and report.next_cursor is not None


class TestChangeBudget:
    def test_a_user_never_provisioned_is_provisioned_and_updated_in_order(self, manager, gateway):
        assert asyncio.run(manager.change_budget(ADMIN, ALICE, NEW)) == NEW
        assert [call[0] for call in gateway.calls[1:]] == ["create", "update"]  # no current read: no key yet
        assert _Ceiling.seen[0].current is None

    def test_the_authorizer_is_handed_the_current_budget_of_a_known_user(self, manager, gateway):
        manager.keys.key_for(ALICE)
        asyncio.run(manager.change_budget(ADMIN, ALICE, NEW))
        assert [call[0] for call in gateway.calls[1:]] == ["create", "current", "update"]
        assert _Ceiling.seen[0].current == Budget(max_budget=10, duration="30d")

    def test_a_failed_current_read_still_changes_the_budget(self, manager, gateway):
        manager.keys.key_for(ALICE)
        gateway.fail["current"] = RuntimeError("down")
        assert asyncio.run(manager.change_budget(ADMIN, ALICE, NEW)) == NEW
        assert _Ceiling.seen[0].current is None

    @pytest.mark.parametrize(
        "authorizer, budget, message",
        [
            (None, NEW, "Budget changes are not enabled"),
            (f"{__name__}._Ceiling", Budget(max_budget=500, duration="30d"), "a budget may not exceed 100"),
            (f"{__name__}._Broken", NEW, "Budget change could not be authorized"),
        ],
    )
    def test_a_refusal_provisions_nobody(self, monkeypatch, authorizer, budget, message):
        monkeypatch.setattr(AKConfig.get(), "cost", _config(budget={"authorizer": authorizer}))
        manager = CostManager.get()
        with pytest.raises(PermissionError, match=f"^{message}$"):
            asyncio.run(manager.change_budget(ADMIN, ALICE, budget))
        assert not manager.gateway.named("create") and manager.keys.known_key(ALICE) is None

    def test_a_failing_authorizer_is_logged(self, monkeypatch, caplog):
        monkeypatch.setattr(AKConfig.get(), "cost", _config(budget={"authorizer": f"{__name__}._Broken"}))
        with caplog.at_level(logging.ERROR, logger="ak.cost.manager"), pytest.raises(PermissionError):
            asyncio.run(CostManager.get().change_budget(ADMIN, ALICE, NEW))
        assert "the policy service is down" in caplog.text

    def test_a_bad_duration_is_refused_before_the_authorizer(self, manager):
        with pytest.raises(ValueError):
            asyncio.run(manager.change_budget(ADMIN, ALICE, Budget(max_budget=20, duration="1mo")))
        assert not _Ceiling.seen

    def test_the_change_is_logged_with_who_made_it(self, manager, caplog):
        manager.keys.key_for(ALICE)
        with caplog.at_level(logging.INFO, logger="ak.cost.manager"):
            asyncio.run(manager.change_budget(ADMIN, ALICE, NEW))
        assert f"Budget of {ALICE} changed by static|ops" in caplog.text and "max_budget=10.0" in caplog.text

    def test_a_failed_update_is_logged_with_its_fields_and_raised(self, manager, gateway, caplog):
        gateway.fail["update"] = GatewayAdminError("update budget", 502, "the gateway is down")
        with caplog.at_level(logging.ERROR, logger="ak.cost.manager"), pytest.raises(GatewayAdminError):
            asyncio.run(manager.change_budget(ADMIN, ALICE, NEW))
        assert f"Changing the budget of {ALICE} failed: update budget (502): the gateway is down" in caplog.text

    def test_the_key_is_asked_for_as_one_at_the_gateway(self, manager, monkeypatch):
        asked = []
        real = manager.keys.akey_for

        async def akey_for(user_id, **kwargs):
            asked.append(kwargs)
            return await real(user_id, **kwargs)

        monkeypatch.setattr(manager.keys, "akey_for", akey_for)
        asyncio.run(manager.change_budget(ADMIN, ALICE, NEW))
        assert asked == [{"created": True}]

    def test_the_sync_form_works_outside_a_loop(self, manager):
        assert manager.change_budget_sync(ADMIN, ALICE, NEW) == NEW

    def test_a_gateway_without_budgets_is_refused_before_the_authorizer(self, manager, gateway, monkeypatch):
        monkeypatch.setattr(gateway, "_instance_capabilities", gateway.instance_capabilities.derive(user_budgets=False))
        with pytest.raises(UnsupportedCapabilityError, match="cannot set per-user budgets"):
            asyncio.run(manager.change_budget(ADMIN, ALICE, NEW))
        assert not _Ceiling.seen and not gateway.named("create")

    def test_a_stored_key_that_does_not_decrypt_is_no_current_budget(self, manager, monkeypatch):
        manager.keys.key_for(ALICE)

        def unreadable(user_id):
            raise CredentialError("the stored key does not decrypt")

        monkeypatch.setattr(manager.keys, "known_key", unreadable)
        assert asyncio.run(manager.change_budget(ADMIN, ALICE, NEW)) == NEW
        assert _Ceiling.seen[0].current is None


class TestKeysInsideARunningLoop:
    def test_a_sync_tool_on_the_loop_thread_gets_a_key(self, manager):
        async def tool_body():
            return manager.keys.key_for(ALICE)  # a sync tool called on the loop thread

        assert asyncio.run(tool_body()).startswith("sk-ak-")
