"""Budgets: whether a user's run may go ahead, given their spend this period (spec §11.1-11.3)."""

import asyncio
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..core.meter import BudgetDecision
from ..core.util.factory import AKConfigError, resolve_dotted
from .errors import LedgerBehindError, LedgerError, UnsupportedCapabilityError, UsageRetrievalError, UsageTruncatedError
from .gateway.base import LLMGateway
from .model import SYSTEM_USER_ID, Attribution, BudgetLimit, SpendTotal, UsageWindow
from .pricing import PricingSource

if TYPE_CHECKING:
    from ..core.config import _CostBudgetsConfig
    from .manager import NativeBudgetSync

DEFAULT_DENY_MESSAGE = "Your usage budget for this period has been reached."
UNVERIFIED_DENY_MESSAGE = "Your usage budget could not be verified. Please try again later."
READ_TIMEOUT = 10.0  # seconds a spend read may take before on_error applies
# What a failed spend read can raise; each goes to budgets.on_error. Anything else is a bug and propagates.
ON_ERROR_EXCEPTIONS = (UsageRetrievalError, UsageTruncatedError, UnsupportedCapabilityError, LedgerError, TimeoutError)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SpendReader:
    """A user's spend over a window: the gateway's own aggregate when it has one, else the spend ledger (§12.3)."""

    _log = logging.getLogger("ak.cost.budget")

    def __init__(self, gateway: LLMGateway, *, ledger_flow: Any = None, ready: Callable[[], bool] | None = None) -> None:
        """
        :param gateway: The configured gateway.
        :param ledger_flow: Reads ledger spend for gateways without ``windowed_spend``; its ``read(user_id, period,
            window)`` returns a ``SpendTotal``.
        :param ready: False until the gateway has answered its startup probe; reads fail until then (§11.5).
        """
        self._gateway = gateway
        self._ledger_flow = ledger_flow
        self._ready = ready
        self._warned_unpriced: set[tuple[str, str]] = set()
        self._warned_lock = threading.Lock()

    async def spend(self, user_id: str, window: UsageWindow, limit: BudgetLimit) -> SpendTotal:
        """
        :raises UsageRetrievalError: If the spend is in another currency than the limit, or the read failed.
        :raises UnsupportedCapabilityError: If the gateway has no windowed spend and there is no ledger.
        """
        if self._ready is not None and not self._ready():
            raise UsageRetrievalError("the gateway has not answered its startup probe yet", gateway=self._gateway.name)
        if self._gateway.capabilities.windowed_spend:
            total = await self._gateway.total_spend(user_id, window)
        elif self._ledger_flow is not None:
            total = await self._ledger_flow.read(user_id, limit.period, window, currency=limit.currency)
        else:
            raise UnsupportedCapabilityError(self._gateway.name, "windowed_spend")
        if total.currency != limit.currency:
            raise UsageRetrievalError(f"spend is in {total.currency}, the budget in {limit.currency}", gateway=self._gateway.name)
        self._warn_unpriced(user_id, total)
        return total

    def _warn_unpriced(self, user_id: str, total: SpendTotal) -> None:
        """Unpriced requests count as zero; say so once per user and model per process."""
        for model, spend in total.by_model.items():
            if spend.unpriced_requests > 0:
                with self._warned_lock:
                    if (user_id, model) in self._warned_unpriced:
                        continue
                    self._warned_unpriced.add((user_id, model))
                self._log.warning(
                    f"{spend.unpriced_requests} requests by user '{user_id}' to '{model}' have no cost; they count as 0 toward the budget"
                )


