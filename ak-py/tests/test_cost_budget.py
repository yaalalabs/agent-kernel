"""Budget changes (#954, spec.md "Budgets"): BudgetChangeAuthorizerContract over sample rules, and the factory."""

import pytest

from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import Budget, BudgetChange, BudgetChangeAuthorizer, BudgetChangeAuthorizerFactory
from agentkernel.cost.testing import BudgetChangeAuthorizerContract
from agentkernel.identity.authz.base import Decision

ADMIN = Principal(subject="ops", provider="static", namespace="static", roles=["cost-admin"])
ALICE = "https://issuer.example|alice"
CURRENT = Budget(max_budget=10, duration="30d")


def _change(max_budget: float, current: Budget | None = CURRENT) -> BudgetChange:
    return BudgetChange(user_id=ALICE, budget=Budget(max_budget=max_budget, duration="30d"), current=current)


class _CeilingAuthorizer(BudgetChangeAuthorizer):
    """A cost-admin may set a budget up to 100; nobody else may set one."""

    CEILING = 100

    def __init__(self):
        self.seen: list[tuple[Principal, BudgetChange]] = []

    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        self.seen.append((principal, change))
        if "cost-admin" not in principal.roles:
            return Decision(allowed=False, reason="only a cost-admin may change budgets")
        if change.budget.max_budget > self.CEILING:
            return Decision(allowed=False, reason=f"a budget may not exceed {self.CEILING}")
        return Decision(allowed=True)


class _DenyAll(BudgetChangeAuthorizer):
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        return Decision(allowed=False, reason="budget changes are closed")


class _NeedsArguments(BudgetChangeAuthorizer):
    def __init__(self, ceiling: int):
        self.ceiling = ceiling

    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        return Decision(allowed=True)


class _NotAnAuthorizer:
    pass


class TestCeilingAuthorizerContract(BudgetChangeAuthorizerContract):
    @pytest.fixture
    def authorizer(self):
        return _CeilingAuthorizer()

    @pytest.fixture
    def principal(self):
        return ADMIN

    @pytest.fixture
    def allowed_change(self):
        return _change(50)

    @pytest.fixture
    def refused_change(self):
        return _change(500)


class TestDenyAllContract(BudgetChangeAuthorizerContract):
    @pytest.fixture
    def authorizer(self):
        return _DenyAll()

    @pytest.fixture
    def allowed_change(self):
        return None

    @pytest.fixture
    def refused_change(self):
        return _change(5)


class TestTheCeilingRule:
    @pytest.mark.asyncio
    async def test_a_refusal_over_the_ceiling_says_so(self):
        decision = await _CeilingAuthorizer().authorize(ADMIN, _change(500))
        assert decision == Decision(allowed=False, reason="a budget may not exceed 100")

    @pytest.mark.asyncio
    async def test_the_principal_and_the_current_budget_are_handed_in(self):
        authorizer, change = _CeilingAuthorizer(), _change(50)
        await authorizer.authorize(ADMIN, change)
        ((principal, seen),) = authorizer.seen
        assert principal is ADMIN and seen.current == CURRENT


class TestBudgetChangeAuthorizerFactory:
    @pytest.mark.parametrize("path", [None, ""])
    def test_no_path_is_no_authorizer(self, path):
        assert BudgetChangeAuthorizerFactory.create(path) is None

    def test_a_dotted_path_builds_the_authorizer(self):
        assert isinstance(BudgetChangeAuthorizerFactory.create(f"{__name__}._CeilingAuthorizer"), _CeilingAuthorizer)

    @pytest.mark.parametrize("path", [f"{__name__}._NotAnAuthorizer", "no_such_module.Authorizer"])
    def test_a_path_to_something_else_is_a_configuration_error(self, path):
        with pytest.raises(AKConfigError):
            BudgetChangeAuthorizerFactory.create(path)

    def test_a_class_that_needs_arguments_is_a_configuration_error(self):
        with pytest.raises(AKConfigError, match="cost.budget.authorizer: .*no arguments"):
            BudgetChangeAuthorizerFactory.create(f"{__name__}._NeedsArguments")
