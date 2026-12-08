import asyncio
import contextlib
import contextvars
import copy
import inspect
import logging
import pickle
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Iterator, Mapping
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from pydantic import ValidationError

from .event import StreamEvent
from .hooks import PostHook, PreHook
from .model import AgentDescriptor, AgentReply, AgentRequest, AgentSkillDescriptor, Principal, ResumeDecision, SessionOwner, ToolFilter
from .util.key_value_cache import KeyValueCache
from .util.picklable import first_unpicklable_entry

if TYPE_CHECKING:
    from .paused_run import PausedRun

if TYPE_CHECKING:  # pragma: no cover: typing only; avoids a base <-> realtime import cycle
    from ..realtime.base import RealtimeRunner

_log = logging.getLogger("ak.core.runner")
_agent_log = logging.getLogger("ak.core.agent")

# Volatile-cache keys under which Runtime publishes the run's identity. Private to this module: the
# Session accessors below are the only spellings, and the ``ak.`` prefix makes the keys read-only
# for application code (see KeyValueCache).
PRINCIPAL_CACHE_KEY = "ak.principal"
TOOL_FILTER_CACHE_KEY = "ak.tool_filter"
REQUEST_ID_CACHE_KEY = "ak.request_id"


class Session:
    """
    Session is the base class for a tracking state across related interactions with agents.

    Agent Kernel provides an implementation of the Session class for each supported agent framework,
    allowing the runtime to track and share state across multiple related agent logic invocations.

    Sessions may be volatile (meaning that they are not persisted) or durable (meaning that they
    are persisted and are available across multiple instantiations of the runtime). This is governed
    by the runtime configuration.

    Session class stores framework-specific session data objects in a key-value store, allowing
    different agent frameworks to store and retrieve their own session data without interfering with
    each other.

    In addition, there are two pre-defined key-value caches for storing data that is either volatile
    (i.e., not persisted across runtime invocations) or non-volatile (i.e., persisted across runtime
    invocations). These caches can be used by application code to store data that is not part of the
    agent context but needs to be retained across multiple interactions within the same session.

    Identity is read through accessors, never through the caches' keys: ``get_principal()`` and
    ``get_tool_filter()`` return what the runtime published for the current run, and
    ``get_owner()`` the principal the session was first used by. The runtime writes them through
    the private ``_publish_run``, ``_unpublish_run`` and ``_record_owner``.
    """

    class Keys(Enum):
        """
        Pre-defined session data keys for caches.
        """

        VOLATILE_CACHE = "v_cache"
        NON_VOLATILE_CACHE = "nv_cache"
        FRAMEWORK_CONTEXT = "framework_context"
        # The durable owner record (a SessionOwner as plain data), persisted with the session by
        # every store and kept by clear(): it is identity, not conversation state. Reserved, like
        # the caches' `ak.` keys, so no key of the application's or a framework's can collide with it.
        OWNER = "ak.owner"

    RESERVED_PREFIX: ClassVar[str] = KeyValueCache.RESERVED_PREFIX
    """Keys starting with it are the runtime's: `set` and `delete` refuse them (the owner record is one)."""

    current_session: ClassVar[contextvars.ContextVar[Self | None]] = contextvars.ContextVar("current_session", default=None)

    @classmethod
    def current(cls) -> Self | None:
        """
        Returns the current session.
        :return: The current Session instance.
        """
        return cls.current_session.get()

    def __init__(self, id: str):
        """
        Initializes a Session instance.
        :param id: Unique identifier for the session.
        """
        self._id: str = id
        self._data: dict[str, Any] = {}
        self._lock: asyncio.Lock = asyncio.Lock()

        # Pre-initialize key-value caches to be used by application code
        # which will not be part of the agent context. Written directly: `set` refuses the cache keys.
        self._data[Session.Keys.VOLATILE_CACHE.value] = KeyValueCache()
        self._data[Session.Keys.NON_VOLATILE_CACHE.value] = KeyValueCache()

        self._token: Any = None

    def __repr__(self) -> str:
        """
        Returns a string representation of the Session instance.
        :return: String representation of the Session.
        """
        return f"Session({self._id})"

    async def __aenter__(self) -> Self:
        """
        Async context manager entry method that acquires a lock and sets the current session.
        This method is called when entering an async context manager (using 'async with').

        It acquires the internal lock to ensure that the session is used by only one coroutine
        at a time. It also sets the current session context variable.

        :return: The same instance (self) to be used within the async with block.
        :raises: Any exceptions that may occur during lock acquisition or session setting.
        """
        await self._lock.acquire()
        try:
            # Same receipt pattern as Agent._activate, but stored on self since set/reset happen in two separate method calls, not one function.
            self._token = Session.current_session.set(self)
            return self
        except Exception:
            self._lock.release()
            raise

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """
        Async context manager exit method that releases the lock and resets the current session.
        This method is called when exiting an async context manager (using 'async with').
        It releases the internal lock to allow other coroutines to use the session.
        It also resets the current session context variable to its previous value.

        :param exc_type: The type of exception raised (if any).
        :param exc_val: The value of the exception raised (if any).
        :param exc_tb: The traceback of the exception raised (if any).
        :return: None
        :raises: Any exceptions that may occur during lock release or session resetting.
        """
        try:
            if self._token:  # Use the stored receipt to undo exactly this session's set() call.
                Session.current_session.reset(self._token)
        finally:
            self._token = None
            self._lock.release()

    @property
    def id(self) -> str:
        """
        Returns the unique identifier for the session.
        :return: Unique identifier for the session.
        """
        return self._id

    def get(self, key: str) -> Any:
        """
        Retrieves the specified session data object.
        :param key: The key of the session data object.
        :return: The matching session object associated with the key, or None
        if there is no data object with the specified key. The owner record is returned as a copy:
        the setters refuse its key, and a read must not be a way around them.
        """
        return self._handed_out(key, self._data.get(key))

    def get_all(self, durable: bool = True, volatile: bool = True) -> Iterator[tuple[str, Any]]:
        """
        Returns all session data objects.
        :param durable: Whether to include non-volatile (durable) data objects.
        :param volatile: Whether to include volatile data objects.
        :return: Iterator over matching session object key value pairs. The owner record is a copy, as in ``get``.
        """
        for key, value in self._data.items():
            if (durable and key != Session.Keys.VOLATILE_CACHE.value) or (volatile and key == Session.Keys.VOLATILE_CACHE.value):
                yield key, self._handed_out(key, value)

    @staticmethod
    def _handed_out(key: str, value: Any) -> Any:
        """
        What a read returns for a stored entry: the entry itself, except the owner record, which is copied.
        The record is plain data (a dict), so handing out the stored one would let a caller change who
        owns the session by changing what it read. The caches stay live: they are written through.
        """
        if key == Session.Keys.OWNER.value and isinstance(value, dict):
            return dict(value)
        return value

    def get_volatile_cache(self) -> KeyValueCache:
        """
        Returns the volatile key-value cache associated with this session.
        :return: The volatile KeyValueCache instance.
        """
        return cast(KeyValueCache, self.get(Session.Keys.VOLATILE_CACHE.value))

    def get_non_volatile_cache(self) -> KeyValueCache:
        """
        Returns the non-volatile key-value cache associated with this session.
        :return: The non-volatile KeyValueCache instance.
        """
        return cast(KeyValueCache, self.get(Session.Keys.NON_VOLATILE_CACHE.value))

    def get_framework_session(self) -> Any:
        """
        Returns this session's framework-native session data for the currently running agent,
        keyed by that agent's runner name (e.g. "openai", "langgraph") — the same key each
        framework adapter uses to store its own session data via set()/get().
        :return: The stored framework session object, or None if nothing has been stored yet.
        :raises RuntimeError: If called with no agent currently running (Agent.current() is
        None) — this can only be resolved from within a running agent's execution (e.g. a
        hook or tool), since the framework key comes from the current agent's runner.
        """
        agent = Agent.current()
        if agent is None:
            raise RuntimeError(
                "Session.get_framework_session() requires a currently running agent "
                "(Agent.current() is None); call it only from within an agent's execution, "
                "e.g. a hook or tool."
            )
        return self.get(agent.runner.name)

    def get_framework_context(self) -> dict | None:
        """
        Returns the live per-run framework context dict, so hooks can edit it in place.
        Never auto-creates the key: absent means "nothing injected", {} means "injected but empty".
        :return: The stored framework context dict, or None when the key is absent.
        """
        return self.get(Session.Keys.FRAMEWORK_CONTEXT.value)

    def set_framework_context(self, context: dict) -> dict:
        """
        Seeds or replaces the per-run framework context carried across turns.
        :param context: The context dict to store. Must be picklable, since sessions are persisted with pickle.
        :return: The stored context dict.
        :raises TypeError: If context is not a dict.
        """
        if not isinstance(context, dict):
            raise TypeError(
                f"Session '{self._id}' framework_context must be a dict, got "
                f"{type(context).__name__}. The reserved framework_context key carries a "
                f"per-run context/state dict; wrap the value in a dict before setting it."
            )
        return self.set(Session.Keys.FRAMEWORK_CONTEXT.value, context)

    def clear_framework_context(self) -> None:
        """
        Deletes the per-run framework context, so nothing is injected on the next turn.
        """
        self.delete(Session.Keys.FRAMEWORK_CONTEXT.value)

    def get_principal(self) -> Principal | None:
        """
        Returns the principal the current run acts as, published by Runtime for the run's duration:
        the authenticated user with the agent as its actor, or the anonymous principal when the
        surface authenticated nobody.
        :return: The run's Principal, or None outside a run.
        """
        return cast(Principal | None, self.get_volatile_cache().get(PRINCIPAL_CACHE_KEY))

    def get_tool_filter(self) -> ToolFilter | None:
        """
        Returns the tool decision the access gate published for the current run.
        :return: The run's ToolFilter, or None when no authorization block gates the run or outside a run.
        """
        return cast(ToolFilter | None, self.get_volatile_cache().get(TOOL_FILTER_CACHE_KEY))

    def get_request_id(self) -> str | None:
        """
        Returns the id of the request the current run serves, published by Runtime for the run's duration:
        the one the request carried, or one Runtime minted for it.
        :return: The run's request id, or None outside a run and during a realtime call.
        """
        return cast(str | None, self.get_volatile_cache().get(REQUEST_ID_CACHE_KEY))

    def get_owner(self) -> SessionOwner | None:
        """
        Returns the principal this session was first used by, recorded for ownership checks.
        :return: The SessionOwner, or None when no authenticated principal has run here yet.
        """
        stored = self.get(Session.Keys.OWNER.value)
        if stored is None:
            return None
        if isinstance(stored, SessionOwner):
            return stored
        try:
            return SessionOwner.model_validate(stored)
        except ValidationError as exc:
            _log.warning(f"Session '{self._id}': the stored owner is unreadable and is ignored. Error: {exc}")
            return None

    def _publish_run(self, principal: Principal, tool_filter: ToolFilter | None, request_id: str | None = None) -> None:
        """
        Publishes the identity of the run that is starting. Called by Runtime, and by the realtime
        connection pool for the tool calls it owns; nothing else writes these keys.
        :param principal: The principal the run acts as.
        :param tool_filter: The gate's tool decision, or None when the run is not gated.
        :param request_id: The id of the request the run serves, or None when it has none (a realtime call).
        """
        cache = self.get_volatile_cache()
        cache._set_reserved(PRINCIPAL_CACHE_KEY, principal)
        for key, value in ((TOOL_FILTER_CACHE_KEY, tool_filter), (REQUEST_ID_CACHE_KEY, request_id)):
            if value is None:
                cache._delete_reserved(key)
            else:
                cache._set_reserved(key, value)

    def _unpublish_run(self) -> None:
        """
        Removes the published identity when the run ends, so nothing is attributed to a later run.
        """
        cache = self.get_volatile_cache()
        cache._delete_reserved(PRINCIPAL_CACHE_KEY)
        cache._delete_reserved(TOOL_FILTER_CACHE_KEY)
        cache._delete_reserved(REQUEST_ID_CACHE_KEY)

    def _record_owner(self, owner: SessionOwner) -> None:
        """
        Records the session's owner the first time; a later call is a no-op. Stored as plain data
        rather than a model instance for the reason PausedRunState gives: a pickled model would
        carry its class path into every persisted session.
        :param owner: The principal to record.
        """
        # By the key, not its value: a stored record that cannot be read (null included) is not replaced.
        if not self.has_owner_record():
            self._data[Session.Keys.OWNER.value] = owner.model_dump()

    def has_owner_record(self) -> bool:
        """
        Says whether the session holds an owner record at all, readable or not. ``get_owner()`` returns None
        both for a session nobody owns and for one whose record cannot be read (a stored null included); the
        access gate tells them apart with this, and refuses the second.
        :return: True when the record's key is present.
        """
        return Session.Keys.OWNER.value in self._data

    def set(self, key: str, value: Any) -> Any:
        """
        Sets a session data object for the specified key.
        :param key: The key of the session data object.
        :param value: The session data object.
        :raises ValueError: If the key is the runtime's: one starting with ``ak.`` (the owner record), or
            one of the two caches, whose replacement would drop the runtime's keys inside them.
        """
        self._refuse_reserved(key)
        self._data[key] = value
        return value

    def delete(self, key: str) -> None:
        """
        Deletes the session data object for the specified key.
        :param key: The key of the session data object to be deleted.
        :raises ValueError: If the key is the runtime's, as for ``set``.
        """
        self._refuse_reserved(key)
        if key in self._data:
            del self._data[key]

    @classmethod
    def from_stored(cls, session_id: str, entries: Mapping[str, Any]) -> Self:
        """
        Builds a session from the entries a session store persisted, reserved or not. This is how a
        ``SessionStore.load`` rebuilds a session: what it stored (``get_all(volatile=False)``) holds the owner
        record and the non-volatile cache, which ``set`` refuses. A constructor, not a method of a session, so
        nothing public writes the owner record into a session already in use. It is for session stores;
        application code keeps to ``set``.

        :param session_id: The session's id.
        :param entries: The stored entries, by the key each was stored under. Not changed.
        :return: The session.
        """
        session = cls(session_id)
        # The owner record is copied in, as a read copies it out (the caches stay live): it is plain data, and the
        # store's own dict kept here would let a change to it, or to another session built from the same
        # entries, change who owns this one.
        session._data.update({key: cls._handed_out(key, value) for key, value in entries.items()})
        return session

    @classmethod
    def _refuse_reserved(cls, key: str) -> None:
        """
        Refuse a key the runtime owns, before application code writes or deletes it.
        :param key: The key asked for.
        :raises ValueError: If it starts with ``ak.`` or names one of the two caches.
        """
        if key.startswith(cls.RESERVED_PREFIX) or key in (Session.Keys.VOLATILE_CACHE.value, Session.Keys.NON_VOLATILE_CACHE.value):
            raise ValueError(f"'{key}' is reserved: the runtime owns it; read it through the session's accessors")

    def clear(self) -> None:
        """
        Clears all session data objects. Two things are kept because they are identity, not
        conversation state: the owner record, and the run publication in the volatile cache (the
        principal and tool filter a tool calling this mid-run still acts under; Runtime's finally
        removes them when the run ends).
        """
        owner = self.get(Session.Keys.OWNER.value)
        self._data = {
            Session.Keys.VOLATILE_CACHE.value: self.get_volatile_cache(),
            Session.Keys.NON_VOLATILE_CACHE.value: self.get_non_volatile_cache(),
        }
        if owner is not None:
            self._data[Session.Keys.OWNER.value] = owner
        self.get_volatile_cache().clear()
        self.get_non_volatile_cache()._clear_all()


