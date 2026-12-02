from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import AsyncGenerator
from threading import RLock
from types import ModuleType
from typing import TYPE_CHECKING
from uuid import uuid4

from singleton_type import Singleton

from ..a2ui.hook import A2UIPostHookFactory
from ..guardrail.guardrail import InputGuardrailFactory, OutputGuardrailFactory
from ..sandbox.hooks import SandboxPreHookFactory
from .base import Agent, Session
from .builder import SessionStoreBuilder
from .config import AKConfig
from .event import MessageEnd, ReasoningEnd, RunPaused, StepEnd, StreamEvent, TextDelta, ToolCallEnd
from .hooks import PostHook, StreamHalt
from .meter import RunMeterFactory
from .model import (
    AgentPausedReplyAny,
    AgentReply,
    AgentReplyAny,
    AgentReplyImage,
    AgentReplyText,
    AgentRequest,
    AgentRequestAny,
    AgentRequestAttachmentRef,
    AgentRequestFile,
    AgentRequestImage,
    AgentRequestText,
    AgentRequestVoice,
    AgentResumeRequestAny,
    Principal,
    SessionOwner,
    StreamChunk,
    ToolFilter,
)
from .multimodal import MultimodalPreHookFactory
from .paused_run import PausedRun, PausedRunState
from .registry import AgentNotFoundError, AgentRegistry, AgentRegistryFactory
from .session import SessionStore

if TYPE_CHECKING:
    from ..identity.authz.gate import AccessGate

# The provider of the agent principal Runtime attaches as the run principal's actor.
AGENT_PRINCIPAL_PROVIDER = "agentkernel"


class StreamBoundaryTracker:
    """
    Remembers which paired events a streamed run has left open, and how to close them.

    Several of the events in `event.py` come in pairs: a `MessageStart` is closed by a `MessageEnd`, a
    `ToolCallStart` by a `ToolCallEnd`. A post-hook can end a run part-way through such a pair by
    raising `StreamHalt`, which would otherwise leave the client holding something that never closes —
    an AG-UI frontend renders an unclosed tool call as work still in progress. `Runtime.stream` tracks
    what it has emitted so its halt path can emit the closes the stream still owes.

    Only events that were actually emitted are observed, never what the runner yielded, so a hook that
    holds, drops or injects a boundary cannot desynchronise the tracker from the client's view.

    Malformed sequences are tolerated rather than rejected: closing an id that was never opened is a
    no-op, and opening one twice keeps the later close. Validating a runner's event sequence is a wider
    contract question than this class, and raising mid-stream would turn a third-party adapter's bug
    into a failed run.

    Internal to `Runtime.stream`, and deliberately not exported from the package.
    """

    def __init__(self) -> None:
        self._open: dict[tuple[str, str], StreamEvent] = {}

    def observe(self, event: StreamEvent) -> None:
        """
        Records an emitted event, opening or closing the boundary it represents.

        The closing event is built when the boundary opens and stored against it, so `drain` needs no
        mapping from a boundary back to its event type. Events that open nothing are ignored.

        :param event: An event that has just been emitted to the client.
        """
        match event.type:
            case "message_start":
                self._open[("message", event.message_id)] = MessageEnd(message_id=event.message_id)
            case "message_end":
                self._open.pop(("message", event.message_id), None)
            case "reasoning_start":
                self._open[("reasoning", event.message_id)] = ReasoningEnd(message_id=event.message_id)
            case "reasoning_end":
                self._open.pop(("reasoning", event.message_id), None)
            case "tool_call_start":
                self._open[("tool", event.tool_call_id)] = ToolCallEnd(tool_call_id=event.tool_call_id)
            case "tool_call_end":
                self._open.pop(("tool", event.tool_call_id), None)
            case "step_start":
                self._open[("step", event.name)] = StepEnd(name=event.name)
            case "step_end":
                self._open.pop(("step", event.name), None)

    def drain(self) -> list[StreamEvent]:
        """
        Returns the closing events for everything still open, innermost first, and forgets them.

        Insertion order is the order the boundaries opened, so reversing it closes the innermost
        boundary first — a tool call opened inside a message is closed before the message. The tracker
        is emptied, since a halted run emits these once and then ends.

        :return: The closing events the run still owes its client, innermost first.
        """
        closes = list(reversed(self._open.values()))
        self._open.clear()
        return closes


