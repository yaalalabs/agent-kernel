"""AG-UI surface: discovery, run routes, and the run lifecycle."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any, ClassVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ...api.handler import AuthorisedRESTRequestHandler
from ...core.chat_service import AgentHandler, ChatService
from ...core.config import AKConfig
from ...core.event import RunPaused
from ...core.model import AgentDescriptor, BaseChatRequest, Principal
from ...core.registry import AgentNotFoundError
from ...core.runtime import Runtime
from .mapping import AGUIMapper
from .run_input import AGUIRunInput
from .state import AGUIState


class AGUIRequestHandler(AuthorisedRESTRequestHandler):
    """AG-UI routes: GET /agents, POST /{agent_name}, and POST / when `agui.default_agent` is set.

    With an `authorization` block the routes answer for the caller (#603): the listing is the agents it may
    see, a run for an agent it may not see is the unknown agent's 404, and a run for one it sees and holds no
    level on is a 403, each decided before a session is loaded, a run enqueued or the stream opened.
    """

    serves_hosted_agents_only: ClassVar[bool] = True
    """
    Whether the handler serves only the agents its own process hosts. This one runs agents in process, so an
    agent a shared registry knows from another process is not listed, not resolved and not accepted as the
    default: every run for it would fail. The queue-mode handler, which enqueues the run, sets it to False.
    """

    def __init__(self):
        """
        :raises ValueError: If the `agui` extra is missing, or `agui.default_agent` names an agent that is not
            exposed on AG-UI: one this handler does not serve, or whose surfaces leave AG-UI out.
        :raises AKConfigError: If no identity provider is configured (the ``AuthorisedRESTRequestHandler``
            rule). The AG-UI routes run agents on a caller's behalf, so they are never served
            anonymously; with nobody able to authenticate, mounting them is a configuration error
            rather than an open surface.
        """
        try:
            import ag_ui.core  # noqa: F401
        except ImportError as e:
            raise ValueError(
                "AG-UI support requires the 'ag-ui-protocol' package, which ships in Agent Kernel's "
                "'agui' extra. Install it with: uv add \"agentkernel[agui]\""
            ) from e

        super().__init__()
        self._log = logging.getLogger("ak.integration.agui")
        self._chat_service = ChatService()

        config = AKConfig.get().agui
        if config.default_agent is not None and not self._is_exposed(config.default_agent):
            unserved = (
                "this process does not host an agent with that id (this handler runs agents in process; "
                "AGUIPipelineRequestHandler serves the ones another process hosts)"
                if self.serves_hosted_agents_only
                else "the agent registry knows no agent with that id yet"
            )
            raise ValueError(
                f"agui.default_agent is '{config.default_agent}', which is not exposed on AG-UI: either "
                f"registry.agents.{config.default_agent}.surfaces leaves out agui, or {unserved}. Load the agent before "
                f"building this handler and expose it on agui, or remove the default_agent setting."
            )

    def _descriptor(self, agent_name: str) -> AgentDescriptor | None:
        """The descriptor of an agent this handler serves, read once.

        An agent this process hosts answers with the descriptor it carries, which is the one it registered,
        so the registry's store is read only for an agent hosted elsewhere, and only by a handler that serves
        those.

        :param agent_name: Agent id.
        :return: The descriptor, or None when this handler does not serve an agent with that id.
        """
        registry = Runtime.current().registry
        hosted = registry.get(agent_name)
        if hosted is not None:
            return hosted.descriptor
        return None if self.serves_hosted_agents_only else registry.descriptor(agent_name)

    def _descriptors(self) -> list[AgentDescriptor]:
        """The descriptors of every agent this handler serves: the hosted agents', or all the registry knows."""
        registry = Runtime.current().registry
        if self.serves_hosted_agents_only:
            return [agent.descriptor for agent in registry.agents().values()]
        return registry.descriptors()

    def _is_exposed(self, agent_name: str) -> bool:
        """Whether an agent is served over AG-UI by this handler.

        :param agent_name: Agent id to test.
        :return: True when this handler serves the agent and its descriptor's surfaces include AG-UI
            (they do when the descriptor names none).
        """
        descriptor = self._descriptor(agent_name)
        return descriptor is not None and descriptor.exposed_on("agui")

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
        runner streams), so the queue-mode handler resolves an agent its process does not host and
        enqueues the run for the process that does. This handler runs agents itself and resolves only
        the ones it hosts (`serves_hosted_agents_only`).

        The descriptor is read once (`_descriptor`). For an agent hosted elsewhere that is a store read,
        which blocks, which is why the caller runs this off the event loop.

        With an `authorization` block the access gate is asked with that same descriptor, so the
        decision costs no second read. It is asked before the streaming check: the 400 names the
        agent's framework, which is not for a caller who may not see the agent.

        :param agent_name: Agent id taken from the route path.
        :param principal: Who the run is for; the anonymous principal when omitted.
        :return: The agent's descriptor: the hosted agent's own, else the registry's record.
        :raises HTTPException: 404 when the agent is unknown, not served by this handler, not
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
            # From the descriptors, which carry whether the runner streams: the hosted agents' for this handler,
            # everything the registry knows for the queue-mode one. In id order, the same from every process.
            served = self._descriptors()
            gate = Runtime.access_gate()
            if gate is not None:
                # Among what this handler serves, so the direct one never lists the registry's store for it.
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

        Shared verbatim with the queue-mode handler (spec #710 §7) so the two execution models
        cannot drift on the 404/400 contract. `to_requests` runs here, before anything is stored,
        so a rejected part (audio, video) leaves nothing behind.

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
        """Validate a run request and hand back the event stream.

        Everything that can still be reported as an HTTP status happens here, before the response
        begins: authorisation, agent resolution, body parsing, and request mapping. `to_requests`
        runs before the session is written so a rejected part (audio, video) cannot leave state
        behind. Once `_events` starts yielding, the status is already sent and the only way to
        report a failure is a `RunError` event.

        :param agent_name: Agent to run.
        :param request: Incoming request carrying the RunAgentInput body.
        :return: A streaming response of encoded AG-UI events.
        :raises HTTPException: 400 for an unparsable or unusable body, 404/400 from agent
                               resolution, 500 when no session could be created.
        """
        from ag_ui.encoder import EventEncoder

        from ...identity.credential.manager import CredentialManager

        # Until the stream starts no run owns the request's credential, so a refusal releases it (#603).
        async with CredentialManager.released_on_error(self._caller(request)):
            principal, agent, run_input, requests = await self._resolve_run_inputs(agent_name, request)

            handler = self._chat_service.prepare_agent_handler(run_input.thread_id, agent_name, surface="agui", principal=principal)
            session = handler.service.session if handler.service is not None else None
            if session is None:
                self._log.error(f"Agent '{agent_name}' was resolved but AgentService could not select it, so no session was created.")
                raise HTTPException(status_code=500, detail=f"Agent '{agent_name}' could not be selected for this run")
            AGUIRunInput.set_agui_session_keys(session, run_input)
            self._warn_if_unreadable(agent, run_input)

            state_before = AGUIState.snapshot_state(session)
            encoder = EventEncoder(accept=request.headers.get("accept"))  # type: ignore[arg-type]
        stream = self._events(encoder, handler, requests, run_input, state_before, principal)
        return StreamingResponse(stream, media_type=encoder.get_content_type())

    async def _events(
        self,
        encoder: Any,
        handler: AgentHandler,
        requests: list,
        run_input: Any,
        state_before: dict | None,
        principal: Principal,
    ) -> AsyncGenerator[str, None]:
        """Yield the run's encoded AG-UI events.

        `RunStarted` first, then the run's events, then exactly one of `RunFinished` or `RunError` —
        the protocol's bracket, which holds even when the run fails, because a client waits on that
        terminal event. Every failure is therefore reported as `RunError` rather than raised: the
        HTTP status is long gone by the time this generator runs.

        The `StateSnapshot` is emitted **only when the state actually changed**, which is why the
        caller captures `state_before` before the run: a turn that touches nothing re-syncs nothing.

        :param encoder: The SDK's EventEncoder, matched to the request's Accept header.
        :param handler: Prepared AgentHandler holding the selected agent and loaded session.
        :param requests: The mapped AgentRequest list to run.
        :param run_input: The parsed RunAgentInput, for thread and run ids.
        :param state_before: Deep copy of the AG-UI state taken before the run.
        :param principal: The caller, published by Runtime for the run.
        :return: An async generator of encoded SSE payloads.
        """
        from ag_ui.core import RunErrorEvent, RunFinishedEvent, RunStartedEvent, StateSnapshotEvent

        yield encoder.encode(RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id, parent_run_id=run_input.parent_run_id))
        paused: Any | None = None

        service = handler.service
        session = service.session if service is not None else None
        agent = service.agent if service is not None else None
        if session is None or agent is None:
            yield encoder.encode(RunErrorEvent(message="The agent session is no longer available for this run"))
            return

        agent_name = agent.name
        error: str | None = None
        # The client's run id correlates the run when it is a valid request id; otherwise Runtime mints one.
        try:
            request_id = BaseChatRequest.check_request_id(run_input.run_id)
        except ValueError:
            request_id = None
        try:
            async for chunk in handler.run_stream_async(requests, principal=principal, request_id=request_id):
                if chunk.error:
                    error = chunk.error
                    continue
                if chunk.event is None:
                    continue
                if isinstance(chunk.event, RunPaused):
                    # Carried to the terminal event rather than mapped mid-stream: in this protocol
                    # a pause is an *outcome* of the run, not something that happened during it.
                    paused = chunk.event
                    continue
                agui_event = AGUIMapper.to_agui(chunk.event)
                if agui_event is not None:
                    yield encoder.encode(agui_event)
        except Exception as e:
            self._log.exception(f"AG-UI run failed for agent '{agent_name}'")
            yield encoder.encode(RunErrorEvent(message=str(e)))
            return

        if error is not None:
            yield encoder.encode(RunErrorEvent(message=error))
            return

        # Before the terminal event, so a client resuming from the snapshot has it in hand.
        state_after = AGUIState.read_state(session)
        if state_after != state_before:
            yield encoder.encode(StateSnapshotEvent(snapshot=state_after))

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
