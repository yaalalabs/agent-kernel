import logging
from abc import ABC, abstractmethod

from fastapi import APIRouter, HTTPException, Request

from ..core.model import Principal
from ..core.runtime import Runtime
from ..core.util.factory import AKConfigError
from ..identity.provider.factory import IdentityProviderFactory
from ..identity.provider.request import BEARER_CHALLENGE


class RESTRequestHandler(ABC):
    # True for a handler whose routes verify their own callers, such as a messaging platform's signed
    # webhook: RESTAPI mounts its router without the identity dependency, so a platform credential in
    # ``Authorization`` (a Teams Bot Framework token) reaches the handler's check instead of a 401.
    authenticates_itself: bool = False

    @abstractmethod
    def get_router(self) -> APIRouter:
        """
        Returns the APIRouter instance which has configured routes
        E.g.:
        - GET /api/v1/agents: List available agents

        def list_agents(self):
            from ..core.runtime import Runtime
            return {"agents": list(Runtime.current().agents().keys())}

        def get_router(self) -> APIRouter:
            router = APIRouter()
            router.add_api_route("/api/v1/agents", self.list_agents, methods=["GET"])
            return router

        """
        pass

    @staticmethod
    def _validate_access() -> None:
        """
        Check the `authorization` policy against the agents this process hosts and the registry, as the
        routes are mounted. A no-op without the block. A handler whose routes run agents calls it first
        in `get_router()`: the chat handlers and the AG-UI handlers do.

        Mounting is where a process starts serving its agents with every module loaded, so this is the
        check that can compare the policy with the whole registry (`Module.load` checks each module's own
        agents as it loads, when later modules have not registered): a grant naming an agent or a tag no
        descriptor carries is warned about here. A process that hosts no agent, the accepting side of a
        split deployment, makes only those registry-wide findings.
        :raises AKConfigError: If the policy cannot be enforced for a hosted agent: a tool policy naming a
            tool the agent does not have, or an agent with tools Agent Kernel cannot gate.
        """
        gate = Runtime.access_gate()
        if gate is not None:
            gate.validate_configuration(Runtime.current().registry.agents().values())

    @staticmethod
    def _warn_if_no_agents_known(log: logging.Logger, surface: str, consequence: str) -> None:
        """
        Warn when a handler that judges each request by the agent registry is built in a process whose registry
        knows no agent: a web tier that neither imports the agent modules nor shares the registry the agent runner
        registers into. A warning, not an error: over a shared registry the runner may simply not have started yet.

        A diagnostic never stops the start: when the registry's store cannot be read this says so and returns.
        :param log: The handler's logger.
        :param surface: What the handler serves, as the warning names it.
        :param consequence: What its callers get while the registry stays empty.
        """
        try:
            empty = Runtime.current().registry.is_empty()
        except Exception as e:
            # The type only: a store error can name its endpoint.
            log.warning(f"{surface}: this process could not read the agent registry to check it knows any agent ({type(e).__name__})")
            return
        if empty:
            log.warning(
                f"{surface} mounted, but the agent registry knows no agents: {consequence}. Import the agent modules in "
                "this process too, or share the registry the agent runner registers into (registry.type: redis, valkey or "
                "dynamodb) and start the runner first"
            )


class AuthorisedRESTRequestHandler(RESTRequestHandler):
    """
    Base for route handlers that serve authenticated callers only: the ones that run an agent on
    a caller's behalf or manage records a caller owns (conversation threads, scheduled tasks,
    AG-UI). The identity dependency ``RESTAPI`` installs on every router has already turned the
    request's credential into ``request.state.principal`` (spec #603, section 8.2); this base
    reads it back and refuses the anonymous principal, so the routes never have to parse a
    header. Because the routes are meaningless without someone to authenticate, construction
    requires an ``identity`` block.
    """

    def __init__(self):
        """
        Initializes an AuthorisedRESTRequestHandler instance.
        :raises AKConfigError: If no identity provider is configured. With nobody able to
            authenticate, mounting the routes is a configuration error rather than an open surface.
        """
        if IdentityProviderFactory.get() is None:
            raise AKConfigError(f"{type(self).__name__} requires an identity block: it serves authenticated callers only")

    @staticmethod
    def _resolve_user(request: Request) -> Principal:
        """
        Resolve the caller: the principal the identity dependency put on the request.
        :param request: The incoming FastAPI request.
        :return: The authenticated principal.
        :raises HTTPException: 401 when the request carries no authenticated principal (no
            credential, or a router mounted without the identity dependency).
        """
        principal = getattr(request.state, "principal", None)
        if principal is None or principal.is_anonymous:
            raise HTTPException(status_code=401, detail="Authentication required", headers=BEARER_CHALLENGE)
        return principal
