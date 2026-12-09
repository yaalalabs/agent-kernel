import logging

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from ..core.config import AKConfig
from ..identity.provider.request import RequestAuthenticator
from .handler import RESTRequestHandler


class RESTAPI:
    """
    Assembles the REST API app: the handlers' routers, the A2A and MCP mounts, and the custom
    routers added with ``add``. ``RESTGateway.run()`` serves it.
    """

    _log = logging.getLogger("ak.api.http")
    _custom_routers = []

    @classmethod
    def _get_router_dependencies(cls):
        """The dependency every included router runs: the identity dependency.

        It puts the request's principal on ``request.state.principal``, the anonymous principal
        when no ``identity`` block is configured, so every handler reads the principal the same way.
        A handler that declares ``authenticates_itself`` (a messaging webhook) is mounted without it.

        :return: The dependency list.
        """
        return [Depends(RequestAuthenticator.from_config().dependency())]

    @classmethod
    def _create_app(cls, routers, lifespan=None) -> FastAPI:
        """
        Assembles a FastAPI app from routers.
        :param routers: List of routers to include in the app.
        :param lifespan: Optional lifespan handler.

        Global endpoints:
        - GET /health: Health check
        - GET /openapi.json: OpenAPI specification
        """
        app = FastAPI(title="Agent Kernel REST API", debug=True, lifespan=lifespan)

        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

        @app.get("/health")
        def health():
            return {"status": "ok"}

        for r in routers or []:
            app.include_router(router=r, dependencies=cls._get_router_dependencies())

        @app.get("/openapi.json")
        async def get_openapi_endpoint():
            return get_openapi(
                title="Agent Kernel REST API",
                version="1.0.0",
                routes=app.routes,
            )

        return app

    @classmethod
    def add(cls, router: APIRouter):
        """Add a custom router to the REST API.
        :param router: FastAPI router to add to the API
        """
        cls._log.debug(f"Adding custom router")
        for route in router.routes:
            route_path = getattr(route, "path", None)
            route_methods = getattr(route, "methods", None)
            if route_path is not None:
                cls._log.debug(f"Route: {route_path} [{route_methods}]")
        cls._custom_routers.append(router)

    @staticmethod
    def agent_protocol_surfaces(config: AKConfig | None = None) -> list[str]:
        """The protocol surfaces that run agents for their callers: A2A, and MCP when it exposes agents.

        An MCP server serving only the application's own tools runs no agent, so it is not one.

        :param config: The configuration to read; defaults to ``AKConfig.get()``.
        :return: ``["A2A"]`` when ``a2a.enabled``, plus ``["MCP"]`` when ``mcp.enabled`` and ``mcp.expose_agents``.
        """
        config = config or AKConfig.get()
        surfaces = []
        if config.a2a.enabled:
            surfaces.append("A2A")
        if config.mcp.enabled and config.mcp.expose_agents:
            surfaces.append("MCP")
        return surfaces

    @classmethod
    def build_app(cls, handlers: list[RESTRequestHandler]) -> FastAPI:
        """Assemble the complete FastAPI app (handlers, A2A/MCP mounts, custom routers) without serving it.

        ``RESTGateway.run()`` serves it through its own uvicorn.Server, so its main-thread signal
        handlers can stop it (SIGTERM/SIGINT).

        :param handlers: The REST request handlers whose routers the app serves.
        :return: The assembled FastAPI application
        """
        routers = []
        self_authenticating = []
        for handler in handlers:
            if handler is not None:
                (self_authenticating if getattr(handler, "authenticates_itself", False) is True else routers).append(handler.get_router())

        if AKConfig.get().a2a.enabled:
            from .a2a.handler import A2ARESTRequestHandler

            routers.append(A2ARESTRequestHandler.get_catalog_router())
            routers.extend(A2ARESTRequestHandler.get_agent_routers())
        if AKConfig.get().mcp.enabled:
            from .mcp.akmcp import MCP

            mcp_app = MCP.get_http_app()
            app = cls._create_app(routers=routers, lifespan=mcp_app.lifespan)
            app.mount("/mcp", mcp_app)
            # RFC 9728 resource metadata belongs at the origin's root, where the 401 points; inside the
            # /mcp mount FastMCP would serve it under /mcp/.well-known, which no client looks up.
            auth = MCP.get().auth
            if auth is not None:
                app.router.routes.extend(auth.get_well_known_routes(mcp_path="/"))
        else:
            app = cls._create_app(routers=routers)
        # Routes that verify their own callers (a platform's signed webhook) skip the identity dependency.
        for router in self_authenticating:
            app.include_router(router)
        # Add custom routers
        for router in cls._custom_routers:
            app.include_router(router, prefix=AKConfig.get().api.custom_router_prefix, dependencies=cls._get_router_dependencies())
        return app
