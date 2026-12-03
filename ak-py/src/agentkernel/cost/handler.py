"""The usage REST route of the cost management capability (spec §14): a caller reads their own usage.

Mount it beside a chat handler on any REST surface::

    RESTAPI.run(handlers=[AgentRESTRequestHandler(), UsageRESTRequestHandler()])

It is the only module of the capability that imports FastAPI, and ``agentkernel.cost`` exports it lazily, so a process
that never serves HTTP never loads it. The route serves authenticated callers only, so the app needs an ``identity``
block.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request

from ..api.handler import AuthorisedRESTRequestHandler
from .errors import UnsupportedCapabilityError, UsageRetrievalError, UsageTruncatedError
from .manager import CostManager
from .model import UsageQuery

_UNREADABLE_DETAIL = "Usage could not be read from the gateway"


class UsageRESTRequestHandler(AuthorisedRESTRequestHandler):
    """API router that exposes ``GET /api/v1/usage``: the caller's own usage, totalled and grouped by agent.

    Query parameters: ``start`` and ``end`` (ISO 8601; a naive time is UTC; by default from the start of the current
    UTC month to now, at most 93 days), and the filters ``agent_id``, ``session_id``, ``model`` and ``provider``.
    ``user_id`` may be given only as the caller's own attributed id.
    """

    USAGE_PATH = "/api/v1/usage"
    MAX_WINDOW = timedelta(days=93)

    def get_router(self) -> APIRouter:
        """
        Returns the APIRouter instance. Builds the cost manager as the routes are mounted, so a bad ``cost`` block
        fails the app build rather than the first request.

        :raises AKConfigError: If the ``cost`` block cannot be served.
        """
        CostManager.validate_configuration()
        router = APIRouter()

        @router.get(self.USAGE_PATH)
        async def usage(
            request: Request,
            agent_id: str | None = None,
            session_id: str | None = None,
            start: str | None = None,
            end: str | None = None,
            model: str | None = None,
            provider: str | None = None,
            user_id: str | None = None,
        ):
            principal = self._resolve_user(request)
            manager = CostManager.get()
            if manager is None:
                raise HTTPException(status_code=404, detail="Cost management is not configured")
            if not manager.ready:
                raise HTTPException(status_code=502, detail=_UNREADABLE_DETAIL)
            own_id = manager.user_id_for(principal)
            if user_id is not None and user_id != own_id:
                raise HTTPException(status_code=403, detail="Usage can be read only for the caller's own user id")
            now = datetime.now(UTC)
            try:
                window_end = (self._parse("end", end) or now).astimezone(UTC)
                # By default the start of end's month; an end exactly on a month's start means the month before it.
                month_of_end = window_end - timedelta(microseconds=1)
            except OverflowError:  # within a day of datetime's year 1 / year 9999 bounds
                raise HTTPException(status_code=400, detail="end is out of range")
            window_start = self._parse("start", start) or month_of_end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            if window_start >= window_end:
                raise HTTPException(status_code=400, detail="start must be before end")
            if window_end - window_start > self.MAX_WINDOW:
                raise HTTPException(status_code=400, detail="window exceeds 93 days")
            query = UsageQuery(
                user_id=own_id, agent_id=agent_id, session_id=session_id, start=window_start, end=window_end, model=model, provider=provider
            )
            try:
                report = await manager.view.report(query, principal)
            except UnsupportedCapabilityError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except PermissionError:
                raise HTTPException(status_code=403, detail="Usage can be read only for the caller's own user id")
            except UsageTruncatedError:
                raise HTTPException(status_code=422, detail="The window holds more usage than the gateway returns; narrow it")
            except UsageRetrievalError:
                raise HTTPException(status_code=502, detail=_UNREADABLE_DETAIL)
            return report.model_dump(mode="json")

        return router

    @staticmethod
    def _parse(name: str, value: str | None) -> datetime | None:
        """
        :return: The timestamp, in UTC when it names no zone; None when the parameter is absent.
        :raises HTTPException: 400 naming the parameter when it is not an ISO 8601 timestamp.
        """
        if value is None:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{name} is not an ISO 8601 timestamp")
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
