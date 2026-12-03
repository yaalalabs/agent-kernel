import logging

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from ..core.config import AKConfig
from ..core.meter import RunMeterFactory
from ..identity.provider.request import RequestAuthenticator
from .handler import AgentRESTRequestHandler, RESTRequestHandler


class RESTAPI:
    """
    Handles the initialization and running of the REST API server.
    Can run any FastAPI app instance or assemble one from routers.
    """

    _log = logging.getLogger("ak.api.http")
    _custom_routers = []

    @classmethod
    def get_default_handlers(cls) -> list[RESTRequestHandler]:
        """Return the default handler(s) used by run() when none are provided; override to customize (e.g. lazy construction).

        :return: List of REST request handlers
        """
        return [AgentRESTRequestHandler()]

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

    @classmethod
    def run(cls, handlers: list[RESTRequestHandler] = None):
        """Start the REST API server.

        With no explicit handlers on RESTAPI itself, an in_memory queue transport boots the
        single-process pipeline topology (#495): subclasses (AWSWebsocketAPI) and
        explicit-handler callers keep their own paths.

        :param handlers: List of REST request handlers to use (default: AgentRESTRequestHandler)
        """
        if cls is RESTAPI and handlers is None:
            from ..pipeline.transport.base import QueueTransportFactory

            if QueueTransportFactory.resolve_type() == "in_memory":
                from ..pipeline.io_handler import IOHandler

                cls._log.info("in_memory queue transport resolved: starting the single-process pipeline topology")
                return IOHandler.run()

        handlers = handlers if handlers is not None else cls.get_default_handlers()
        cls._reject_pipeline_only_handlers(handlers)
        cls.reject_unqueued_protocols()

        host = AKConfig.get().api.host
        port = AKConfig.get().api.port
        cls._log.info(f"Agent Kernel REST API listening on http://{host}:{port}")
        uvicorn.run(app=cls.build_app(handlers), host=host, port=port, reload=False)

    @classmethod
    def _reject_pipeline_only_handlers(cls, handlers: list[RESTRequestHandler] = None) -> None:
        """Refuse to serve a handler that only works inside the queue pipeline.

        :param handlers: The handlers this run was asked to serve.
        :raises AKConfigError: If any of them declares ``requires_pipeline``.
        """
        offenders = sorted({type(handler).__name__ for handler in handlers or [] if getattr(handler, "requires_pipeline", False) is True})
        if offenders:
            from ..core.util.factory import AKConfigError

            raise AKConfigError(
                f"{', '.join(offenders)} require the queue pipeline: serve them with "
                "IOHandler.run(handlers=[...]) instead of RESTAPI.run([...]), which builds a bare "
                "API with no runner to drain what they enqueue"
            )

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
    def reject_unqueued_protocols(cls) -> None:
        """Refuse to serve A2A or agent MCP from an entry point that starts no agent runner.

        Their executors put each request on the input queue and wait for the runner's reply (#780),
        so on a bare API every call would wait out its budget and fail. Called by ``run`` past the
        ``cls is RESTAPI`` hand-off, so subclasses are covered.

        :raises AKConfigError: If ``agent_protocol_surfaces()`` is non-empty.
        """
        surfaces = cls.agent_protocol_surfaces()
        if surfaces:
            from ..core.util.factory import AKConfigError

            raise AKConfigError(
                f"{' and '.join(surfaces)} run agents on the queue pipeline's agent runner, which this entry point does not start: "
                "serve them with IOHandler.run(handlers=[...]), or a plain RESTAPI.run() on the in_memory transport"
            )

    @classmethod
    def build_app(cls, handlers: list[RESTRequestHandler] = None) -> FastAPI:
        """Assemble the complete FastAPI app (handlers, A2A/MCP mounts, custom routers) without serving it.

        Used by run(), and by the pipeline IOHandler, which serves the app through its own
        uvicorn.Server so its main-thread signal handlers can stop it (SIGTERM/SIGINT).

        :param handlers: List of REST request handlers to use (default: get_default_handlers())
        :return: The assembled FastAPI application
        """
        if handlers is None:
            handlers = cls.get_default_handlers()
        if AKConfig.get().cost is not None:
            # Built with the app, so a cost block that cannot be served fails startup rather than every request on the
            # serving loop. Guarded: without a cost block, get() would cache the no-op meter.
            RunMeterFactory.get()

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
