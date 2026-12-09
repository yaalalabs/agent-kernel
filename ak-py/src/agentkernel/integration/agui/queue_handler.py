"""AG-UI surface: discovery, run routes, and the run lifecycle, over the queue pipeline (spec #710)."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ...api.handler import AuthorisedRESTRequestHandler
from ...core.config import AKConfig
from ...core.event import RunPaused
from ...core.model import AgentDescriptor, Principal, StreamChunk
from ...core.multimodal.storage import AttachmentStorageManager
from ...core.registry import AgentNotFoundError
from ...core.runtime import Runtime
from ...core.util.factory import AKConfigError
from ...pipeline.envelope import ATTR_AGUI
from ...pipeline.producer import RequestProducer
from ...pipeline.response_store.factory import ResponseStoreFactory
from ...pipeline.transport.base import QueueTransportFactory
from .mapping import AGUIMapper
from .run_input import AGUIRunEnvelope, AGUIRunInput, AGUIRunRequest

# The key the runner uses for its end-of-run state snapshot, which is not a StreamChunk.
AGUI_STATE_CHUNK_KEY = "agui_state"

ATTACHMENTS_DISABLED_ERROR = (
    "This AG-UI request carries an attachment, but multimodal support is disabled. "
    "Set multimodal.enabled: true, or send the request without attachments."
)
SESSION_CACHE_ERROR = (
    "multimodal.storage_type 'session_cache' keeps attachment bytes inside the session copy of the "
    "process that wrote them, so the agent runner cannot resolve them. Use in_memory, redis or dynamodb."
)


class AGUIPipelineRequestHandler(AuthorisedRESTRequestHandler):
    """AG-UI routes: GET /agents, POST /{agent_name}, and POST / when `agui.default_agent` is set.

    The edge keeps the caller's SSE socket, enqueues the run, and drains the reply back out of the
    response store that the Response Handler writes into. It lists and resolves every agent the
    registry knows, hosted in this process or not, since the run goes to the process that hosts it.
    The registry has to know them: the process imports the agent modules, or shares the registry the
    agent runner registers into. Mount it with ``RESTGateway.run(handlers=[AGUIPipelineRequestHandler()])``.

    With an `authorization` block the routes answer for the caller (#603): the listing is the agents it may
    see, a run for an agent it may not see is the unknown agent's 404, and a run for one it sees and holds no
    level on is a 403, each decided before a run is enqueued or the stream opened.
    """

    def __init__(self):
        """
        :raises ValueError: If the `agui` extra is missing, or `agui.default_agent` names an agent that is not
            exposed on AG-UI: one the agent registry does not know yet, or whose surfaces leave AG-UI out.
        :raises AKConfigError: If no identity provider is configured (the ``AuthorisedRESTRequestHandler``
            rule), or the configured stores cannot serve a run from another process. The AG-UI routes run
            agents on a caller's behalf, so they are never served anonymously; with nobody able to
            authenticate, mounting them is a configuration error rather than an open surface.
        """
        try:
            import ag_ui.core  # noqa: F401
        except ImportError as e:
            raise ValueError(
                "AG-UI support requires the 'ag-ui-protocol' package, which ships in Agent Kernel's "
                "'agui' extra. Install it with: uv add \"agentkernel[agui]\""
            ) from e

        super().__init__()
        self._log = logging.getLogger("ak.integration.agui.queue_handler")

        config = AKConfig.get().agui
        if config.default_agent is not None and not self._is_exposed(config.default_agent):
            raise ValueError(
                f"agui.default_agent is '{config.default_agent}', which is not exposed on AG-UI: either "
                f"registry.agents.{config.default_agent}.surfaces leaves out agui, or the agent registry knows no agent "
                f"with that id yet. Load the agent before building this handler and expose it on agui, or remove the "
                f"default_agent setting."
            )
        self._validate_topology()
        # Every route resolves the agent from its descriptor in the registry this process reads, so a web tier that
        # loads no agent and shares no registry would list none and answer every run with a 404.
        self._warn_if_no_agents_known(self._log, "AG-UI", "the agent list is empty and every run is a 404")
        self._store = ResponseStoreFactory.create()
        self._producer = RequestProducer()

    def _descriptor(self, agent_name: str) -> AgentDescriptor | None:
        """The descriptor of an agent this handler serves, read once.

        An agent this process hosts answers with the descriptor it carries, which is the one it registered,
        so the registry's store is read only for an agent hosted elsewhere.

        :param agent_name: Agent id.
        :return: The descriptor, or None when the registry knows no agent with that id.
        """
        registry = Runtime.current().registry
        hosted = registry.get(agent_name)
        if hosted is not None:
            return hosted.descriptor
        return registry.descriptor(agent_name)

    def _descriptors(self) -> list[AgentDescriptor]:
        """The descriptors of every agent the registry knows, hosted in this process or not."""
        return Runtime.current().registry.descriptors()

    def _is_exposed(self, agent_name: str) -> bool:
        """Whether an agent is served over AG-UI by this handler.

        :param agent_name: Agent id to test.
        :return: True when this handler serves the agent and its descriptor's surfaces include AG-UI
            (they do when the descriptor names none).
        """
        descriptor = self._descriptor(agent_name)
        return descriptor is not None and descriptor.exposed_on("agui")

    @staticmethod
    def _validate_topology() -> None:
        """Refuse a configuration whose pieces cannot reach each other, before the first request.

        The attachment check is the least obvious of the three: the edge offloads attachment bytes
        before enqueueing (see ``_run``) and ``MultimodalPreHook`` resolves the reference in the
        runner, so an unshared store hands the runner an id it cannot look up — a per-request
        failure with nothing wrong at startup.

        :raises AKConfigError: If the response store cannot stream chunks, or any of the response,
                               session and attachment stores is process-local while the agent runs
                               in another process.
        """
        store = ResponseStoreFactory.create()
        transport = QueueTransportFactory.resolve_type()

        if not store.supports_chunk_streaming():
            raise AKConfigError(
                f"AG-UI queue mode needs a chunk-streaming response store: '{type(store).__name__}' cannot stream "
                f"chunks; configure execution.response_store.type as redis or valkey"
            )
        if transport != "in_memory" and not store.shared:
            raise AKConfigError(
                f"response store '{type(store).__name__}' is process-local but the queue transport is '{transport}', "
                f"so the agent runs in another process; configure execution.response_store.type as redis or valkey"
            )
        # The session holds the conversation. A broker means a fleet of runners, so turn 2 can land
        # on a different one than turn 1 and read an empty dict; a restart empties it too. A single
        # replica happens to work, until it is scaled or redeployed, which is why this reads the
        # transport rather than a replica count.
        if transport != "in_memory" and AKConfig.get().session.type.lower() == "in_memory":
            raise AKConfigError(
                f"session store 'in_memory' is single-process only, but the queue transport is '{transport}'; "
                f"configure session.type as redis, valkey, dynamodb, cosmosdb or firestore"
            )
        if AKConfig.get().multimodal.enabled and transport != "in_memory" and not AttachmentStorageManager.store_is_shared():
            raise AKConfigError(
                f"multimodal.storage_type '{AKConfig.get().multimodal.storage_type}' keeps attachments in the process "
                f"that wrote them, but the queue transport is '{transport}', so the agent runs in another one: an "
                f"AG-UI attachment offloaded at the edge would be unresolvable in the runner. Use redis or dynamodb, "
                f"or run the single-process in_memory transport"
            )

    def _warn_if_unreadable(self, agent: AgentDescriptor, run_input: Any) -> None:
        """Warn about inbound fields no tool can read.

        `state`, `forwardedProps` and `context` are stored on the session regardless, but the tools
        that read them are attached only when their config block is enabled. Without this the field
        is accepted and silently unreachable, which looks like the model ignoring the data.

        :param agent: The descriptor of the agent this run resolved to.
        :param run_input: The parsed RunAgentInput.
        """
        from ...core.tool import SystemToolFactory

        agui = getattr(AKConfig.get(), "agui", None)

        def enabled(block_name: str) -> bool:
            """Whether a config block is enabled *and* in scope for this agent."""
            block = getattr(agui, block_name, None)
            return bool(block and block.enabled and SystemToolFactory._agent_allowed(block, agent.id))

        ignored = []
        if run_input.state is not None and not enabled("state"):
            ignored.append(("state", "agui.state"))
        if run_input.forwarded_props is not None and not enabled("client_context"):
            ignored.append(("forwardedProps", "agui.client_context"))
        if run_input.context and not enabled("client_context"):
            ignored.append(("context", "agui.client_context"))

        for field, flag in ignored:
            self._log.warning(
                f"Agent '{agent.id}' received '{field}' but {flag} is not enabled for it, so no tool can read it "
                f"and the value is ignored. Set {flag}.enabled to expose it."
            )

    def _resolve_agent(self, agent_name: str, principal: Principal | None = None) -> AgentDescriptor:
        """Resolve a path agent name to the descriptor of a streaming-capable agent exposed on AG-UI
        that the caller may run.

        Everything checked here is on the descriptor (that the agent exists, its surfaces, whether its
        runner streams), so the handler resolves an agent its process does not host and enqueues the
        run for the process that does.

        The descriptor is read once (`_descriptor`). For an agent hosted elsewhere that is a store read,
        which blocks, which is why the caller runs this off the event loop.

        With an `authorization` block the access gate is asked with that same descriptor, so the
        decision costs no second read. It is asked before the streaming check: the 400 names the
        agent's framework, which is not for a caller who may not see the agent.

        :param agent_name: Agent id taken from the route path.
        :param principal: Who the run is for; the anonymous principal when omitted.
        :return: The agent's descriptor: the hosted agent's own, else the registry's record.
        :raises HTTPException: 404 when the agent is unknown, not
                               exposed *or* one the caller may not see: deliberately
                               indistinguishable, so the surface never confirms that a hidden name
                               exists. 403 when the caller sees the agent and holds no level on it.
                               400 when the agent's runner cannot stream.
        """
        not_found = HTTPException(status_code=404, detail=f"Agent '{agent_name}' not found")
        descriptor = self._descriptor(agent_name)
        if descriptor is None or not descriptor.exposed_on("agui"):
            raise not_found
        gate = Runtime.access_gate()
        if gate is not None:
            try:
                gate.authorize_agent(principal or Principal.anonymous(), descriptor.id, descriptor=descriptor)
            except AgentNotFoundError:
                raise not_found from None
            except PermissionError as refusal:
                raise HTTPException(status_code=403, detail=str(refusal)) from None
        if not descriptor.supports_streaming:
            raise HTTPException(
                status_code=400,
                detail=f"Agent '{agent_name}' runs on the '{descriptor.runner}' framework, whose Agent Kernel runner "
                f"does not implement streaming yet. AG-UI delivers a run as a stream of events, so the agent "
                f"becomes reachable here as soon as its runner declares supports_streaming — this is a pending "
                f"capability, not a permanent limit.",
            )
        return descriptor

    def get_router(self) -> APIRouter:
        """Build the AG-UI router under `agui.prefix`.

        The bare-prefix route is registered only when `agui.default_agent` is configured, so an
        unconfigured deployment returns 404 there rather than serving an arbitrary agent.

        With an `authorization` block the policy is checked against the hosted agents and the registry
        first, as the chat routers do: an app that serves its agents over AG-UI alone mounts none of those.

        :return: Router carrying the discovery and run routes.
        :raises AKConfigError: If an `authorization` block cannot be enforced for an agent this process hosts.
        """
        self._validate_access()
        config = AKConfig.get().agui
        router = APIRouter(prefix=config.prefix)

        @router.get("/agents")
        def list_agents(request: Request) -> dict:
            """List the names of agents reachable over AG-UI.

            Names only, deliberately: several adapters return the agent's *instructions* from
            get_description(), which would publish the system prompt to every authorised caller.

            :param request: Incoming request, for authorisation.
            :return: {"agents": [name, ...]}.
            """
            principal = self._resolve_user(request)
            # From the descriptors, which carry whether the runner streams: everything the registry knows.
            # In id order, the same from every process.
            served = self._descriptors()
            gate = Runtime.access_gate()
            if gate is not None:
                # Among the descriptors in hand, so the gate does not list the registry a second time.
                served = gate.visible_agents(principal, served)
            descriptors = sorted(served, key=lambda descriptor: descriptor.id)
            return {"agents": [descriptor.id for descriptor in descriptors if descriptor.supports_streaming and descriptor.exposed_on("agui")]}

        @router.post("/{agent_name}")
        async def run_agent(agent_name: str, request: Request) -> StreamingResponse:
            """Run the named agent.

            :param agent_name: Agent name from the path.
            :param request: Incoming request carrying the RunAgentInput body.
            :return: The AG-UI event stream.
            """
            return await self._run(agent_name, request)

        default_agent = config.default_agent
        if default_agent is not None:

            @router.post("")
            async def run_default_agent(request: Request) -> StreamingResponse:
                """Run `agui.default_agent`.

                The caller named no agent, so a default it cannot have is not named to it either: the
                answer is the 404 this route gives when no default agent is configured.

                :param request: Incoming request carrying the RunAgentInput body.
                :return: The AG-UI event stream.
                """
                try:
                    return await self._run(default_agent, request)
                except HTTPException as refused:
                    if refused.status_code == 404:
                        raise HTTPException(status_code=404) from None
                    raise

        return router

    @staticmethod
    def _caller(request: Request) -> Principal | None:
        """The principal the identity dependency put on the request, or None before it ran (a bare mount)."""
        return getattr(getattr(request, "state", None), "principal", None)

    async def _resolve_run_inputs(self, agent_name: str, request: Request) -> tuple[Principal, AgentDescriptor, Any, list]:
        """Everything that can still be reported as an HTTP status, before any state is written.

        `to_requests` runs here, before anything is stored or enqueued, so a rejected part (audio,
        video) leaves nothing behind.

        :param agent_name: Agent to run.
        :param request: Incoming request carrying the RunAgentInput body.
        :return: The caller's principal, the agent's descriptor, the parsed run input, and the mapped requests.
        :raises HTTPException: 401 for a request nothing authenticated, 400 for an unparsable or
            unusable body, 404/403/400 from agent resolution.
        """
        principal = self._resolve_user(request)
        # Off the event loop: over a shared registry, resolving an agent hosted elsewhere reads the store.
        agent = await asyncio.to_thread(self._resolve_agent, agent_name, principal)

        try:
            body = await request.json()
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Request body is not valid JSON: {e}")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Request body must be a RunAgentInput object")

        run_input = AGUIRunInput.parse(body)
        return principal, agent, run_input, AGUIRunInput.to_requests(run_input)

    async def _run(self, agent_name: str, request: Request) -> StreamingResponse:
        """Enqueue the run and hand back the event stream the store will fill.

        Everything that can still be reported as an HTTP status happens in ``_resolve_run_inputs``,
        before anything is enqueued. It writes no session: the runner owns that lifecycle, and the
        client's inbound values travel on the body instead (spec #710 §5-6).

        :param agent_name: Agent to run.
        :param request: Incoming request carrying the RunAgentInput body.
        :return: A streaming response of encoded AG-UI events.
        :raises HTTPException: 400/404 from resolution, parsing, the envelope budget or attachments.
        """
        from ag_ui.encoder import EventEncoder

        from ...identity.credential.manager import CredentialManager

        # Until the message is on the queue no runner owns the request's credential, so a refusal releases it (#603).
        async with CredentialManager.released_on_error(self._caller(request)):
            principal, agent, run_input, requests = await self._resolve_run_inputs(agent_name, request)
            envelope = AGUIRunEnvelope.build(run_input)
            envelope.reject_if_oversized()
            self._warn_if_unreadable(agent, run_input)

            # Bytes must not ride the queue: brokers cap a message far below api.max_file_size.
            requests, _ = AttachmentStorageManager.offload(
                run_input.thread_id,
                requests,
                attachments_disabled_error=ATTACHMENTS_DISABLED_ERROR,
                session_cache_error=SESSION_CACHE_ERROR,
            )

            request_id = uuid4().hex
            # Offload the sync send so it doesn't block the event loop, as the REST handler does.
            await asyncio.to_thread(
                self._producer.enqueue,
                # The caller's principal rides the body: the runner publishes it for the run (#603).
                # The agent travels by its id: the edge resolved a descriptor, and need not host the agent.
                # The surface travels too: the runner selects the agent as one served on `agui`.
                AGUIRunRequest(session_id=run_input.thread_id, agent=agent.id, requests=requests, agui=envelope, principal=principal, surface="agui"),
                request_id=request_id,
                attributes={ATTR_AGUI: "1"},
                group_id=run_input.thread_id,
            )
        self._log.info(f"AG-UI enqueued: request_id={request_id}, thread_id={run_input.thread_id}, agent={agent.id}")

        encoder = EventEncoder(accept=request.headers.get("accept"))  # type: ignore[arg-type]
        return StreamingResponse(self._events_from_store(encoder, request_id, run_input), media_type=encoder.get_content_type())

    async def _events_from_store(self, encoder: Any, request_id: str, run_input: Any) -> AsyncGenerator[str, None]:
        """Yield the run's encoded AG-UI events, drained from the response store.

        The protocol's bracket: `RunStarted` first, exactly one of `RunFinished` or `RunError`
        last, so a client never waits on a terminal event that does not
        come. The HTTP status is already sent by the time this runs, so every failure — a timeout,
        a runner that gave up, a dead store — is reported as `RunError` rather than raised.

        The runner's state snapshot arrives as a chunk rather than a StreamChunk event, because
        only the runner can compute it (a cached session store hands the edge back its own copy).

        A pause is carried to the terminal event rather than mapped mid-stream: in this protocol it
        is an *outcome* of the run, not something that happened during it.

        :param encoder: The SDK's EventEncoder, matched to the request's Accept header.
        :param request_id: The enqueued run's id, which is also its chunk stream's key.
        :param run_input: The parsed RunAgentInput, for thread and run ids.
        :return: An async generator of encoded SSE payloads.
        """
        from ag_ui.core import RunErrorEvent, RunFinishedEvent, RunStartedEvent, StateSnapshotEvent

        yield encoder.encode(RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id, parent_run_id=run_input.parent_run_id))

        chunks = self._store.stream(request_id)
        error: str | None = None
        paused: Any | None = None
        try:
            while True:
                # The store's stream is a blocking iterator; a worker thread keeps the event loop free.
                chunk = await asyncio.to_thread(next, chunks, None)
                if chunk is None:
                    break
                if AGUI_STATE_CHUNK_KEY in chunk:
                    yield encoder.encode(StateSnapshotEvent(snapshot=chunk[AGUI_STATE_CHUNK_KEY]))
                    continue
                payload = StreamChunk.model_validate(chunk)
                if payload.error:
                    error = payload.error
                    continue
                if payload.event is None:
                    continue
                if isinstance(payload.event, RunPaused):
                    paused = payload.event
                    continue
                agui_event = AGUIMapper.to_agui(payload.event)
                if agui_event is not None:
                    yield encoder.encode(agui_event)
        except TimeoutError:
            self._log.warning(f"AG-UI stream timed out for request_id={request_id}", exc_info=True)
            yield encoder.encode(RunErrorEvent(message="The run produced no response in time"))
            return
        except Exception:
            self._log.exception(f"AG-UI stream delivery failed for request_id={request_id}")
            yield encoder.encode(RunErrorEvent(message="The run could not be delivered"))
            return
        finally:
            # Offloaded like the enqueue: blocking on a redis-like store, and this runs on the
            # event loop. The await still completes under the cancellation a disconnect raises.
            await asyncio.to_thread(self._store.close_stream, request_id)

        if error is not None:
            yield encoder.encode(RunErrorEvent(message=error))
            return

        if paused is not None:
            yield encoder.encode(
                RunFinishedEvent(
                    thread_id=run_input.thread_id,
                    run_id=run_input.run_id,
                    outcome=self._interrupt_outcome(paused),
                )
            )
            return

        yield encoder.encode(RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id))

    @staticmethod
    def _interrupt_outcome(paused: Any) -> Any:
        """Map a `RunPaused` onto the protocol's interrupt outcome.

        `kind` passes through as `reason` untranslated: `reason` is a free-form string, not a closed
        enum, so no translation table is needed — including for any kind Agent Kernel adds later.

        What the protocol has no field for rides in `metadata` rather than being forced into one that
        means something else: `response_schema` is a JSON Schema, while Agent Kernel's `payload` is
        the question as the framework posed it.

        :param paused: The RunPaused event the run ended with.
        :return: A RunFinishedInterruptOutcome carrying one Interrupt per interruption.
        """
        from ag_ui.core import Interrupt, RunFinishedInterruptOutcome

        interrupts = []
        for interruption in paused.interruptions:
            metadata = {
                key: value
                for key, value in (("tool_name", interruption.tool_name), ("arguments", interruption.arguments), ("payload", interruption.payload))
                if value is not None
            }
            interrupts.append(
                Interrupt(
                    id=interruption.id,
                    reason=interruption.kind,
                    message=interruption.message,
                    tool_call_id=interruption.id if interruption.tool_name else None,
                    metadata=metadata or None,
                )
            )
        return RunFinishedInterruptOutcome(interrupts=interrupts)