class Runtime:
    """
    Runtime class provides the environment for hosting and running agents.
    """

    _current: Runtime | None = None
    _lock: RLock = RLock()
    # System hooks are built on first use, not at import time, because the
    # factories read AKConfig and importing agentkernel must not load it.
    _system_pre_hooks: list | None = None
    _system_post_hooks: list | None = None

    @classmethod
    def _get_system_pre_hooks(cls) -> list:
        if Runtime._system_pre_hooks is None:
            with Runtime._lock:
                if Runtime._system_pre_hooks is None:
                    Runtime._system_pre_hooks = [InputGuardrailFactory.get(), MultimodalPreHookFactory.get(), SandboxPreHookFactory.get()]
        return Runtime._system_pre_hooks

    @classmethod
    def _get_system_post_hooks(cls) -> list:
        if Runtime._system_post_hooks is None:
            with Runtime._lock:
                if Runtime._system_post_hooks is None:
                    Runtime._system_post_hooks = [OutputGuardrailFactory.get(), A2UIPostHookFactory.get()]
        return Runtime._system_post_hooks

    def __init__(self, sessions: SessionStore, registry: AgentRegistry | None = None):
        """
        Initialize the Runtime.

        :param sessions: The session store instance is used to manage agent sessions.
        :param registry: The registry the runtime keeps its agents in; one of its own is built when omitted.
        """
        self._log = logging.getLogger("ak.runtime")
        self._registry = registry if registry is not None else AgentRegistryFactory.build()
        self._sessions = sessions

    @staticmethod
    def current() -> Runtime:
        """
        Return the currently active Runtime instance. By default this is the
        global singleton Runtime instance.

        :return: The currently active runtime instance.
        """
        return Runtime._current or GlobalRuntime.instance()

    @staticmethod
    def access_gate() -> AccessGate | None:
        """
        Returns the access gate that decides this process's runs, or None when no `authorization` block is
        configured, in which case nothing is restricted.

        The enabled-check `core` uses: the authorization package is imported only once the block exists, so a
        process without one never loads it.

        :return: The shared gate, or None.
        :raises AKConfigError: If the `authorization` block cannot be built into an authorizer.
        """
        # A configuration object from before the block existed simply has no authorization.
        if getattr(AKConfig.get(), "authorization", None) is None:
            return None
        from ..identity.authz.gate import AccessGate

        return AccessGate.get()

    def __enter__(self) -> "Runtime":
        """
        Enter the Runtime context manager and set as the current Runtime.

        This method is called when entering a 'with' statement block. It sets
        this runtime instance as the active runtime context.

        :return: The runtime instance itself, allowing it to be used as a context manager in with statements.
        """
        with Runtime._lock:
            if Runtime._current is not None and Runtime._current != self:
                raise Exception("A different runtime is already active")
            Runtime._current = self
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """
        Exit the Runtime context manager and clear the current Runtime.

        This method is called when exiting a 'with' statement block. It clears
        the runtime instance from being the active runtime, performing necessary cleanup.
        """
        with Runtime._lock:
            if Runtime._current is not None and Runtime._current != self:
                raise Exception("A different runtime is currently active")
            Runtime._current = None

    def load(self, module: str) -> ModuleType:
        """
        Loads an agent module dynamically.
        :param module: Name of the module to load.
        :return: The loaded module.

        :raises ModuleNotFoundError: If the specified module cannot be found.
        :raises ImportError: If there's an error during the module import process.
        """
        self._log.debug(f"Loading module '{module}'")
        with self:
            return importlib.import_module(module)

    @property
    def registry(self) -> AgentRegistry:
        """
        Returns the registry the runtime keeps its agents and their descriptors in.
        """
        return self._registry

    def agents(self) -> dict[str, Agent]:
        """
        Returns the agents registered in this runtime, keyed by name.
        :return: The registered agents by name.
        """
        return self._registry.agents()

    def register(self, agent: Agent) -> None:
        """
        Registers an agent in the runtime under its descriptor. Registering an agent that is already registered
        updates the registry with its current descriptor.
        :param agent: The agent to register.
        :raises AgentRegistrationError: If a different agent is already registered under the same name.
        """
        self._registry.register(agent.descriptor, agent)
        self._log.debug(f"Registered agent '{agent.name}'")

    def deregister(self, agent: Agent) -> None:
        """
        Deregisters an agent from the runtime.
        :param agent: The agent to deregister.
        """
        agent_id = agent.descriptor.id
        if self._registry.get(agent_id) is not None:
            self._log.debug(f"Deregistering agent '{agent.name}'")
            self._registry.deregister(agent_id)
        else:
            self._log.warning(f"Agent with name '{agent.name}' is not registered.")

    async def run_pre_hooks(
        self,
        agent: Agent,
        session: Session,
        requests: list[AgentRequest],
    ) -> list[AgentRequest] | AgentReply:
        """
        Runs the shared pre-hook pipeline and validates hook responses. Public so a surface that runs
        no `Runtime.run()` (a realtime call) applies the same hooks in the same order. It takes no session
        lock and clears nothing; the caller owns both.

        :param agent: The agent to run.
        :param session: The session to use for the agent.
        :param requests: The requests to pass through the pre-hook chain.
        :return: A potentially modified request list, or a reply that halts execution.
        """
        self._log.debug(f"Executing pre hooks with agent '{agent.name}' and requests: {requests}")

        pre_hooks = agent.pre_hooks + self._get_system_pre_hooks()  # system pre-hooks are always executed last
        for hook in pre_hooks:
            reply = await hook.on_run(session, agent, requests)
            if isinstance(reply, (AgentReplyText, AgentReplyImage, AgentReplyAny)):
                return reply

            # Validation to ensure the correct type is returned from the hooks. This is important to avoid runtime errors.
            if isinstance(reply, list):
                for item in reply:
                    if not isinstance(
                        item,
                        (AgentRequestText, AgentRequestFile, AgentRequestImage, AgentRequestAny, AgentRequestAttachmentRef, AgentResumeRequestAny),
                    ):
                        raise TypeError(
                            f"PreHook '{hook.name()}' returned an invalid type in the requests list. Expected AgentRequest, got {type(item)}"
                        )
            else:
                raise TypeError(f"PreHook '{hook.name()}' returned an invalid type. Expected list[AgentRequest], got {type(reply)}")
            requests = reply

        return requests

    async def run_stream_input_hooks(
        self, agent: Agent, session: Session, request: AgentRequestVoice
    ) -> tuple[list[AgentRequestVoice], list[AgentRequestText]]:
        """
        Runs one chunk of caller audio through `PreHook.on_stream_input`, agent hooks first then system hooks.

        :param agent: The agent the call belongs to.
        :param session: The call's session.
        :param request: One chunk of caller audio.
        :return: The audio for the model and the text items hooks produced (to be handled as typed text).
                 Both are empty when a hook dropped the chunk.
        :raises TypeError: If a hook returns a single request that is not `AgentRequestVoice`, or a list
                           holding anything but `AgentRequestVoice` / `AgentRequestText`.
        """
        for hook in agent.pre_hooks + self._get_system_pre_hooks():
            result = await hook.on_stream_input(session, agent, request)
            if result is None:
                return [], []
            if isinstance(result, list):
                voice: list[AgentRequestVoice] = []
                text: list[AgentRequestText] = []
                for item in result:
                    if isinstance(item, AgentRequestVoice):
                        voice.append(item)
                    elif isinstance(item, AgentRequestText):
                        text.append(item)
                    else:
                        raise TypeError(
                            f"PreHook '{hook.name()}' returned an invalid type in the input list. Expected AgentRequestVoice or AgentRequestText, got {type(item)}"
                        )
                return voice, text
            if not isinstance(result, AgentRequestVoice):
                raise TypeError(
                    f"PreHook '{hook.name()}' returned type '{type(result).__name__}' for an AgentRequestVoice. Return a list to emit a different type"
                )
            request = result
        return [request], []

    async def _run_event_chain(
        self, post_hooks: list[PostHook], session: Session, requests: list[AgentRequest], agent: Agent, event: StreamEvent
    ) -> tuple[list[StreamEvent], StreamEvent, PostHook | None]:
        """
        Runs one streamed event through `post_hooks` in order.

        :return: The events to emit, the event after any same-type rewrites, and the last hook consulted
                 (the one that dropped or replaced the event, or the final hook; None for an empty list).
        :raises TypeError: If a hook returns a single event of a different type.
        """
        emitted: list[StreamEvent]
        hook: PostHook | None = None
        for hook in post_hooks:
            result = await hook.on_stream_event(session, requests, agent, event)
            if result is None:
                emitted = []
                break
            if isinstance(result, list):
                emitted = result
                break
            if result.type != event.type:
                raise TypeError(
                    f"PostHook '{hook.name()}' returned event type '{result.type}' for a '{event.type}'. Return a list to emit a different type"
                )
            event = result
        else:
            emitted = [event]
        return emitted, event, hook

    async def run_stream_event_hooks(self, agent: Agent, session: Session, requests: list[AgentRequest], event: StreamEvent) -> list[StreamEvent]:
        """
        Runs one streamed event through the post-hooks' `on_stream_event`, system hooks first then agent hooks,
        with the rules `Runtime.stream()` applies. Takes no session lock and clears nothing.

        :param agent: The agent the stream belongs to.
        :param session: The stream's session.
        :param requests: The requests the agent was given, after pre-hooks.
        :param event: The event to process.
        :return: The events to emit in its place; empty when a hook dropped it.
        :raises TypeError: If a hook returns a single event of a different type.
        :raises StreamHalt: If a hook ends the run.
        """
        emitted, _, _ = await self._run_event_chain(self._get_system_post_hooks() + agent.post_hooks, session, requests, agent, event)
        return emitted

    @staticmethod
    def _extract_resume(requests: list[AgentRequest]) -> AgentResumeRequestAny | None:
        """
        Returns the resume request in a request list, or None when it carries no decisions.
        :param requests: The request list to inspect.
        :return: The first AgentResumeRequestAny in the list, or None.
        """
        return next((req for req in requests if isinstance(req, AgentResumeRequestAny)), None)

    def _validate_resume(self, agent: Agent, session: Session, resume: AgentResumeRequestAny) -> PausedRun:
        """
        Resolves and validates the paused run a resume request answers, before anything acts on it.

        Runs here rather than in the adapter because every adapter wraps its body in one `except
        Exception` that returns a text reply, so a failure raised inside would surface as a generic
        error instead of naming what went wrong. These checks also need no framework knowledge,
        so an adapter-side implementation would be written four times.

        :param agent: The agent this run will execute, checked against the record rather than
            replaced by it, so the agent Runtime activated stays the agent the runner receives.
        :param session: The session holding the paused-run records.
        :param resume: The decisions to validate.
        :return: The record the decisions answer.
        :raises ValueError: If no run matches, a decision names an unknown interruption, an approval
            interruption is answered without a status, the named agent disagrees with the record,
            the record's agent is no longer registered, or that agent now runs on a different
            framework than the one that paused it — a name survives a redeploy that rebinds it,
            and the adapter it reaches would answer from a fresh run rather than the stored state.
        :raises PermissionError: If the record was paused by another principal (same subject in
            another namespace included). An anonymous resume is not checked here: with an access
            gate the session's ownership refuses it first, and without one there is no owner.
        """
        decision_ids = [decision.id for decision in resume.decisions]
        record = PausedRunState.get(session, resume.run_id) if resume.run_id else PausedRunState.find_by_interruption(session, decision_ids)
        if record is None:
            held = len(PausedRunState.list(session))
            raise ValueError(
                f"No paused run in session '{session.id}' matches this resume "
                f"(run_id={resume.run_id!r}, decisions={decision_ids}); the session holds {held}. "
                f"A run_id that disagrees with its decisions, and decisions spanning two runs, fail the same way."
            )
        pending = {interruption.id: interruption.kind for interruption in record.interruptions}
        unknown = sorted(set(decision_ids) - set(pending))
        if unknown:
            raise ValueError(f"Resume for run '{record.id}' names unknown interruption(s): {unknown}. The run is waiting on: {sorted(pending)}")

        undecided = sorted(d.id for d in resume.decisions if d.status is None and pending[d.id] in ("tool_call", "confirmation"))
        if undecided:
            raise ValueError(
                f"Resume for run '{record.id}' gives no status for interruption(s) awaiting approval: {undecided}. "
                f"Answer each with 'approved', 'denied' or 'cancelled'; only an 'input_required' pause may omit it."
            )

        if agent.name != record.agent:
            raise ValueError(
                f"Resume targeted agent '{agent.name}' but paused run '{record.id}' belongs to '{record.agent}'. "
                f"A resume names the agent that paused, which the paused reply and the RunPaused event both carry; "
                f"a request that names none is served by the default agent and fails here."
            )

        if self.agents().get(record.agent) is None:
            raise ValueError(f"Paused run '{record.id}' belongs to agent '{record.agent}', which is no longer registered.")

        if record.runner is not None and record.runner != agent.runner.name:
            raise ValueError(
                f"Paused run '{record.id}' was created by runner '{record.runner}' but agent "
                f"'{agent.name}' now runs on '{agent.runner.name}'. Its state cannot be resumed here."
            )

        principal = session.get_principal()
        if record.subject is not None and principal is not None and not principal.is_anonymous:
            if (record.namespace, record.subject) != (principal.namespace, principal.subject):
                raise PermissionError(f"Paused run '{record.id}' belongs to another principal")

        if not agent.runner.supports_pause:
            raise ValueError(f"Runner '{agent.runner.name}' for agent '{agent.name}' does not support resuming a paused run.")
        return record

    @staticmethod
    def _acting(agent: Agent, principal: Principal | None) -> Principal:
        """
        Returns the principal a run acts as: the one the surface authenticated, or the anonymous principal,
        with the agent attached as its actor.

        :param agent: The agent about to run.
        :param principal: The principal the surface authenticated, or None for an anonymous run.
        :return: The run's principal.
        """
        descriptor = agent.descriptor
        actor = Principal(kind="agent", subject=descriptor.identity.subject or descriptor.id, provider=AGENT_PRINCIPAL_PROVIDER)
        return (principal or Principal.anonymous()).with_actor(actor)

    async def _admit(self, agent: Agent, session: Session, principal: Principal | None, request_id: str | None = None) -> Principal:
        """
        Decides whether the run may happen, then publishes its identity.

        Where every run passes, so a caller that reached the agent by any route is decided the same way.
        With an `authorization` block the access gate is asked, in this order and before anything is
        published or any pre-hook runs: the level the principal holds on the agent, whether the session is
        its to continue, and the tool filter of the run. Without the block nothing is asked and the run is
        published with no filter.

        :param agent: The agent about to run.
        :param session: The session the run uses.
        :param principal: The principal the surface authenticated, or None for an anonymous run.
        :param request_id: The run's correlation id, published beside the principal.
        :return: The published principal.
        :raises PermissionError: If the principal holds no level on an agent it may see, or the session belongs
            to another principal.
        :raises AgentNotFoundError: If the principal may not see the agent: the error of an agent that does not exist.
        """
        gate = self.access_gate()
        if gate is None:
            return self._publish(agent, session, principal, request_id=request_id)
        acting = self._acting(agent, principal)
        # Decided on the descriptor of the agent in hand, which need not be registered in the current runtime.
        descriptor = agent.descriptor
        level = await gate.authorize_agent_async(acting, descriptor.id, descriptor=descriptor)
        gate.authorize_session(acting, session)
        tool_filter = await gate.tool_filter_async(acting, agent, level=level)
        return self._publish(agent, session, principal, tool_filter, request_id)

    @staticmethod
    async def _release_credential(principal: Principal | None) -> None:
        """
        Deletes the inbound credential the run was started with, when it ends however it ends (#603, spec section 4).
        A connection's credential (a ``conn:`` reference) is the connection's to forget. Reaches the identity package
        only when there is a credential to release, and never raises.

        :param principal: The principal the surface authenticated.
        """
        if principal is None or not principal.credential_ref:
            return
        from ..identity.credential.manager import CredentialManager

        await asyncio.to_thread(CredentialManager.release_for, principal)

    def _publish(
        self, agent: Agent, session: Session, principal: Principal | None, tool_filter: ToolFilter | None = None, request_id: str | None = None
    ) -> Principal:
        """
        Resolves the run's principal, publishes it with the run's tool filter and records the session's owner.

        Runs before the pre-hooks so nothing acts on an unpublished identity. A run reaches it through
        `_admit`, which asks the access gate first; the realtime connection, which runs no `Runtime.run`,
        publishes the principal of each input here directly.

        :param agent: The agent about to run, attached to the principal as its actor.
        :param session: The session the run uses.
        :param principal: The principal the surface authenticated, or None for an anonymous run.
        :param tool_filter: The gate's tool decision for the run, or None when the run is not gated.
        :param request_id: The run's correlation id, published beside the principal; None mints one.
        :return: The published principal.
        """
        principal = self._acting(agent, principal)
        session._publish_run(principal, tool_filter, request_id or uuid4().hex)
        if not principal.is_anonymous:
            # A shared-channel principal is recorded too: its owner binds the session to the
            # platform scope (the gate admits any principal from the same provider and namespace),
            # so a caller who learned a Slack conversation's session id cannot continue it.
            session._record_owner(SessionOwner(subject=principal.subject, provider=principal.provider, namespace=principal.namespace))
        return principal

    def _warn_resume_dropped(self, agent: Agent, session: Session) -> None:
        """
        Warns that a pre-hook removed the decisions, so this run proceeds as an ordinary turn.
        :param agent: The agent the run was for.
        :param session: The session whose pause is still open.
        """
        self._log.warning(
            f"Session '{session.id}', agent '{agent.name}': a resume decision was dropped by the pre-hook chain; "
            f"this run is proceeding as a new turn and the pause is still open."
        )

    def _warn_pause_dropped(self, agent: Agent, session: Session, hook_name: str) -> None:
        """
        Warns that a post-hook filtered a pause out of a stream, so the client was never told.

        The hook wins, as it does for any other event: Agent Kernel does not decide which event
        types a hook may filter. The paused run itself is untouched, so the decision is still
        answerable — the caller simply does not know it is owed.

        :param agent: The agent the run was for.
        :param session: The session whose pause is still open.
        :param hook_name: The post-hook that dropped the event.
        """
        self._log.warning(
            f"Session '{session.id}', agent '{agent.name}': a pause was dropped by post-hook '{hook_name}', "
            f"so the client will not learn a decision is owed. The paused run itself is untouched."
        )

    def _warn_resume_halted(self, agent: Agent, session: Session) -> None:
        """
        Warns that a pre-hook ended a resume before the decision reached the runner.

        The only halt with a durable consequence: every other costs a turn and leaves nothing
        behind, whereas this leaves a record in the store while the client receives a reply that
        reads like completion.

        :param agent: The agent the run was for.
        :param session: The session whose pause is still open.
        """
        self._log.warning(
            f"Session '{session.id}', agent '{agent.name}': a pre-hook halted a resume, so the decision was accepted "
            f"but never delivered. The paused run is untouched and can be answered again."
        )

    async def run(
        self, agent: Agent, session: Session, requests: list[AgentRequest], principal: Principal | None = None, request_id: str | None = None
    ) -> AgentReply:
        """
        Runs the specified agent with the multi-modal requests.

        Note that the volatile cache is cleared after execution, including when the execution is halted by a hook.
        On successful completion, the session stored is updated.

        :param agent: The agent to run.
        :param session: The session to use for the agent.
        :param requests: The multi-modal inputs are provided to the agent.  It will be submitted to the agent as a single request
                        AgentRequestText objects will be concatenated into a single text prompt.
                        AgentRequestAny is handled only by pre-hooks, not by the agent itself
        :param principal: The principal the surface authenticated, or None for an anonymous run. Published through
                        Session.get_principal() for the duration of the run, with the agent as its actor, and recorded
                        as the session's owner the first time an authenticated principal runs here.
        :param request_id: The run's correlation id, published through Session.get_request_id() for the duration
                        of the run; None mints one.
        :return: The result of the agent's execution.
        :raises PermissionError: If, with an `authorization` block, the principal holds no level on the agent or the
                        session belongs to another principal; or if a resume answers a run paused by another principal.
        :raises AgentNotFoundError: If, with an `authorization` block, the principal may not see the agent.
        """
        request_id = request_id or uuid4().hex
        async with session:
            try:
                await self._admit(agent, session, principal, request_id)
                with agent._activate():
                    arrived_with_resume = self._extract_resume(requests) is not None
                    decision = await RunMeterFactory.get().check(session, agent)
                    if decision.kind == "deny":
                        if arrived_with_resume:
                            self._warn_resume_halted(agent, session)
                        return AgentReplyText(response=decision.message or "")
                    if decision.kind == "warn":
                        self._log.warning(f"Session '{session.id}', agent '{agent.name}': {decision.message}")
                    requests_or_reply = await self.run_pre_hooks(agent, session, requests)
                    if isinstance(requests_or_reply, (AgentReplyText, AgentReplyImage, AgentReplyAny)):
                        self._log.debug(f"PreHook halted execution for agent '{agent.name}' by hook chain with reply: {requests_or_reply}")
                        if arrived_with_resume:
                            self._warn_resume_halted(agent, session)
                        return requests_or_reply
                    requests = requests_or_reply

                    resume = self._extract_resume(requests)
                    if arrived_with_resume and resume is None:
                        self._warn_resume_dropped(agent, session)

                    self._log.debug(f"Running agent '{agent.name}' with requests: {requests}")

                    if resume is not None:
                        record = self._validate_resume(agent, session, resume)
                        reply = await agent.runner.resume(agent, session, requests, resume.decisions, record)
                    else:
                        reply = await agent.runner.run(agent, session, requests)

                    post_hooks = self._get_system_post_hooks() + agent.post_hooks  # system post-hooks are always executed first
                    for hook in post_hooks:
                        reply = await hook.on_run(session, requests, agent, reply)
                        if not isinstance(reply, (AgentReplyText, AgentReplyImage, AgentReplyAny)):
                            raise TypeError(f"PostHook '{hook.name()}' returned an invalid type. Expected AgentReply, got {type(reply)}")
                        self._log.debug(f"PostHook executed for agent '{agent.name}' by hook '{hook.name()}' reply: {reply}")

                    self.sessions().store(session)
                    return reply
            finally:
                session._unpublish_run()
                session.get_volatile_cache()._clear_all()
                await self._release_credential(principal)

    async def stream(
        self, agent: Agent, session: Session, requests: list[AgentRequest], principal: Principal | None = None, request_id: str | None = None
    ) -> AsyncGenerator[StreamChunk, None]:
        """
        Streams the specified agent response as StreamChunks carrying typed stream events.

        Pre-hooks run first; if halted, yields a StreamChunk with error and done=True.
        Every event the runner yields passes through the post-hook chain via on_stream_event(), which
        may pass it, rewrite it in place, drop it by returning None, or return a list to emit several
        events in its place; a returned list ends the chain for that event. Only TextDelta content is
        projected into `delta`, keeping reasoning out of consumers that concatenate it as the answer,
        and `delta` is taken from the event finally emitted so the two can never disagree. A hook
        raising StreamHalt ends the run: the closing event for any boundary the stream left open is
        emitted, then a single error chunk, and the session is not stored. Any other exception
        propagates unchanged. The volatile cache is cleared on exit.

        :param agent: The agent to run.
        :param session: The session to use for the agent.
        :param requests: The multi-modal inputs provided to the agent.
        :param principal: The principal the surface authenticated, or None for an anonymous run (see run()).
        :param request_id: The run's correlation id, or None to mint one (see run()).
        :return: An async generator of StreamChunk objects. A run the access gate refuses (no level on the
                        agent, an agent the principal may not see, a session that belongs to another principal) is
                        one chunk carrying the refusal with done=True; nothing runs and nothing is stored.
        :raises PermissionError: If a resume answers a run paused by another principal.
        """
        request_id = request_id or uuid4().hex
        async with session:
            try:
                try:
                    await self._admit(agent, session, principal, request_id)
                except (PermissionError, AgentNotFoundError) as refusal:
                    self._log.warning(f"Stream refused for agent '{agent.name}': {refusal}")
                    yield StreamChunk(error=str(refusal), done=True)
                    return
                with agent._activate():
                    arrived_with_resume = self._extract_resume(requests) is not None
                    decision = await RunMeterFactory.get().check(session, agent)
                    if decision.kind == "deny":
                        if arrived_with_resume:
                            self._warn_resume_halted(agent, session)
                        yield StreamChunk(error=decision.message or "", done=True)
                        return
                    if decision.kind == "warn":
                        self._log.warning(f"Session '{session.id}', agent '{agent.name}': {decision.message}")
                    requests_or_reply = await self.run_pre_hooks(agent, session, requests)
                    if isinstance(requests_or_reply, (AgentReplyText, AgentReplyImage, AgentReplyAny)):
                        self._log.debug(f"PreHook halted streaming for agent '{agent.name}' by hook chain with reply: {requests_or_reply}")
                        if arrived_with_resume:
                            self._warn_resume_halted(agent, session)
                        yield StreamChunk(error=str(requests_or_reply), done=True)
                        return
                    requests = requests_or_reply

                    resume = self._extract_resume(requests)
                    if arrived_with_resume and resume is None:
                        self._warn_resume_dropped(agent, session)

                    self._log.debug(f"Streaming agent '{agent.name}' with requests: {requests}")

                    if resume is not None:
                        record = self._validate_resume(agent, session, resume)
                        events = agent.runner.resume_stream(agent, session, requests, resume.decisions, record)
                    else:
                        events = agent.runner.stream(agent, session, requests)

                    post_hooks = self._get_system_post_hooks() + agent.post_hooks
                    boundaries = StreamBoundaryTracker()
                    paused = False

                    try:
                        async for ev in events:
                            emitted, ev, last_hook = await self._run_event_chain(post_hooks, session, requests, agent, ev)

                            if isinstance(ev, RunPaused) and not any(isinstance(e, RunPaused) for e in emitted) and last_hook is not None:
                                self._warn_pause_dropped(agent, session, last_hook.name())

                            for event in emitted:
                                if isinstance(event, RunPaused):
                                    paused = True
                                chunk = StreamChunk(delta=event.content if isinstance(event, TextDelta) else None, event=event)
                                boundaries.observe(event)
                                yield chunk

                            if paused:
                                # A pause is a valid outcome, not an invalidated partial, so the
                                # boundaries the stream left open are closed and the session is
                                # stored — unlike the StreamHalt path below.
                                for closing in boundaries.drain():
                                    yield StreamChunk(event=closing)
                                break

                        self.sessions().store(session)
                        yield StreamChunk(done=True)
                    except StreamHalt as halt:
                        self._log.warning(f"Stream halted for agent '{agent.name}': {halt.reason}")
                        for closing in boundaries.drain():
                            yield StreamChunk(event=closing)
                        yield StreamChunk(error=halt.reason, done=True)
                    finally:
                        # Both early exits above leave the runner's generator suspended, and an
                        # adapter holding a framework stream there would keep it open until GC —
                        # on a pause, that is for as long as the human takes. A no-op once the
                        # generator has run to completion.
                        await events.aclose()
            finally:
                session._unpublish_run()
                session.get_volatile_cache()._clear_all()
                await self._release_credential(principal)

    def sessions(self) -> SessionStore:
        """
        Retrieves the session storage.
        :return: The session storage.
        """
        return self._sessions


class GlobalRuntime(Runtime, metaclass=Singleton):
    """
    GlobalRuntime is a singleton instance of Runtime that can be accessed globally.

    This is the default runtime instance used by all operations unless otherwise specified.
    """

    def __init__(self):
        """
        Initialize the global singleton Runtime instance based on the configuration.
        """
        sessions = SessionStoreBuilder.build()
        super().__init__(sessions)

    @staticmethod
    def instance() -> Runtime:
        """
        Get the global singleton instance of the Runtime.
        :return: The global singleton runtime instance.
        """
        return GlobalRuntime()
