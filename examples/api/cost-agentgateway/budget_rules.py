from agentkernel.core.model import Principal
from agentkernel.cost import BudgetChange, BudgetChangeAuthorizer
from agentkernel.identity import Decision

OPS_GROUP = "ops"
CEILING = 10.0


class OpsCanSetBudgets(BudgetChangeAuthorizer):
    """A sample rule: callers in the `ops` group may set any user's budget, up to a ceiling."""

    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        if OPS_GROUP not in principal.groups:
            return Decision(allowed=False, reason="Only the ops group may change budgets")
        if change.budget.max_budget > CEILING:
            return Decision(allowed=False, reason=f"Budgets above {CEILING:g} need a finance approval")
        return Decision(allowed=True)
