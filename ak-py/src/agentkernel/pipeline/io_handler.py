import logging
from typing import TYPE_CHECKING

import uvicorn

from ..api.handler import RESTRequestHandler
from ..core.config import AKConfig
from ..core.model import ExecutionMode
from ..core.util.factory import AKConfigError
from .agent_runner import AgentRunner, RealtimeAgentRunner, StreamAgentRunner
from .request_handler import RequestHandler
from .response_handler import ResponseHandler
from .response_store.factory import ResponseStoreFactory
from .thread_runner import ThreadRunner
from .transport.base import QueueTransportFactory
from .ws.base import WebSocketHandlerABC

if TYPE_CHECKING:  # pragma: no cover: typing only, so pipeline keeps importing core and api only
    from ..integration.adapter.poller import PollerRunner


class IOHandler:
    """Pipeline IO entry point (spec #495 §8): REST API + Response Handler as peer threads,
    plus the Agent Runner in-process when the transport is in_memory.

    Topology by transport:

    - ``in_memory``: single-process: all five pipeline components in one process (this is what
      a plain ``RESTAPI.run()`` boots on a laptop), co-hosting the WebSocket gateway handlers
      in async mode, which needs an ``identity`` block for the handshake, since a separate
      gateway process cannot share an in-process queue.
    - broker transports: this process serves the plain-REST API and delivers responses;
      ``AgentRunner.run()`` and, in WS modes, ``WebSocketGateway.run()`` are their own
      containers.
    """

    _log = logging.getLogger("ak.pipeline.io_handler")

    @classmethod
    def run(
        cls,
        handlers: list[RESTRequestHandler] | None = None,
        pollers: list["PollerRunner"] | None = None,
        request_handler: RequestHandler | None = None,
        ws_handler: WebSocketHandlerABC | None = None,
    ) -> None:
        """Boot the pipeline topology this configuration implies and serve until shutdown.

        On the ``in_memory`` transport in async mode the WebSocket gateway (the ``/ws`` route plus
        the push endpoint) is co-hosted here, which requires an ``identity`` block: the connection
        is keyed by the subject the configured provider authenticates. Broker topologies
        authenticate at their standalone gateway instead (``WebSocketGateway.run()``).

        :param handlers: Optional REST handlers mounted **alongside** the pipeline's chat route,
            which is always served (a queue producer is not optional — see ``request_handler`` to
            substitute a different one). Mounting an optional surface is the application's job
            here, as it is for the Slack and schedule handlers.
        :param pollers: Optional integration pollers (``PollerRunner``), co-hosted as peer
            threads on the ``in_memory`` transport only. On a broker transport they are their own
            containers (``PollerRunner.run(adapter)``), so poller count never tracks the replica
            count of this request-bound tier; passing them there logs a warning and starts none.
        :param request_handler: Replaces the pipeline's own ``RequestHandler`` on the chat route
            — it does not join it, because both own ``POST /api/v1/chat`` and FastAPI would serve
            whichever registered first, silently. This is the seam a capability that has to act on
            a chat request *before* it is enqueued mounts on: ``ThreadRequestHandler`` records the
            user message here. Must be a ``RequestHandler`` (the queue producer is not optional).
        :param ws_handler: Delivers WebSocket replies in place of the default pod push, for a
            deployment whose sockets live elsewhere (ECS passes the API Gateway handler). When set,
            the pod-push prerequisites (push token, shared connection store) are not required.
        :raises AKConfigError: If the topology is unusable, or ``request_handler`` is not a
            ``RequestHandler``.
        """
        cls._validate_request_handler(request_handler)
        config = AKConfig.get()
        execution = config.execution
        mode = execution.mode
        transport_type = QueueTransportFactory.resolve_type()
        cls.check_deployment(transport_type, config, pod_push=ws_handler is None)

        single_process = transport_type == "in_memory"
        # REALTIME is deliberately absent: its replies go through the integration gateway adapter,
        # never the WebSocket push endpoint, so it needs no shared connection store (matching
        # ``_validate_topology``, which exempts it from the push token for the same reason).
        if not single_process and execution.is_websocket and ws_handler is None:
            from .ws.push import default_connection_store

            # Raises on session backends without a connection store; a process-local store
            # cannot tell this process where another pod's sockets are.
            if not default_connection_store().shared:
                raise AKConfigError(
                    "WebSocket delivery over a broker transport needs a shared connection store: " "configure session.type redis, valkey or dynamodb"
                )
        ws_cohosted = single_process and execution.is_websocket
        cls._log.info(
            f"IOHandler starting: mode={(mode or ExecutionMode.REST_SYNC).value}, message_type={execution.resolved_message_type.value}, "
            f"transport={transport_type}, "
            f"topology={'single-process' if single_process else 'multi-process'}, websocket={'co-hosted' if ws_cohosted else 'off'}"
        )

        from ..api.http import RESTAPI  # local import: RESTAPI.run() lazily imports this module

        handlers = [request_handler or RequestHandler(), *(handlers or [])]
        if ws_cohosted:
            from .ws.endpoint import PushEndpointHandler
            from .ws.handler import PipelineWebSocketHandler

            handlers += [PipelineWebSocketHandler(), PushEndpointHandler()]

        # Serve through our own uvicorn.Server (not RESTAPI.run/uvicorn.run) so the main-thread
        # signal handlers below can stop it: uvicorn only installs its own handlers when it runs
        # on the main thread, and here it runs on the rest-api worker thread.
        host, port = config.api.host, config.api.port
        cls._log.info(f"Agent Kernel REST API listening on http://{host}:{port}")
        server = uvicorn.Server(uvicorn.Config(app=RESTAPI.build_app(handlers=handlers), host=host, port=port))
        cls._install_signal_handlers(server)

        tasks = [
            ThreadRunner.Task(
                execution_function=server.run,
                thread_name="rest-api",
                stop_all_on_failure=True,
                graceful=True,
                awaited_on_shutdown=False,  # exits via server.should_exit on signals, not shutdown_event
            ),
            ThreadRunner.Task(
                # exit_on_shutdown=False: the nested loop returns after draining (finishing its
                # in-flight work); only this outer ThreadRunner.run ends the process, once every
                # pipeline loop has reported in.
                execution_function=lambda: ResponseHandler(ws_handler=ws_handler).start(exit_on_shutdown=False),
                thread_name="response-handler",
                stop_all_on_failure=True,
            ),
        ]
        if single_process:

            if mode == ExecutionMode.REALTIME:
                runner = RealtimeAgentRunner()
            elif execution.is_delta:
                runner = StreamAgentRunner()
            else:
                runner = AgentRunner()

            tasks.append(
                ThreadRunner.Task(
                    execution_function=lambda: runner.start(exit_on_shutdown=False), thread_name="agent-runner", stop_all_on_failure=True
                )
            )
            for poller in pollers or []:
                tasks.append(
                    ThreadRunner.Task(
                        execution_function=lambda p=poller: p.start(exit_on_shutdown=False),
                        thread_name=f"poller-{poller.adapter.name}",
                        stop_all_on_failure=True,
                    )
                )
        elif pollers:
            cls._log.warning(
                f"pollers ignored: they are co-hosted here only on the in_memory transport "
                f"(transport={transport_type}); on broker transports start PollerRunner.run(adapter) as its own container"
            )

        ThreadRunner.run(tasks=tasks, max_workers=len(tasks))

    @classmethod
    def _install_signal_handlers(cls, server: uvicorn.Server) -> None:
        """Restore container-grade shutdown for the pipeline topology (spec §8).

        Delegates to the shared ThreadRunner handler (which covers the PID-1 rationale and the
        exit-code-0 drain), adding the IOHandler-specific step: stopping the embedded uvicorn
        server via ``should_exit``, since uvicorn installs its own handlers only when it runs on
        the main thread and here it runs on the rest-api worker thread.
        """

        def _stop_uvicorn() -> None:
            server.should_exit = True

        ThreadRunner.install_shutdown_signal_handlers(cls._log, on_shutdown_signal=_stop_uvicorn)

    @classmethod
    def _validate_request_handler(cls, request_handler: RequestHandler | None) -> None:
        """Refuse a chat-route handler that does not enqueue.

        The route this substitutes for is the pipeline's queue producer. A direct-execution
        handler (``AgentRESTRequestHandler`` and its thread subclass) serves the same path but
        runs the agent in-process, so it would answer every request here while the agent-runner
        thread idles beside it — the silent bypass ``RESTAPI._reject_pipeline_only_handlers``
        refuses from the other direction, and nothing about the response would reveal it.

        :param request_handler: The substitute handler, or None to keep the pipeline's own.
        :raises AKConfigError: If it is not a ``RequestHandler``.
        """
        if request_handler is None or isinstance(request_handler, RequestHandler):
            return
        raise AKConfigError(
            f"{type(request_handler).__name__} is not a pipeline RequestHandler: it executes in-process "
            "instead of enqueueing, so the chat route would bypass the runner entirely. Pass a "
            "RequestHandler subclass as request_handler, or mount this one with handlers=[...] if it "
            "serves a different route"
        )

    @classmethod
    def check_deployment(cls, transport_type: str, config, pod_push: bool = True) -> None:
        """The startup checks every entry point that serves the pipeline runs: topology fail-fasts, then the no-agents warning.

        Public so a host with its own server process (the Lambda protocol host and stream server) runs the same checks as ``run``.

        :param transport_type: The resolved queue transport type.
        :param config: The ``AKConfig`` to check.
        :param pod_push: False when the caller supplies its own WebSocket delivery, which needs no push token.
        :raises AKConfigError: If the topology is unusable.
        """
        cls._validate_topology(transport_type, config, pod_push=pod_push)
        cls._warn_if_no_agents(config)

    @classmethod
    def _validate_topology(cls, transport_type: str, config, pod_push: bool = True) -> None:
        """Fail fast on unsupported/incoherent topology combinations (spec §9, §10).

        :param pod_push: False when the caller supplies its own WebSocket delivery, which needs no
            push token.
        """
        AgentRunner._validate_credential_store(transport_type, config)
        execution = config.execution
        if execution.is_websocket and transport_type == "in_memory" and getattr(config, "identity", None) is None:
            raise AKConfigError(
                "async (WebSocket) mode co-hosts the gateway here: add an identity block, the connection is keyed by the authenticated subject"
            )
        # REALTIME is deliberately absent: its replies go through the integration adapter, not
        # the WebSocket push endpoint, so it needs no push token.
        if execution.is_websocket and transport_type != "in_memory" and pod_push:
            # This process's Response Handler pushes replies to the gateway pods: it needs the
            # shared secret (and, checked at delivery setup, the shared connection store).
            from .ws.push import push_auth_token, push_auth_token_sources

            if not push_auth_token(config):
                raise AKConfigError(
                    "WebSocket delivery over a broker transport needs websocket_api.push_auth_token: "
                    f"the Response Handler authenticates its pushes to the gateway pods with it. Set {push_auth_token_sources()}"
                )
        if transport_type != "in_memory" and not execution.is_websocket and execution.mode != ExecutionMode.REALTIME:
            # REST modes only (spec §10): the enqueueing or polling pod and the consuming pod
            # can differ, so replies must travel through a shared store. WebSocket modes never
            # touch the response store: replies push to the gateway pods instead.
            response_store_config = config.execution.response_store
            if response_store_config is None or response_store_config.type in (None, "in_memory"):
                raise AKConfigError(
                    "multi-process REST queue modes need a shared response store (redis, valkey or dynamodb): "
                    "the in_memory store is single-process only"
                )
            # SSE replies are read back chunk by chunk on whichever pod holds the REST request, so
            # the shared store must be able to stream chunks. Building the store does not connect.
            if execution.is_sse and not ResponseStoreFactory.create().supports_chunk_streaming():
                raise AKConfigError(
                    f"execution.mode rest_sync with message_type delta (SSE) on the {transport_type} transport needs a "
                    f"response store that can stream chunks; {response_store_config.type} cannot. Use a chunk-capable "
                    "store, or execution.mode async with message_type delta (WebSocket)"
                )
        if transport_type != "in_memory":
            from ..api.http import RESTAPI  # local import: RESTAPI.run() lazily imports this module

            # A2A and MCP callers wait for the runner's reply in the response store whatever the
            # mode is (#780), so in WebSocket and realtime modes too the store must be shared.
            surfaces = RESTAPI.agent_protocol_surfaces(config)
            response_store_config = config.execution.response_store
            if surfaces and (response_store_config is None or response_store_config.type in (None, "in_memory")):
                raise AKConfigError(
                    f"{' and '.join(surfaces)} over a broker transport need a shared response store (redis, valkey or dynamodb) in every "
                    "execution mode: their callers wait there for the agent runner's reply"
                )

    @classmethod
    def _warn_if_no_agents(cls, config) -> None:
        """Warn when A2A or agent MCP is on but the agent registry knows no agents.

        A2A cards and MCP agent tools are built from the registry's descriptors when this process
        mounts them, even though the agents run on the agent runner. The registry knows an agent
        either because this process loaded its module or because a shared registry holds the
        descriptor another process registered. A split deployment whose IO process has neither
        would serve an empty catalog without saying why. A warning rather than an error: the
        process still serves everything else.

        A diagnostic never ends the process. When the registry's store cannot be read this says so and
        returns: mounting the surfaces reads the same store next and raises its own error, which is
        the one that should stop the start, since cards and tools built from an unread registry would
        stay empty until a restart.
        """
        from ..api.http import RESTAPI  # local import: RESTAPI.run() lazily imports this module
        from ..core.runtime import Runtime

        surfaces = RESTAPI.agent_protocol_surfaces(config)
        if not surfaces:
            return
        try:
            empty = Runtime.current().registry.is_empty()
        except Exception as e:
            cls._log.warning(f"{' and '.join(surfaces)} enabled, but this process could not read the agent registry to check it knows any agent: {e}")
            return
        if empty:
            cls._log.warning(
                f"{' and '.join(surfaces)} enabled but the agent registry knows no agents: the A2A catalog and the MCP agent tool "
                "list will be empty, and per-agent A2A routes are not mounted, so they return 404. Import the same agent modules "
                "here as in the agent runner, or share the registry the agent runner registers into (registry.type: redis, "
                "valkey or dynamodb) and start the runner first: cards and tools are built from the registry when this process "
                "mounts them"
            )