class Runner(ABC):
    """
    Runner is the base class for all agent runners.

    Agent Kernel provides an implementation of the Runner class for each supported agent framework,
    allowing the runtime to execute agent logic in a framework-agnostic manner. These
    implementations inherit from the Runner class and encapsulate the agent runner provided by that
    framework.
    """

    CANCELLED_DECISION_MESSAGE: str = (
        "A human reviewer closed this request without deciding on it, so it was not carried out. "
        "This is not a refusal — report it as undecided rather than declined."
    )
    """What the model is told when a human cancels a paused run rather than denying it. Only
    LangGraph carries a three-valued decision natively, so on the others this wording is what keeps
    "nobody decided" apart from "refused". Override per runner if a framework needs different
    phrasing."""

    DENIED_DECISION_MESSAGE: str = (
        "A human reviewer refused this call, so it was not carried out. Do not run it again "
        "unchanged and do not report it as done. If the reviewer gave a reason, you may propose a "
        "different call that answers it."
    )
    """What the model is told when a human denies a paused run. The frameworks' own defaults do not
    serve: the OpenAI SDK says only "not approved", which a model reads as approval still pending."""

    DENIED_DECISION_REASON: str = "{refusal} The reviewer's reason: {reason}"
    """How a human's own words are framed. They are quoted inside the refusal rather than standing
    in for it, because a framework substitutes this text for the tool call's output: on their own
    they read as what the tool returned, and the model reports the action as carried out."""

    def _rejection_text(self, decision: ResumeDecision) -> str:
        """What a refused tool call reports back to the model.

        :param decision: The human's decision, denied or cancelled.
        :return: The text to hand the framework in place of the call's output.
        """
        if decision.status == "cancelled":
            return self.CANCELLED_DECISION_MESSAGE
        if decision.message:
            return self.DENIED_DECISION_REASON.format(refusal=self.DENIED_DECISION_MESSAGE, reason=decision.message)
        return self.DENIED_DECISION_MESSAGE

    def __init__(self, name: str):
        """
        Initializes a Runner instance.
        :param name: Name of the runner.
        """
        self._name = name

    def __repr__(self) -> str:
        """
        Returns a string representation of the Runner instance.
        :return: String representation of the Runner.
        """
        return f"Runner({self._name})"

    @property
    def name(self) -> str:
        """
        Returns the name of the runner.
        """
        return self._name

    def _load_framework_context(self, session: Session | None) -> dict | None:
        """
        Loads the per-run framework context to inject into this run.
        Returns a deep copy, so a failed run leaves the stored context intact.
        :param session: The session to read the framework context from, or None.
        :return: A deep copy of the stored dict, or None when nothing is stored.
        :raises TypeError: If the stored value is not a dict.
        """
        if session is None:
            return None
        stored = session.get_framework_context()
        if stored is None:
            return None
        if not isinstance(stored, dict):
            raise TypeError(
                f"Session '{session.id}' framework_context must be a dict, got "
                f"{type(stored).__name__}. The reserved framework_context key carries a "
                f"per-run context/state dict; wrap the value in a dict before setting it."
            )
        _log.debug(f"Adding framework context to runner '{self._name}' for session '{session.id}': keys={list(stored)}")
        return copy.deepcopy(stored)

    def _store_framework_context(self, session: Session | None, incoming: dict | None, produced: Mapping[str, Any] | None) -> None:
        """
        Merges the framework's post-run state over the context loaded this turn and stores the result.
        Keys the framework touched win; untouched caller keys are preserved. No-op when nothing was loaded.
        :param session: The session to write the merged context back to, or None.
        :param incoming: The context loaded this turn, or None when nothing was stored.
        :param produced: The framework's post-run state, or None.
        """
        if session is None or incoming is None:
            return
        merged = dict(incoming)
        if produced:
            merged.update(produced)
        self._ensure_framework_context_picklable(session, merged)
        session.set_framework_context(merged)
        _log.debug(f"Stored framework context from runner '{self._name}' for session '{session.id}': keys={list(merged)}")

    @classmethod
    def _ensure_framework_context_picklable(cls, session: Session, ctx: Mapping[str, Any]) -> None:
        """
        Fails fast if the context cannot be pickled, before it can break the session store.
        :param session: The session whose id is named in the error.
        :param ctx: The framework context to validate.
        :raises TypeError: If any value in ctx is not pickle-serializable.
        """
        try:
            pickle.dumps(ctx)
        except Exception as exc:
            offender = first_unpicklable_entry(ctx)
            raise TypeError(
                f"Session '{session.id}' framework_context is not picklable; "
                f"offending entry: {offender}. framework_context values must be "
                f"pickle-serializable so the session can be persisted."
            ) from exc

    @staticmethod
    def _log_framework_context_stream_failure(session: Session | None, error: Exception) -> None:
        """
        Logs a framework context write-back failure at the end of a streamed run instead of raising it.
        Raising here would surface as a transport error and skip the turn's session store.
        :param session: The session whose write-back failed.
        :param error: The exception raised while producing or storing the context.
        """
        session_id = session.id if session is not None else "<none>"
        _log.error(
            f"Session '{session_id}': framework_context write-back was skipped at the end of a "
            f"streamed run; the previously stored context is left intact. Error: {error}",
            exc_info=error,
        )

    @staticmethod
    def _native_kwargs(options: Mapping[str, Any], **ak_owned: Any) -> dict[str, Any]:
        """
        Builds the keyword arguments for a native framework run call from the run options resolved for one run.
        The options are copied first and the keys Agent Kernel owns are written last, so a declared or computed
        option can never displace a value the adapter populates itself (the same rule as `ak_tool_context` in
        ADK and `messages` in LangGraph). The copy is shallow and per call, so the helper is safe for any caller
        passing a live mapping: adjusting a value for one run never touches the input.
        :param options: The run options resolved for this run (`Agent.resolve_run_options`, or an adapter's filtered view of it).
        :param ak_owned: The keyword arguments the adapter populates itself; these win over `options`.
        :return: A new dict holding the merged keyword arguments.
        """
        kwargs = dict(options)
        kwargs.update(ak_owned)
        return kwargs

    @abstractmethod
    async def run(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AgentReply:
        """
        Runs the agent with the provided multi-modal inputs.
        :param agent: The agent to run.
        :param session: The session to use for the agent.
        :param requests: The list of requests to provide to the agent.
        :return: The result of the agent's execution.
        """
        raise NotImplementedError()

    @property
    def supports_streaming(self) -> bool:
        """
        Whether this runner streams. Runners whose adapter does not implement streaming declare False
        and leave stream() raising, so a caller can reject the request instead of provoking the raise.
        :return: True unless the subclass overrides it.
        """
        return True

    @property
    def supports_pause(self) -> bool:
        """
        Whether this runner can hand a framework pause back to the caller and resume it later.

        Defaults to False, unlike supports_streaming: stream() is abstract, so every runner
        implements it and True is honest by default, whereas resume() is a non-abstract raising
        default. A True default would have a bring-your-own runner advertise a capability it does
        not have and then raise inside its own except, surfacing as a generic error.
        :return: False unless the subclass overrides it.
        """
        return False

    async def resume(
        self,
        agent: Any,
        session: Session,
        requests: list[AgentRequest],
        decisions: list[ResumeDecision],
        record: "PausedRun",
    ) -> AgentReply:
        """
        Continues a paused run from the human's decisions.

        The implementation clears the record with `PausedRunState.clear` once the framework has
        accepted the decisions, and only then. Runtime deliberately does not clean up afterwards:
        it cannot tell a failure from an ordinary reply, since this method reports framework
        failures as text, so a fallback there would delete the record on a transient error and
        leave the human with a decision that can no longer be applied. The record surviving is what
        makes a retry possible.

        :param agent: The agent that paused.
        :param session: The session holding the record.
        :param requests: The hook-processed request list, carrying the resume request. Adapters put
            it in the ToolContext, so a tool running during a resumed turn sees what was asked.
        :param decisions: One per interruption being answered.
        :param record: The record Runtime validated, passed in so the adapter cannot resume a
            different one.
        :return: The result of continuing the run, which may itself be paused again.
        """
        raise NotImplementedError(f"Runner '{self.name}' does not support resuming a paused run")

    async def resume_stream(
        self,
        agent: Any,
        session: Session,
        requests: list[AgentRequest],
        decisions: list[ResumeDecision],
        record: "PausedRun",
    ) -> AsyncGenerator[StreamEvent, None]:
        """
        Streaming counterpart of resume(), including its rule on clearing the record.

        :param agent: The agent that paused.
        :param session: The session holding the record.
        :param requests: The hook-processed request list, carrying the resume request.
        :param decisions: One per interruption being answered.
        :param record: The record Runtime validated.
        :return: The events the continued run produces.
        """
        raise NotImplementedError(f"Runner '{self.name}' does not support resuming a paused run")
        yield  # pragma: no cover - unreachable; makes this an async generator

    @abstractmethod
    async def stream(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
        """
        Streams the agent response as a sequence of stream events.

        Every adapter emits events; a runner that yields a bare `str` is rejected by
        `StreamChunk.event` with a `ValidationError` rather than being normalised (§4 rule 6).

        **`RunPaused` is the last thing a paused run yields.** `Runtime` breaks out of the loop on it
        and closes this generator, so anything after that yield — writing the record, storing context
        — never runs. Do that work first and yield `RunPaused` last.

        :param agent: The agent to run.
        :param session: The session to use for the agent.
        :param requests: The list of requests to provide to the agent.
        :return: An async generator yielding StreamEvent objects.
        """
        raise NotImplementedError()
        yield  # makes this an async generator, so overrides match the shape rather than a coroutine


RunOptionsFactory = Callable[["Agent", Session, list[AgentRequest]], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]
"""
A per-run options factory declared through `Module.run_options`: called as `factory(agent, session, requests)` on
every run of the agent, before the adapter builds its native call, and returning the framework-native keyword
arguments for that run (sync, or async when the factory is a coroutine function). The result is validated against
the adapter's reserved keys and merged over the agent's static `run_options`, factory keys winning per top-level key.
"""


class Agent(ABC):
    """
    Agent is the base class for all agents.

    Agent Kernel provides an implementation of the Agent class for each supported agent framework,
    allowing the runtime to manage agents in a framework-agnostic manner. These implementations
    inherit from the Agent class and encapsulate the agent implementation provided by that
    framework.
    """

    current_agent: ClassVar[contextvars.ContextVar["Agent | None"]] = contextvars.ContextVar("current_agent", default=None)

    RESERVED_RUN_OPTIONS: ClassVar[Mapping[str, str]] = {}
    """
    Native run-call keyword arguments this adapter populates itself or depends on for reply mapping, mapped to
    the one-line reason a caller sees when declaring one through `Module.run_options`. Empty on the base class,
    so a bring-your-own Agent reserves nothing.
    """

    _warned_card_builders: ClassVar[set[type]] = set()
    """The adapter classes already told that their `get_a2a_card` is no longer called, so each is told once."""

    @classmethod
    def current(cls) -> "Agent | None":
        """
        Returns the agent currently executing in this context (set for the duration of a
        Runtime.run()/Runtime.stream() call), or None if no agent is currently running.
        :return: The current Agent instance, or None.
        """
        return cls.current_agent.get()

    def __init__(self, name: str, runner: Runner, realtime_runner_cls: "type[RealtimeRunner] | None" = None):
        """
        Initializes an Agent instance.
        :param name: Name of the agent.
        :param runner: Runner associated with the agent.
        :param realtime_runner_cls: Optional realtime runner class for ``execution.mode: realtime`` (a framework runner, or its traced subclass).
        """
        self._name: str = name
        self._runner: Runner = runner
        self._realtime_runner_cls: "type[RealtimeRunner] | None" = realtime_runner_cls
        self._pre_hooks: list[PreHook] = []
        self._post_hooks: list[PostHook] = []
        self._run_options: dict[str, Any] = {}
        self._run_options_factory: RunOptionsFactory | None = None
        # Built on first read, not here: an adapter assigns its native agent and attaches the
        # system tools after this constructor returns, and the descriptor lists the agent's tools.
        self._descriptor: AgentDescriptor | None = None

    def __repr__(self) -> str:
        """
        Returns a string representation of the Agent instance.
        :return: String representation of the Agent.
        """
        return f"Agent({self._name})"

    @property
    def name(self) -> str:
        """
        Returns the name of the agent.
        """
        return self._name

    @property
    def runner(self) -> Runner:
        """
        Returns the runner associated with the agent.
        """
        return self._runner

    @property
    def realtime_runner_cls(self) -> "type[RealtimeRunner] | None":
        """
        Returns the realtime runner class associated with the agent, if any.
        """
        return self._realtime_runner_cls

    @property
    def pre_hooks(self) -> list[PreHook]:
        """
        Returns the list of pre-execution hooks registered for the agent.
        """
        return self._pre_hooks

    @property
    def post_hooks(self) -> list[PostHook]:
        """
        Returns the list of post-execution hooks registered for the agent.
        """
        return self._post_hooks

    @property
    def run_options(self) -> dict[str, Any]:
        """
        Returns the framework-native keyword arguments merged into every native run call for this agent.
        A live, mutable dict (the same contract as `pre_hooks`), declared through `Module.run_options` and never
        persisted. Mutating it directly skips the reservation check entirely: a reserved key the runner writes itself
        is overwritten, but one the adapter passes positionally raises the SDK's duplicate-argument error, and one
        reserved only because it breaks the reply mapping is forwarded as given.
        """
        return self._run_options

    @property
    def run_options_factory(self) -> RunOptionsFactory | None:
        """
        Returns the per-run options factory declared for this agent through `Module.run_options`, or None when the
        agent resolves to its static `run_options` alone. Settable, with the same contract as mutating `run_options`
        directly: assigning here skips the callable check `Module.run_options` performs at declaration.
        """
        return self._run_options_factory

    @run_options_factory.setter
    def run_options_factory(self, factory: RunOptionsFactory | None) -> None:
        self._run_options_factory = factory

    @property
    def descriptor(self) -> AgentDescriptor:
        """
        Returns the agent's descriptor: its catalog entry, which the registry stores and the surfaces read.
        Built once, on first read, from what the adapter knows of the native agent; `Module.describe` then
        declares what only the application knows (tags, visibility, and the catalog text where the native
        agent carries none or a better one is wanted). Read-only: a descriptor changes through
        `Module.describe`, which also updates the registry.
        """
        if self._descriptor is None:
            self._descriptor = self._build_descriptor()
        return self._descriptor

    def _set_descriptor(self, descriptor: AgentDescriptor) -> None:
        """
        Replaces the agent's descriptor. The caller registers the agent again so the registry holds the same one.
        :param descriptor: The descriptor to carry from now on.
        """
        self._descriptor = descriptor

    def _build_descriptor(self) -> AgentDescriptor:
        """
        Builds the descriptor from what the agent itself knows: its name as id and name, the description its
        framework keeps for it apart from its instructions (`_native_description`), the tools it reports
        (each once), one skill per tool carrying the tool's description, and its runner's name and streaming
        support. `get_description()` is never the source: for most frameworks it is the agent's instructions.
        :return: The agent's own descriptor, before `Module.describe` is applied.
        """
        self._warn_if_it_builds_its_own_card()
        tools = list(dict.fromkeys(self.get_tool_names()))
        descriptions = self._tool_descriptions()
        native_description = self._native_description()
        return AgentDescriptor(
            id=self.name,
            name=self.name,
            # Only text: a native agent that is a test double answers any attribute with an object of its own.
            description=native_description.strip() if isinstance(native_description, str) else "",
            tools=tools,
            skills=[AgentSkillDescriptor(id=tool, name=tool, description=descriptions.get(tool) or "") for tool in tools],
            runner=self.runner.name,
            supports_streaming=self.runner.supports_streaming,
        )

    def _warn_if_it_builds_its_own_card(self) -> None:
        """
        Warns, once per class, about an adapter that still defines the removed `get_a2a_card`.

        The method was the adapter contract's way to publish an A2A card. Cards are built from the descriptor
        now, so an adapter written against the old contract still loads while its hand-built card is silently
        replaced by one built from whatever its descriptor carries.
        """
        adapter = type(self)
        if adapter in Agent._warned_card_builders or not callable(getattr(adapter, "get_a2a_card", None)):
            return
        Agent._warned_card_builders.add(adapter)
        _agent_log.warning(
            f"{adapter.__name__}.get_a2a_card is no longer called: an agent's A2A card is built from its descriptor. "
            "Report the agent's tools through get_tool_names() and _tool_descriptions(), declare its catalog text with "
            "Module.describe or registry.agents.<id>, and remove the method."
        )

    def get_tool_names(self) -> list[str]:
        """
        Returns the names of the tools declared on the native agent, as an authorization policy names them.

        Declared, not discovered: an adapter reads the tools its native agent object holds when the agent is
        loaded, under the names the application declared them by, and performs no I/O to find more. A prefix or
        rename the application puts on a toolset is part of that name; a prefix the adapter itself adds to serve
        a tool is not (the Claude adapter serves `lookup` as `mcp__ak__lookup` and reports `lookup`, mapping
        between the two where it gates the call). What only exists at
        run time is therefore not reported: the tools of a remote MCP server or of a toolset resolved per run,
        the tools of an agent this one hands off to, and tools nested in a sub-workflow or sub-graph the
        adapter does not walk. Each adapter's own docstring names what it leaves out.

        The base implementation reports none; each framework adapter reports its native agent's tools.
        :return: The tool names.
        """
        return []

    def _native_description(self) -> str:
        """
        Returns the description the native framework keeps for the agent, where it defines one that is separate
        from the agent's instructions: text written to tell other agents and people what the agent does.

        It seeds the descriptor's `description`, which the catalog, an A2A card and an MCP tool publish, so it
        is the default until `Module.describe` or `registry.agents.<id>.description` declares another (an empty
        one withholds it). An adapter returns such a field as it is and never falls back to the instructions,
        the system prompt, a goal or a backstory: those are not written for publication. The base
        implementation reports none, which is right for a framework that has no such field.
        :return: The native description, or an empty string.
        """
        return ""

    def _tool_descriptions(self) -> dict[str, str]:
        """
        Returns the native description of each tool the agent reports, by tool name; a tool with none is left out
        or given an empty one. The descriptor's skills take their descriptions from here. The base implementation
        reports none; each framework adapter implements it beside `get_tool_names`, from the same native tools.
        :return: The tool descriptions by tool name.
        """
        return {}

    def ungated_tool_names(self) -> list[str]:
        """
        Returns the names of the tools the agent can call that Agent Kernel cannot gate at call time.
        The base implementation reports none.
        :return: The ungated tool names.
        """
        return []

    def provider_tool_names(self) -> list[str]:
        """
        Returns the tools the agent can call that its model provider or its framework runs itself, where no tool
        gate reaches: a hosted tool (OpenAI's web search), a model's built-in tool (ADK's `google_search`), the
        built-in tools of a coding agent (Claude Code's). Unlike `ungated_tool_names`, no deployment can rebind
        these, so with an `authorization` block they are reported and the agent still loads (design Q12).
        The base implementation reports none.
        :return: The names, or a phrase naming a set the framework does not enumerate.
        """
        return []

    async def resolve_run_options(self, session: Session, requests: list[AgentRequest]) -> dict[str, Any]:
        """
        Returns the run options for one run: a copy of the static `run_options` with the factory's result, when a
        factory is declared, validated and merged over it (factory keys win per top-level key). The factory is called
        exactly once, with this agent, the session and the request list the runner received; a coroutine result is
        awaited. The static dict is never mutated, so the caller may adjust the returned dict's top-level keys freely;
        nested values (a LangGraph `config` dict, a hooks object) are shared with the declaration.
        :param session: The session the run belongs to.
        :param requests: The requests the runner received for this run.
        :return: A new dict holding the options for this run.
        :raises TypeError: If the factory returns something other than a mapping.
        :raises ValueError: If the factory's result names a key this adapter reserves.
        """
        options = dict(self._run_options)
        factory = self._run_options_factory
        if factory is None:
            return options
        produced = factory(self, session, requests)
        if inspect.isawaitable(produced):
            produced = await produced
        if not isinstance(produced, Mapping):
            raise TypeError(f"Run options factory for agent '{self.name}' returned {type(produced).__name__}, expected a mapping")
        self.validate_run_options(produced)
        options.update(produced)
        return options

    def validate_run_options(self, options: Mapping[str, Any]) -> None:
        """
        Rejects run options that name a key this adapter reserves.
        :param options: The run options about to be declared for this agent.
        :raises ValueError: Naming the adapter, the agent, and every reserved key present with its reason.
        """
        reserved = sorted(set(options) & set(self.RESERVED_RUN_OPTIONS))
        if reserved:
            details = "; ".join(f"'{key}': {self.RESERVED_RUN_OPTIONS[key]}" for key in reserved)
            raise ValueError(f"Run option(s) reserved by the '{self.runner.name}' adapter for agent '{self.name}': {details}")

    @contextlib.contextmanager
    def _activate(self) -> Iterator[Self]:
        """
        Sets this agent as the current agent (Agent.current()) for the duration of the context.
        Token-based set/reset, so nested activations within the same context (e.g. a future
        agent-as-tool/handoff calling back into Runtime.run()/stream() for another agent) restore
        the previous value on exit rather than clobbering it.
        """
        # behaviour of below is same as Session __aenter__ __aexit__ code behaviour
        # token is a receipt for this exact set() call, used below to undo precisely this change (not just "set back to old value").
        token = Agent.current_agent.set(self)
        try:
            yield self  # From this point until reset below, Agent.current() returns self (the instace that called this _activate function) anywhere in this call chain (any file/module).
        finally:
            # Restore the previous agent, even on error, so nested activations don't clobber it.
            Agent.current_agent.reset(token)

    def get_description(self) -> str:
        """
        Returns the native agent's own description or instructions.

        Agent Kernel does not read it: what a surface publishes about an agent is its descriptor's description
        (`_native_description`, then `Module.describe`, then `registry.agents.<id>.description`), never this,
        which for most frameworks is, or falls back to, the system prompt. Every built-in adapter implements it
        for the applications that call it; a new adapter may leave the default.
        :return: The description, empty unless the adapter provides one.
        """
        return ""

    @abstractmethod
    def override_system_prompt(self, prompt: str) -> None:
        """
        Appends additional instructions to the agent's system prompt.

        Called by ``_setup_system_prompt()`` at init time to inject system-level
        tool instructions (e.g., multimodal attachment analysis guidance).

        :param prompt: The instruction text to append.
        """
        raise NotImplementedError()

    @abstractmethod
    def attach_tool(self, tool: Any) -> None:
        """
        Attaches a tool to the agent.
        :param tool: The tool to attach.
        """
        raise NotImplementedError()

    def _setup_system_prompt(self) -> None:
        """
        Appends system-defined instructions to the agent's prompt during initialization.
        Should be invoked by subclasses in their initialization process after configuration.
        """
        from agentkernel.core.tool import SystemToolFactory

        suffix = SystemToolFactory.get_system_prompt_suffix(self.name)
        self.override_system_prompt(prompt=suffix)

    def _attach_system_tools(self) -> None:
        """
        Attaches system-level tools to the agent during initialization.
        """
        from agentkernel.core.tool import SystemToolFactory

        system_tools = SystemToolFactory.get_all(self.name)
        self._warn_on_tool_name_collisions(system_tools)

        for tool in system_tools:
            self.attach_tool(tool.func)

    def _warn_on_tool_name_collisions(self, system_tools: list[Any]) -> None:
        """
        Warn when a system tool is about to shadow one the application already bound by hand.

        Runs after the framework adapter has taken the built native agent, so tools the
        application bound itself are already present and visible here. The collision is warned
        about and then allowed: skipping would make newly enabling a capability silently do
        nothing for this agent, which is the worse of the two failures. The cost is that both
        tools reach the framework -- tolerated by some, rejected at bind time by others, with
        this warning explaining why.

        Entirely defensive: an adapter exposing no `tools` collection yields no warning, never
        a raise.

        :param system_tools: The SystemTool instances about to be attached.
        :return: None.
        """
        native = getattr(self, "agent", None)
        existing = {name for name in (self._native_tool_name(tool) for tool in self._native_tools(native)) if name}
        colliding = sorted(existing.intersection(tool.name for tool in system_tools))
        if colliding:
            _log.warning(
                "Agent '%s' already has tools named %s; Agent Kernel is attaching system tools with the same names. "
                "The agent will carry both. If this agent was wired by hand, remove the manual binding or the configuration that enables it.",
                self.name,
                colliding,
            )

    @staticmethod
    def _native_tools(native: Any) -> Iterable[Any]:
        """
        Return whatever the native agent holds its tools in, as something iterable.

        Smolagents keys its tools by name -- `SmolagentsAgent._append_tools` writes
        `agent.tools[name] = tool` -- so iterating the attribute directly yields names, not
        tools. The keys are the names this warning is looking for, so the mapping is taken
        through `keys()` and :meth:`_native_tool_name` accepts a bare string.

        Anything that is neither a mapping nor a sequence yields nothing rather than raising,
        which is what makes this method's caller safe against an adapter that means something
        else entirely by `tools`.

        :param native: The framework's own agent object, or None.
        :return: The tools or tool names to inspect; empty when there are none to read.
        """
        tools = getattr(native, "tools", None)
        if isinstance(tools, Mapping):
            return tools.keys()
        if isinstance(tools, (list, tuple, set, frozenset)):
            return tools
        return ()

    @staticmethod
    def _native_tool_name(tool: Any) -> str | None:
        """
        Name one tool the framework already holds.

        :param tool: A tool object, or the name a mapping-shaped collection keyed it by.
        :return: The tool's name, or None when it cannot be named.
        """
        if isinstance(tool, str):
            return tool
        return getattr(tool, "name", None) or getattr(tool, "__name__", None)

    @staticmethod
    def _append_tools(agent: Any, wrapped: list[Any]) -> None:
        """
        Appends already-wrapped tools to a framework agent's list-based `tools` attribute, skipping duplicates.
        :param agent: The framework-native agent holding the `tools` attribute.
        :param wrapped: The wrapped tools to attach.
        """
        for w in wrapped:
            if not hasattr(agent, "tools") or agent.tools is None:
                agent.tools = []
            if w not in agent.tools:
                agent.tools.append(w)