class BudgetPolicy(ABC):
    """Decides whether a user's run may go ahead. A bring-your-own policy receives the same constructor arguments."""

    def __init__(
        self,
        config: "_CostBudgetsConfig | None",
        reader: SpendReader,
        pricing: PricingSource,
        *,
        native: "NativeBudgetSync | None" = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        """
        :param native: Puts budgets on a gateway that enforces them itself; those users skip the spend read.
        """
        self.config = config
        self._reader = reader
        self._pricing = pricing
        self._native = native
        self._clock = clock

    @abstractmethod
    async def check(self, attribution: Attribution) -> BudgetDecision:
        """The decision for a run billed to ``attribution``."""

    def limit_for(self, user_id: str) -> BudgetLimit | None:
        """The user's own budget, else the default, else none."""
        if self.config is None:
            return None
        return self.config.users.get(user_id) or self.config.default


class NoBudgetPolicy(BudgetPolicy):
    """No budgets: every run goes ahead, and nothing is read."""

    async def check(self, attribution: Attribution) -> BudgetDecision:
        return BudgetDecision.allow()


class StaticBudgetPolicy(BudgetPolicy):
    """The configured ``budgets.default`` and ``budgets.users`` limits, checked against this period's billed spend."""

    _log = logging.getLogger("ak.cost.budget")

    async def check(self, attribution: Attribution) -> BudgetDecision:
        user_id = attribution.user_id
        if user_id is None or user_id == SYSTEM_USER_ID:
            return BudgetDecision.allow()
        limit = self.limit_for(user_id)
        if limit is None:
            return BudgetDecision.allow()
        if self._native is not None:
            # The gateway refuses this user's calls over budget itself (§11.4): the default budget is put on a user
            # lazily; a users entry was written at startup.
            on_default = self.config is not None and user_id not in self.config.users
            if on_default and await self._ensure(user_id, limit):
                return BudgetDecision.allow()
            if self._native.covers(user_id):
                return BudgetDecision.allow()
        now = self._clock()
        window = UsageWindow(start=limit.period.start_of(now), end=now)
        try:
            spent = self._pricing.bill_total(await asyncio.wait_for(self._reader.spend(user_id, window, limit), READ_TIMEOUT))
        except ON_ERROR_EXCEPTIONS as exc:
            return self._on_error(user_id, exc)
        if spent < limit.amount:
            return BudgetDecision.allow()
        if limit.action == "warn":
            return BudgetDecision.warn(
                f"budget reached: user={user_id} period={limit.period.value} start={window.start:%Y-%m-%d} "
                f"spend={spent} amount={limit.amount} {limit.currency}"
            )
        return BudgetDecision.deny(limit.message or DEFAULT_DENY_MESSAGE)

    async def _ensure(self, user_id: str, limit: BudgetLimit) -> bool:
        """Put the default budget on the user within the check's time bound; a slow gateway falls back to the spend read."""
        try:
            return await asyncio.wait_for(self._native.ensure(user_id, limit), READ_TIMEOUT)
        except TimeoutError:
            self._log.warning(f"Putting the default budget on user '{user_id}' timed out; using the fallback check")
            return False

    def _on_error(self, user_id: str, error: BaseException) -> BudgetDecision:
        """The spend could not be read. The log names the error's type only: its text may hold gateway responses."""
        what = "spend ledger still catching up" if isinstance(error, LedgerBehindError) else f"spend read failed ({type(error).__name__})"
        if self.config is not None and self.config.on_error == "allow":
            self._log.warning(f"Budget check for user '{user_id}': {what}; allowed (on_error: allow)")
            return BudgetDecision.allow()
        self._log.error(f"Budget check for user '{user_id}': {what}; denied (on_error: block)")
        return BudgetDecision.deny(UNVERIFIED_DENY_MESSAGE)


class BudgetPolicyFactory:
    """Creates the configured budget policy. It holds no instance: ``CostManager`` owns the one it builds."""

    _log = logging.getLogger("ak.cost.budget")

    @staticmethod
    def create(
        config: "_CostBudgetsConfig | None", reader: SpendReader, pricing: PricingSource, native: "NativeBudgetSync | None" = None
    ) -> BudgetPolicy:
        """Build the policy ``cost.budgets.policy.type`` names; no budgets block means no budgets.

        :raises AKConfigError: If the type is neither static, none nor a dotted path to a BudgetPolicy subclass.
        """
        if config is None:
            return NoBudgetPolicy(config, reader, pricing, native=native)
        policy_type = config.policy.type
        BudgetPolicyFactory._log.info(f"Building '{policy_type}' budget policy")
        key = policy_type.lower()
        if key == "static":
            return StaticBudgetPolicy(config, reader, pricing, native=native)
        if key == "none":
            return NoBudgetPolicy(config, reader, pricing, native=native)
        if "." not in key:
            raise AKConfigError(
                f"unknown cost.budgets.policy.type '{policy_type}'; expected static, none or a dotted path to a BudgetPolicy subclass"
            )
        return resolve_dotted(policy_type, base=BudgetPolicy)(config, reader, pricing, native=native)
