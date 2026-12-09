"""Who may change a user's budget (#954, spec.md "Budgets"): the implementer's rule, and the factory that loads it.

There is no built-in rule. With none configured (``cost.budget.authorizer`` absent), every budget change is refused.
"""

from abc import ABC, abstractmethod

from ..core.model import Principal
from ..core.util.factory import AKConfigError, resolve_dotted
from ..identity.authz.base import Decision
from .model import BudgetChange


class BudgetChangeAuthorizer(ABC):
    """Decides whether a principal may set a user's budget. Implement it and name it in ``cost.budget.authorizer``."""

    @abstractmethod
    async def authorize(self, principal: Principal, change: BudgetChange) -> Decision:
        """
        :param principal: Who asks for the change.
        :param change: The user, the budget asked for, and ``current``: what the gateway holds now, or None when it
            cannot say.
        :return: The decision. A refusal's ``reason`` is shown to the caller, so it names the rule and nothing else.
            Raising is treated as a refusal.
        """


class BudgetChangeAuthorizerFactory:
    """Builds the authorizer ``cost.budget.authorizer`` names."""

    @staticmethod
    def create(path: str | None) -> BudgetChangeAuthorizer | None:
        """
        :param path: A dotted path to a ``BudgetChangeAuthorizer`` subclass built with no arguments, or None.
        :return: The authorizer, or None when no path is set (every change is then refused).
        :raises AKConfigError: If the path does not name such a class, or it cannot be built with no arguments.
        """
        if not path:
            return None
        authorizer = resolve_dotted(path, base=BudgetChangeAuthorizer)
        try:
            return authorizer()
        except TypeError as e:
            raise AKConfigError(f"cost.budget.authorizer: {path} must be buildable with no arguments: {e}") from e
