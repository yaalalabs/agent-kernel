"""Cost management's REST routes (#954, spec.md "REST routes"): change a user's budget, and read your own usage.

The package's only FastAPI module, exported lazily, so a process that never serves HTTP never loads it. Mount it beside
a chat handler on any REST surface::

    RESTAPI.run(handlers=[AgentRESTRequestHandler(), CostRESTRequestHandler()])

Nothing mounts it implicitly. The routes serve authenticated callers only, so the app needs an ``identity`` block; the
business logic stays in ``CostManager``, and this module only maps HTTP to it.
"""

import logging
from typing import Any, ClassVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..api.handler import AuthorisedRESTRequestHandler
from ..core.util.error_util import GatewayAdminError
from ..identity.errors import CredentialError
from .attribution import AttributionResolver
from .errors import UnsupportedCapabilityError
from .manager import CostManager
from .model import Budget

# The routes are mounted either way on a surface that mounts this handler, so the caller is told the feature is off
# rather than that the path does not exist (the schedule and thread handlers' convention).
_NOT_CONFIGURED_DETAIL = "Cost management is not configured"
_ANOTHER_USER_DETAIL = "Usage of another user is not readable"


class BudgetChangeRequest(BaseModel):
    """Body of a budget change: the user, and the budget in the gateway's currency and duration format."""

    user_id: str = Field(min_length=1, description="The gateway user (`issuer|subject`) whose budget changes")
    max_budget: float = Field(gt=0, description="Spend limit in the gateway's currency")
    duration: str = Field(description="Budget period in the gateway's own format (LiteLLM: 30d, 1mo; Agentgateway: 720h)")


class CostRESTRequestHandler(AuthorisedRESTRequestHandler):
    """API router that exposes cost management.

    Endpoints:
    - PUT /api/v1/cost/budgets: Set a user's budget, if the configured authorizer allows the caller to
    - GET /api/v1/cost/usage: Read the caller's own usage, one page at a time

    Every request is authenticated by the identity dependency ``RESTAPI`` installs; the inherited ``_resolve_user``
    refuses the anonymous principal with a 401.
    """

    BUDGETS_PATH: ClassVar[str] = "/api/v1/cost/budgets"
    USAGE_PATH: ClassVar[str] = "/api/v1/cost/usage"

    def __init__(self):
        """
        :raises AKConfigError: If no identity provider is configured.
        """
        super().__init__()
        self._log = logging.getLogger("ak.cost.handler")

    def get_router(self) -> APIRouter:
        """Returns the APIRouter instance. ``RESTAPI.build_app`` builds cost management before mounting it."""
        router = APIRouter()

        @router.put(self.BUDGETS_PATH)
        async def change_budget(change: BudgetChangeRequest, request: Request) -> Any:
            manager = self._require_manager()
            principal = self._resolve_user(request)
            budget = Budget(max_budget=change.max_budget, duration=change.duration)
            try:
                updated = await manager.change_budget(principal, change.user_id, budget)
            except UnsupportedCapabilityError as e:
                raise HTTPException(status_code=404, detail=str(e))
            except PermissionError as e:
                raise HTTPException(status_code=403, detail=str(e))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except GatewayAdminError:
                return self._internal_error()
            except CredentialError as e:
                # A stored key that no longer decrypts (a wrong or rotated encryption key): logged, never shown.
                self._log.error(f"Budget change for user {change.user_id} failed: {type(e).__name__} reading the stored key")
                return self._internal_error()
            except Exception as e:
                # Another failure, such as the key store's backend: the caller never sees its text or a traceback.
                self._log.error(f"Budget change for user {change.user_id} failed: {type(e).__name__}")
                return self._internal_error()
            return {"user_id": change.user_id, "max_budget": updated.max_budget, "duration": updated.duration}

        @router.get(self.USAGE_PATH)
        async def usage(
            request: Request,
            user_id: str | None = None,
            session_id: str | None = None,
            request_id: str | None = None,
            start: str | None = None,
            end: str | None = None,
            limit: str | None = None,
            cursor: str | None = None,
        ) -> Any:
            manager = self._require_manager()
            caller = AttributionResolver.user_id_of(self._resolve_user(request))
            if user_id is not None and user_id != caller:
                raise HTTPException(status_code=403, detail=_ANOTHER_USER_DETAIL)
            try:
                # The caller's own user filter on every page, so a cursor never reaches another user's rows.
                report = await manager.usage(
                    user_id=caller, session_id=session_id, request_id=request_id, start=start, end=end, limit=limit, cursor=cursor
                )
            except (ValueError, UnsupportedCapabilityError) as e:
                raise HTTPException(status_code=400, detail=str(e))
            except GatewayAdminError:
                return self._internal_error()
            return report.model_dump(mode="json")

        return router

    @staticmethod
    def _require_manager() -> CostManager:
        """
        :return: The process's cost manager.
        :raises HTTPException: 404 when cost management is not configured.
        """
        manager = CostManager.get()
        if manager is None:
            raise HTTPException(status_code=404, detail=_NOT_CONFIGURED_DETAIL)
        return manager

    @staticmethod
    def _internal_error() -> JSONResponse:
        """A gateway admin failure: CostManager logged the detail, and the caller sees only the generic message."""
        return JSONResponse(status_code=500, content={"error": GatewayAdminError.MESSAGE})
