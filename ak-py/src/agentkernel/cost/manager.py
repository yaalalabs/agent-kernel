"""The process's cost manager (#954, spec.md "Cost manager"): one object owning the gateway, the user keys and the
budget authorizer, and serving usage reads and budget changes."""

import asyncio
import logging
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar, Optional

from ..core.config import AKConfig
from ..core.model import Principal
from ..core.util.async_bridge import run_async_sync
from ..core.util.error_util import GatewayAdminError
from .attribution import AttributionResolver
from .budget import BudgetChangeAuthorizer, BudgetChangeAuthorizerFactory
from .errors import UnsupportedCapabilityError
from .gateway.base import LLMGateway, LLMGatewayFactory
from .keys.manager import UserKeyManager
from .keys.store import UserKeyStoreFactory
from .model import Budget, BudgetChange, UsageCursor, UsageQuery, UsageReport

if TYPE_CHECKING:  # pragma: no cover
    from ..core.config import _CostConfig


class CostManager:
    """The gateway, the user keys and the budget authorizer of this process, built once from the ``cost`` block."""

    _instance: ClassVar[Optional["CostManager"]] = None
    _lock: ClassVar[threading.RLock] = threading.RLock()
    _log = logging.getLogger("ak.cost.manager")
    # query field -> the usage filter a gateway must declare to serve it
    _FILTERS: ClassVar[dict[str, str]] = {"user_id": "user", "session_id": "session", "request_id": "request"}

    def __init__(self, gateway: LLMGateway, keys: UserKeyManager, authorizer: BudgetChangeAuthorizer | None):
        """
        :param gateway: The LLM gateway every call goes through.
        :param keys: Hands out each user's gateway key.
        :param authorizer: Decides budget changes; None refuses every one.
        """
        self._gateway = gateway
        self._keys = keys
        self._authorizer = authorizer

    @property
    def gateway(self) -> LLMGateway:
        return self._gateway

    @property
    def keys(self) -> UserKeyManager:
        return self._keys

    @property
    def authorizer(self) -> BudgetChangeAuthorizer | None:
        return self._authorizer

    @classmethod
    def from_config(cls, config: "_CostConfig") -> "CostManager":
        """
        Builds the gateway, the key store, the key manager and the authorizer, and checks the gateway.

        :param config: The ``cost`` block.
        :raises AKConfigError: If any part cannot be built from it, or the gateway refuses the configuration.
        """
        gateway = LLMGatewayFactory.create(config)
        try:
            store = UserKeyStoreFactory.create(config.key_store)
            authorizer = BudgetChangeAuthorizerFactory.create(config.budget.authorizer)
            gateway.startup_check()
        except BaseException:
            gateway.close()
            raise
        default = config.budget.default
        if default is None:
            cls._log.warning("cost.budget.default is not set: users are created without a budget")
        if AKConfig.get().identity is None:
            cls._log.warning("cost is on with no identity block: every caller is anonymous and shares one gateway key and budget")
        budget = None if default is None else Budget(max_budget=default.max_budget, duration=default.duration)
        return cls(gateway, UserKeyManager(gateway, store, budget), authorizer)

    @classmethod
    def get(cls) -> Optional["CostManager"]:
        """
        The process's manager, built on first use; None without a ``cost`` block.

        :raises AKConfigError: If the block cannot be built.
        """
        config = AKConfig.get().cost
        if config is None:
            return None
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls.from_config(config)
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Closes and drops the process's manager, so the next ``get`` builds it again (tests)."""
        with cls._lock:
            if cls._instance is not None:
                cls._instance._gateway.close()
            cls._instance = None

    # usage

    def usage_sync(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        request_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> UsageReport:
        """
        One page of usage. A cursor carries the first page's window and the gateway's position in it, which replace
        ``start`` and ``end``; without one the window defaults to the start of this UTC month until now.

        :raises ValueError: For a bad cursor, limit or window.
        :raises UnsupportedCapabilityError: For a filter the gateway cannot apply.
        :raises UsageRetrievalError: If the gateway fails to answer.
        """
        position = None
        if cursor is not None:
            decoded = UsageCursor.decode(cursor)
            start, end, position = decoded.start, decoded.end, decoded.position
        now = datetime.now(UTC)
        query = UsageQuery(
            user_id=user_id,
            session_id=session_id,
            request_id=request_id,
            start=start or now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            end=end or now,
            limit=limit,
            position=position,
        )
        filters = self._gateway.instance_capabilities.usage_filters
        for field, usage_filter in self._FILTERS.items():
            if getattr(query, field) and usage_filter not in filters:
                raise UnsupportedCapabilityError(f"{type(self._gateway).__name__} cannot filter usage by {usage_filter}")
        try:
            return self._gateway.fetch_usage(query)
        except GatewayAdminError as e:
            self._log.error(f"Reading usage failed: {e.operation} ({e.status_code}): {e.detail}")
            raise

    async def usage(self, **kwargs) -> UsageReport:
        """``usage_sync`` on a worker thread."""
        return await asyncio.to_thread(self.usage_sync, **kwargs)

    # budgets

    async def change_budget(self, principal: Principal, user_id: str, budget: Budget) -> Budget:
        """
        Sets a user's budget if the authorizer allows it, provisioning the user's key first when they have none.

        :raises UnsupportedCapabilityError: If the gateway cannot set per-user budgets; nothing is authorized or created.
        :raises ValueError: If the gateway does not take the budget's duration.
        :raises PermissionError: If no authorizer is configured, it refuses, or it fails; the message is the caller's.
        :raises GatewayAdminError: If the gateway fails.
        """
        if not self._gateway.instance_capabilities.user_budgets:
            raise UnsupportedCapabilityError(f"{type(self._gateway).__name__} cannot set per-user budgets")
        self._gateway.validate_duration(budget.duration)
        current = await self._current_budget(user_id)
        await self._authorize(principal, user_id, budget, current)
        # A key at the gateway: another process's key still being created there would fail the update.
        key = await self._keys.akey_for(user_id, created=True)
        try:
            updated = await asyncio.to_thread(self._gateway.update_budget, user_id, budget, key)
        except GatewayAdminError as e:
            self._log.error(f"Changing the budget of {user_id} failed: {e.operation} ({e.status_code}): {e.detail}")
            raise
        self._log.info(f"Budget of {user_id} changed by {AttributionResolver.user_id_of(principal)}: {current} -> {updated}")
        return updated

    def change_budget_sync(self, principal: Principal, user_id: str, budget: Budget) -> Budget:
        """``change_budget`` for sync callers outside a running event loop."""
        return run_async_sync(self.change_budget(principal, user_id, budget))

    async def _current_budget(self, user_id: str) -> Budget | None:
        """What the gateway holds for the user, best effort; None for a user never provisioned, who has none."""
        try:
            # A stored key that does not decrypt is None here; it fails at provisioning, after the authorizer.
            key = await asyncio.to_thread(self._keys.known_key, user_id)
            if key is None:
                return None
            return await asyncio.to_thread(self._gateway.current_budget, user_id, key)
        except Exception as e:
            self._log.warning(f"Could not read the current budget of {user_id}: {type(e).__name__}: {e}")
            return None

    async def _authorize(self, principal: Principal, user_id: str, budget: Budget, current: Budget | None) -> None:
        if self._authorizer is None:
            raise PermissionError("Budget changes are not enabled")
        try:
            decision = await self._authorizer.authorize(principal, BudgetChange(user_id=user_id, budget=budget, current=current))
        except Exception:
            self._log.exception(f"The budget change authorizer failed on a change for {user_id}")
            raise PermissionError("Budget change could not be authorized") from None
        if not decision.allowed:
            raise PermissionError(decision.reason or "Budget change refused")
