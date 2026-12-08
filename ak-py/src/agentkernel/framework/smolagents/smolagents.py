import asyncio
import contextvars
import functools
import inspect
import json
import logging
from collections.abc import AsyncGenerator, Callable, Mapping
from typing import Any, ClassVar
from uuid import uuid4

from smolagents import (
    ActionStep,
    ChatMessageStreamDelta,
    CodeAgent,
    FinalAnswerStep,
    LocalPythonExecutor,
    MultiStepAgent,
    PlanningStep,
    ToolCall,
    ToolCallingAgent,
    ToolOutput,
)
from smolagents import tool as smol_tool

from ...core import Agent as BaseAgent
from ...core import Module, Runner, Runtime, Session, ToolBuilder, ToolContext, ToolGate
from ...core.config import AKConfig
from ...core.event import MessageEnd, MessageStart, StreamEvent, TextDelta, ToolCallArgs, ToolCallEnd, ToolCallResult, ToolCallStart
from ...core.model import (
    AgentReply,
    AgentReplyAny,
    AgentReplyText,
    AgentRequest,
    AgentRequestAny,
    AgentRequestText,
)
from ...core.util.error_util import user_facing_error_message
from ...trace import Trace

FRAMEWORK = "smolagents"
_log = logging.getLogger("ak.smolagents.runner")
SmolagentsSupportedAgent = MultiStepAgent | CodeAgent | ToolCallingAgent


class SmolagentsSession:
    """
    SmolagentsSession class provides a session store for smolagents based agents.
    """

    def __init__(self):
        """
        Initializes a SmolagentsSession instance.
        """
        self._items: list[Any] = []

    def get_items(self) -> list[Any]:
        """
        Retrieve all stored session items.

        :return: List of session items.
        """
        return self._items

    def add_items(self, items: list[Any]) -> None:
        """
        Append items to the session store.

        :param items: Items to append.
        """
        self._items.extend(items)

    def clear(self) -> None:
        """
        Clear all items from the session store.
        """
        self._items.clear()


class _SmolagentsStreamMapper:
    """
    Translates one smolagents run generator into Agent Kernel stream events.

    Deltas carry prose and partial tool calls; complete `ToolCall` / `ToolOutput` objects follow
    them and close the calls. When the model has no `generate_stream`, smolagents yields whole
    `ActionStep` / `PlanningStep` objects instead, so their text and calls are emitted as a fallback.
    State is per-run; a `Runner` instance is shared across sessions.
    """

    def __init__(self):
        """
        Initializes a per-run mapper.
        """
        self._message_id: str | None = None
        self._step_text = ""
        self._last_step_text = ""
        self._text_emitted_this_step = False
        self._index_ids: dict[int, str] = {}
        self._open_calls: dict[str, str] = {}
        self._seen_calls: set[str] = set()
        self._aliases: dict[str, str] = {}
        self._pending_no_id: list[str] = []

    def events(self, item: Any) -> list[StreamEvent]:
        """
        Maps one smolagents stream item onto zero or more AK events.
        :param item: An item yielded by `run(..., stream=True)`.
        :return: The AK events this item produces.
        """
        if isinstance(item, ChatMessageStreamDelta):
            return self._delta(item)
        if isinstance(item, ToolCall):
            return self._tool_call(item)
        if isinstance(item, ToolOutput):
            return self._tool_output(item)
        if isinstance(item, (ActionStep, PlanningStep)):
            return self._close_step(item)
        if isinstance(item, FinalAnswerStep):
            return self._final_answer(item)
        return []

    def close(self) -> list[StreamEvent]:
        """
        Closes every boundary the stream left open.
        :return: The closing events.
        """
        events = self._close_calls()
        events.extend(self._close_message())
        return events

    def _delta(self, item: ChatMessageStreamDelta) -> list[StreamEvent]:
        events: list[StreamEvent] = []
        if item.content:
            events.extend(self._close_calls())
            events.extend(self._open_message())
            self._text_emitted_this_step = True
            self._step_text += item.content
            events.append(TextDelta(message_id=self._message_id, content=item.content))
        for delta in item.tool_calls or []:
            events.extend(self._tool_delta(delta))
        return events

    def _tool_delta(self, delta: Any) -> list[StreamEvent]:
        events = self._close_message()
        index = getattr(delta, "index", None)
        index = 0 if index is None else index
        function = getattr(delta, "function", None)
        name = getattr(function, "name", None) if function is not None else None
        call_id = getattr(delta, "id", None) or self._index_ids.get(index)
        if call_id is None:
            call_id = uuid4().hex
        self._index_ids[index] = call_id
        if call_id not in self._open_calls:
            self._open_calls[call_id] = name or ""
            self._seen_calls.add(call_id)
            events.append(ToolCallStart(tool_call_id=call_id, name=name or ""))
        arguments = getattr(function, "arguments", None) if function is not None else None
        if arguments:
            events.append(ToolCallArgs(tool_call_id=call_id, delta=arguments))
        return events

    def _tool_call(self, item: ToolCall) -> list[StreamEvent]:
        events = self._close_message()
        actual_id = item.id or ""
        if actual_id and actual_id in self._open_calls:
            self._open_calls.pop(actual_id, None)
            self._seen_calls.add(actual_id)
            events.append(ToolCallEnd(tool_call_id=actual_id))
            return events
        if actual_id and actual_id in self._seen_calls:
            return events
        # A complete ToolCall follows the deltas for the same call. When the deltas carried no id (or a
        # different one), close the call that was already announced rather than announcing a duplicate.
        target = self._match_open(item.name)
        if target is not None:
            self._open_calls.pop(target, None)
            self._seen_calls.add(target)
            if actual_id:
                self._aliases[actual_id] = target
                self._seen_calls.add(actual_id)
            else:
                self._pending_no_id.append(target)
            events.append(ToolCallEnd(tool_call_id=target))
            return events
        call_id = actual_id or uuid4().hex
        events.append(ToolCallStart(tool_call_id=call_id, name=item.name or ""))
        if item.arguments is not None:
            events.append(ToolCallArgs(tool_call_id=call_id, delta=self._arguments_text(item.arguments)))
        self._seen_calls.add(call_id)
        events.append(ToolCallEnd(tool_call_id=call_id))
        return events

    def _tool_output(self, item: ToolOutput) -> list[StreamEvent]:
        actual_id = item.id or getattr(item.tool_call, "id", None) or ""
        if not actual_id and self._pending_no_id:
            call_id = self._pending_no_id.pop(0)
        else:
            call_id = self._aliases.pop(actual_id, actual_id)
            if not call_id:
                call_id = self._match_open(getattr(item.tool_call, "name", None)) or uuid4().hex
        events: list[StreamEvent] = []
        if call_id in self._open_calls:
            self._open_calls.pop(call_id, None)
            events.append(ToolCallEnd(tool_call_id=call_id))
        events.append(ToolCallResult(tool_call_id=call_id, content=self._text(item.output)))
        return events

    def _match_open(self, name: str | None) -> str | None:
        matches = [call_id for call_id, call_name in self._open_calls.items() if call_name == (name or "")]
        if not matches and len(self._open_calls) == 1:
            matches = list(self._open_calls)
        return matches[0] if matches else None

    def _close_step(self, item: ActionStep | PlanningStep) -> list[StreamEvent]:
        events = self._close_calls()
        events.extend(self._close_message())
        if not self._text_emitted_this_step:
            text = item.model_output if isinstance(item, ActionStep) else item.plan
            if isinstance(text, str) and text.strip():
                message_id = uuid4().hex
                events.extend(
                    [MessageStart(message_id=message_id), TextDelta(message_id=message_id, content=text), MessageEnd(message_id=message_id)]
                )
                self._step_text = text
        for tool_call in getattr(item, "tool_calls", None) or []:
            if getattr(tool_call, "id", None) not in self._seen_calls:
                events.extend(self._tool_call(tool_call))
        self._last_step_text = self._step_text.strip()
        self._step_text = ""
        self._index_ids.clear()
        self._text_emitted_this_step = False
        return events

    def _final_answer(self, item: FinalAnswerStep) -> list[StreamEvent]:
        events = self._close_calls()
        events.extend(self._close_message())
        text = self._text(item.output)
        last_text = self._last_step_text or self._step_text.strip()
        if text and text != last_text:
            message_id = uuid4().hex
            events.extend([MessageStart(message_id=message_id), TextDelta(message_id=message_id, content=text), MessageEnd(message_id=message_id)])
        return events

    def _open_message(self) -> list[StreamEvent]:
        if self._message_id is not None:
            return []
        self._message_id = uuid4().hex
        return [MessageStart(message_id=self._message_id)]

    def _close_message(self) -> list[StreamEvent]:
        if self._message_id is None:
            return []
        message_id, self._message_id = self._message_id, None
        return [MessageEnd(message_id=message_id)]

    def _close_calls(self) -> list[StreamEvent]:
        if not self._open_calls:
            return []
        events = [ToolCallEnd(tool_call_id=call_id) for call_id in self._open_calls]
        self._open_calls.clear()
        return events

    @staticmethod
    def _arguments_text(value: Any) -> str:
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, default=str)
        except Exception:
            return str(value)

    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (dict, list)):
            try:
                return json.dumps(value, default=str)
            except Exception:
                return str(value)
        return str(value)


class SmolagentsRunner(Runner):
    """
    SmolagentsRunner class provides a runner for smolagents based agents.
    """

    def __init__(self):
        """
        Initializes a SmolagentsRunner instance.
        """
        super().__init__(FRAMEWORK)

    @staticmethod
    def _prompt(requests: list[AgentRequest]) -> tuple[str, AgentReplyText | None]:
        """
        Builds the text prompt from the request list.
        :param requests: The requests to the agent.
        :return: The prompt and, when the requests cannot be served, the reply to return instead.
        """
        prompt = ""
        for req in requests:
            if isinstance(req, AgentRequestAny):
                continue
            if isinstance(req, AgentRequestText):
                prompt = prompt + "\n" + req.prompt if prompt else req.prompt
            else:
                return prompt, AgentReplyText(
                    response="Sorry. Smolagents runner is unable to handle content other than text at the moment",
                    prompt=prompt,
                )
        if not prompt.strip():
            return prompt, AgentReplyText(response="Sorry. No valid text prompt found in the requests")
        return prompt, None

    @staticmethod
    def _next_or_end(iterator: Any) -> tuple[Any, bool]:
        """
        Pulls the next item without letting a `StopIteration` cross into an asyncio Future.
        :param iterator: The synchronous smolagents run generator.
        :return: The next item and False, or None and True when the generator is exhausted.
        """
        try:
            return next(iterator), False
        except StopIteration:
            return None, True

    @staticmethod
    def _session(session: Session) -> SmolagentsSession | None:
        """
        Returns the smolagents session associated with the provided session.

        :param session: The session to retrieve the smolagents session for.
        :return: SmolagentsSession instance, or None when no session is provided.
        """
        if session is None:
            return None
        return session.get(FRAMEWORK) or session.set(FRAMEWORK, SmolagentsSession())

    @staticmethod
    def _has_memory(agent: Any) -> bool:
        """
        Check whether the wrapped smolagents agent exposes memory steps.

        :param agent: The wrapped AgentKernel agent.
        :return: True if memory step storage is available, otherwise False.
        """
        return hasattr(agent.agent, "memory") and hasattr(agent.agent.memory, "steps")

    @classmethod
    def _hydrate_memory(cls, agent: Any, session: Session) -> None:
        """
        Restore framework memory from the AgentKernel session before execution.

        :param agent: The wrapped AgentKernel agent.
        :param session: The AgentKernel session.
        """
        if session is None or not cls._has_memory(agent):
            return
        smol_session = cls._session(session)
        saved_steps = smol_session.get_items()
        # Always hydrate when running with reset=False to prevent session bleed.
        agent.agent.memory.steps = saved_steps.copy()

    @classmethod
    def _sync_memory(cls, agent: Any, session: Session) -> None:
        """
        Persist framework memory back to the AgentKernel session after execution.

        :param agent: The wrapped AgentKernel agent.
        :param session: The AgentKernel session.
        """
        if session is None or not cls._has_memory(agent):
            return
        smol_session = cls._session(session)
        smol_session.clear()
        # Runtime-managed session backends (e.g., Redis/DynamoDB) handle storage.
        smol_session.add_items(agent.agent.memory.steps)

    async def run(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AgentReply:
        """
        Runs the smolagents agent with text inputs.

        :param agent: The smolagents-backed agent wrapper to run.
        :param session: The session to use for memory hydration and sync.
        :param requests: The list of incoming requests.
        :return: The result of the agent execution.
        """
        context: ToolContext | None = None
        prompt = ""
        try:
            context = ToolContext(Runtime.current(), agent, session, requests).set()
            prompt, invalid = self._prompt(requests)
            if invalid is not None:
                return invalid

            # Resolved once per run: the static options with a declared factory's result merged over them.
            options = await agent.resolve_run_options(session, requests)

            # Rehydrate framework memory from the AgentKernel session before execution.
            self._hydrate_memory(agent, session)

            # Injected as smolagents additional_args, only when a context is present.
            incoming = self._load_framework_context(session)
            # Resolved run options (max_steps, ...) first; reset and additional_args are AK-owned and written last.
            run_kwargs: dict[str, Any] = self._native_kwargs(options, reset=False)
            if incoming is not None:
                run_kwargs["additional_args"] = incoming
            else:
                run_kwargs.pop("additional_args", None)  # AK owns the key in both branches; the no-context call shape is unchanged

            # Preserve conversational continuity across requests without blocking the async event loop.
            reply = await asyncio.to_thread(agent.agent.run, prompt, **run_kwargs)

            # Persist updated framework memory back to the AgentKernel session.
            self._sync_memory(agent, session)

            # Only the keys the caller seeded: agent.state also holds framework-internal entries with no prefix
            # to filter on, so a brand-new key a tool adds is not round-tripped.
            produced: dict[str, Any] | None = None
            if incoming is not None and hasattr(agent.agent, "state") and isinstance(agent.agent.state, dict):
                produced = {k: agent.agent.state[k] for k in incoming if k in agent.agent.state}
            self._store_framework_context(session, incoming, produced)

            structured = AgentReplyAny.from_output(reply, prompt)
            if structured is not None:
                return structured

            return AgentReplyText(response=str(reply), prompt=prompt)
        except Exception as e:
            return AgentReplyText(response=user_facing_error_message(e), prompt=prompt)
        finally:
            if context is not None:
                context.reset()

    async def stream(self, agent: Any, session: Session, requests: list[AgentRequest]) -> AsyncGenerator[StreamEvent, None]:
        """
        Streams the smolagents agent response as Agent Kernel stream events.

        smolagents exposes a synchronous generator (`run(..., stream=True)`), so each item is pulled
        on a worker thread to keep the event loop responsive. With `stream_outputs` enabled the
        generator yields prose and tool-call deltas; the complete `ToolCall` / `ToolOutput` objects
        that follow are what close a call and carry its result. Models without `generate_stream`
        still yield whole steps, which the mapper emits as text and calls.

        :param agent: The smolagents-backed agent wrapper to run.
        :param session: The session to use for memory hydration and sync.
        :param requests: The list of incoming requests.
        :return: An async generator yielding StreamEvent objects.
        """
        context: ToolContext | None = None
        generator: Any = None
        previous_stream_outputs: Any = None
        try:
            context = ToolContext(Runtime.current(), agent, session, requests).set()
            prompt, invalid = self._prompt(requests)
            if invalid is not None:
                message_id = uuid4().hex
                yield MessageStart(message_id=message_id)
                yield TextDelta(message_id=message_id, content=invalid.response)
                yield MessageEnd(message_id=message_id)
                return

            # Resolved once per run: the static options with a declared factory's result merged over them.
            options = await agent.resolve_run_options(session, requests)

            # Rehydrate framework memory from the AgentKernel session before execution.
            self._hydrate_memory(agent, session)

            # Injected as smolagents additional_args, only when a context is present.
            incoming = self._load_framework_context(session)
            # Resolved run options (max_steps, ...) first; reset, stream and additional_args are AK-owned and written last.
            run_kwargs: dict[str, Any] = self._native_kwargs(options, reset=False, stream=True)
            if incoming is not None:
                run_kwargs["additional_args"] = incoming
            else:
                run_kwargs.pop("additional_args", None)  # AK owns the key in both branches; the no-context call shape is unchanged

            # Ask smolagents to emit token/tool deltas in addition to the completed steps, but only when the model
            # can stream: smolagents may call model.generate_stream whenever stream_outputs is set, without checking
            # that the model has it. A generate-only model keeps stream=True and yields whole completed steps instead.
            previous_stream_outputs = getattr(agent.agent, "stream_outputs", False)
            if hasattr(getattr(agent.agent, "model", None), "generate_stream"):
                agent.agent.stream_outputs = True

            generator = agent.agent.run(prompt, **run_kwargs)
            mapper = _SmolagentsStreamMapper()
            while True:
                item, done = await asyncio.to_thread(self._next_or_end, generator)
                if done:
                    break
                for event in mapper.events(item):
                    yield event
            for event in mapper.close():
                yield event

            # Persist updated framework memory back to the AgentKernel session, only after a normal drain.
            self._sync_memory(agent, session)

            # Only the keys the caller seeded: agent.state also holds framework-internal entries with no prefix
            # to filter on, so a brand-new key a tool adds is not round-tripped.
            # The answer has already streamed, so a write-back failure is logged rather than raised: raising would
            # skip the turn's session store and the done frame.
            try:
                produced: dict[str, Any] | None = None
                if incoming is not None and hasattr(agent.agent, "state") and isinstance(agent.agent.state, dict):
                    produced = {k: agent.agent.state[k] for k in incoming if k in agent.agent.state}
                self._store_framework_context(session, incoming, produced)
            except Exception as e:
                self._log_framework_context_stream_failure(session, e)
        finally:
            close = getattr(generator, "close", None) if generator is not None else None
            if close is not None:
                try:
                    close()
                except Exception as e:
                    # A generator already unwound by an exception can refuse to close; the run is over either way.
                    _log.debug(f"smolagents stream generator was already closed: {e}")
            if previous_stream_outputs is not None:
                agent.agent.stream_outputs = previous_stream_outputs
            if context is not None:
                context.reset()


class SmolagentsToolGate:
    """
    Puts the tool decision of a run on the tools of a smolagents agent (#603).

    smolagents runs a tool through `Tool.__call__`, which calls the instance's `forward`, whether a tool-calling
    agent dispatches the call or a code agent's local executor runs it. So the gate wraps `forward` on each
    tool: a call to a tool the run's ToolFilter does not allow returns the reason, which the model reads as
    the tool's result, and the tool is not run.

    A run's filter is the agent's it started with, while the agents it manages run their own tools inside it,
    so `agents` walks them: their tools are declared under the first agent and carry the gate too. Calling a
    managed agent is how the run moves work to it, and is not gated, nor is `final_answer`, which is how a run
    ends; no agent declares either.

    What the gate cannot reach is named by `ungated`: a tool added to an agent after it was loaded, and every
    tool of a code agent whose executor is not the local one, since a remote executor rebuilds each tool from
    its source in the sandbox. With an `authorization` block such an agent does not load (design Q12).

    The local executor runs each code action on a thread of its own, to put a time limit on it, and that thread
    does not inherit the caller's context: a tool called from the code would find no run, and nothing would be
    refused. `carry_the_run_into_code` makes the thread run in the context of the call that started it.
    """

    FINAL_ANSWER: ClassVar[str] = "final_answer"
    """
    The name smolagents keeps the tool that ends a run under
    """
    MARK: ClassVar[str] = "__ak_gated__"
    """
    The attribute the gate sets on a wrapped `forward`
    """

    @classmethod
    def agents(cls, root: Any) -> list[Any]:
        """
        Returns the agents a run of `root` can have call a tool: `root`, then the agents it manages and theirs,
        nearest first and each once.
        :param root: The native agent a run starts with.
        """
        reached = [root]
        seen = {id(root)}
        for agent in reached:
            for managed in (getattr(agent, "managed_agents", None) or {}).values():
                if id(managed) not in seen:
                    seen.add(id(managed))
                    reached.append(managed)
        return reached

    @classmethod
    def tools(cls, agent: Any) -> dict[str, Any]:
        """
        Returns one agent's tools by the name it calls them under, without `final_answer`. smolagents keys them
        by name; a list is accepted too, for an agent object that holds one.
        :param agent: A native agent.
        """
        tools = getattr(agent, "tools", None) or {}
        named = dict(tools) if isinstance(tools, dict) else {tool.name: tool for tool in tools}
        named.pop(cls.FINAL_ANSWER, None)
        return named

    @staticmethod
    def runs_tools_here(agent: Any) -> bool:
        """
        Whether an agent runs its tools in this process, where a wrapped `forward` is what is called: a code agent
        does only on the local executor, a tool-calling agent always.
        :param agent: A native agent.
        """
        executor = getattr(agent, "python_executor", None)
        return executor is None or isinstance(executor, LocalPythonExecutor)

    @classmethod
    def gated(cls, tool: Any) -> bool:
        """
        Whether a tool's `forward` carries the gate.
        :param tool: A native tool.
        """
        return bool(getattr(getattr(tool, "forward", None), cls.MARK, False))

    @classmethod
    def install(cls, root: Any) -> None:
        """
        Wraps `forward` on every tool a run of `root` can call, where the tool runs in this process. A tool that
        carries the gate already is left alone.
        :param root: The native agent a run starts with.
        """
        cls.carry_the_run_into_code()
        for agent in cls.agents(root):
            if not cls.runs_tools_here(agent):
                continue
            for tool in cls.tools(agent).values():
                if not cls.gated(tool):
                    tool.forward = cls._gate(tool)

    @classmethod
    def carry_the_run_into_code(cls) -> None:
        """
        Makes the local executor run a code action in the context of the call that started it.

        smolagents puts a time limit on a code action by running it on a fresh thread, through the `timeout`
        helper of `smolagents.local_python_executor`, which it looks up each time it runs code. The thread
        starts with an empty context, so the run's ToolContext, and with it the tool filter, would not reach a
        tool the code calls. The helper is replaced, once and for the process, by one that captures the
        caller's context and runs the code action in it; the time limit and its error are smolagents' own.
        Called only under an `authorization` block, with the gate.
        """
        from smolagents import local_python_executor

        original = local_python_executor.timeout
        if getattr(original, cls.MARK, False):
            return

        def timeout(timeout_seconds: int) -> Callable[[Callable], Callable]:
            limit = original(timeout_seconds)

            def decorator(func: Callable) -> Callable:
                @functools.wraps(func)
                def in_the_callers_context(*args: Any, **kwargs: Any) -> Any:
                    context = contextvars.copy_context()
                    return limit(functools.partial(context.run, func))(*args, **kwargs)

                return in_the_callers_context

            return decorator

        setattr(timeout, cls.MARK, True)
        local_python_executor.timeout = timeout

    @classmethod
    def ungated(cls, root: Any) -> list[str]:
        """
        Names the tools a run of `root` can call that carry no gate, each once.
        :param root: The native agent a run starts with.
        """
        names: list[str] = []
        for agent in cls.agents(root):
            local = cls.runs_tools_here(agent)
            for name, tool in cls.tools(agent).items():
                if (not local or not cls.gated(tool)) and name not in names:
                    names.append(name)
        return names

    @classmethod
    def _gate(cls, tool: Any) -> Callable:
        """
        Returns the gated `forward` of a tool: the reason for a call the run's filter refuses, the tool's own
        `forward` for any other. The tool's name is read when a call is checked.
        :param tool: The tool whose bound `forward` is wrapped.
        """
        forward = tool.forward

        @functools.wraps(forward)
        def gated_forward(*args: Any, **kwargs: Any) -> Any:
            reason = ToolGate.refusal(tool.name)
            if reason is not None:
                return reason
            return forward(*args, **kwargs)

        setattr(gated_forward, cls.MARK, True)
        return gated_forward


class SmolagentsAgent(BaseAgent):
    """
    SmolagentsAgent class provides an agent wrapping for smolagents based agents.
    """

    RESERVED_RUN_OPTIONS: ClassVar[Mapping[str, str]] = {
        "task": "built from the AgentRequest list by the runner",
        "reset": "fixed to False so memory persists across turns",
        "additional_args": "populated from the session's framework_context; seed it with Session.set_framework_context()",
        "stream": "the runner sets it per run: True for stream(), False for run()",
        "return_full_result": "the runner maps the final answer, not a RunResult",
    }

    def __init__(self, name: str, runner: SmolagentsRunner, agent: SmolagentsSupportedAgent):
        """
        Initializes a SmolagentsAgent instance.

        :param name: Name of the agent.
        :param runner: Runner associated with the agent.
        :param agent: The smolagents agent instance.
        """
        super().__init__(name, runner)
        self._agent = agent
        self._attach_system_tools()
        self._setup_system_prompt()
        self._gate_tools()

    def _gate_tools(self) -> None:
        """
        Puts the tool gate on the tools a run of this agent can call, when an `authorization` block is configured.
        Without the block the native tools are left exactly as the application built them.
        """
        if Runtime.access_gate() is not None:
            SmolagentsToolGate.install(self._agent)

    @property
    def agent(self) -> SmolagentsSupportedAgent:
        """
        Returns the underlying smolagents agent instance.
        """
        return self._agent

    def get_description(self):
        """
        Returns the description for this agent.
        """
        return getattr(self.agent, "system_prompt", getattr(self.agent, "description", "smolagents agent"))

    def override_system_prompt(self, prompt: str) -> None:
        """
        Appends the given prompt text to the smolagents system prompt.

        For versions where system_prompt is read-only, this updates
        prompt_templates["system_prompt"] instead.

        :param prompt: Prompt text to append.
        """
        # Newer smolagents versions expose a read-only `system_prompt`.
        # For those versions, update prompt_templates["system_prompt"] instead.
        prompt_templates = getattr(self.agent, "prompt_templates", None)
        if isinstance(prompt_templates, dict):
            current = prompt_templates.get("system_prompt") or ""
            if prompt not in current:
                prompt_templates["system_prompt"] = f"{current}\n{prompt}" if current else prompt
            return

        if hasattr(self.agent, "system_prompt") and self.agent.system_prompt:
            if prompt not in self.agent.system_prompt:
                try:
                    self.agent.system_prompt += "\n" + prompt
                except Exception:
                    pass
            return

        # Fallback for implementations that use `description` instead of `system_prompt`.
        if hasattr(self.agent, "description") and self.agent.description:
            if prompt not in self.agent.description:
                self.agent.description += "\n" + prompt

    def attach_tool(self, tool: Any) -> None:
        """
        Accepts a raw Callable and wraps it with SmolagentsToolBuilder before attaching,
        so the base Agent._attach_system_tools() can pass raw functions generically.

        :param tool: Raw Python callable or already-wrapped smolagents tool.
        """
        wrapped = SmolagentsToolBuilder.bind([tool])
        for w in wrapped:
            if not hasattr(self.agent, "tools") or self.agent.tools is None:
                self.agent.tools = []
            if isinstance(self.agent.tools, dict):
                if w.name not in self.agent.tools:
                    self.agent.tools[w.name] = w
            elif isinstance(self.agent.tools, list):
                if w not in self.agent.tools:
                    self.agent.tools.append(w)

        # Smolagents caches tool descriptions in the system prompt during init.
        # Rebuild the prompt cache after attaching tools.
        if hasattr(self.agent, "initialize_system_prompt"):
            try:
                new_prompt = self.agent.initialize_system_prompt()
                if hasattr(self.agent, "memory") and hasattr(self.agent.memory, "system_prompt"):
                    self.agent.memory.system_prompt.system_prompt = new_prompt
            except Exception:
                pass
        self._gate_tools()

    def _native_description(self) -> str:
        """
        Returns the native agent's `description`, the text smolagents gives a manager agent about this one. Never
        the system prompt, which is what `get_description()` answers with.
        """
        return getattr(self.agent, "description", None) or ""

    def get_tool_names(self) -> list[str]:
        """
        Returns the names of the tools a run of the agent can call: the native agent's own, then those of the
        agents it manages and theirs, each under the name it is called by and each once. A run's tool filter is
        this agent's whichever of them calls a tool, so a policy for this agent names their tools too.

        Not reported: the framework's own `final_answer`, which is how a run ends, and the managed agents
        themselves, which the model calls to hand them work. The tool gate leaves both alone.
        """
        return list(self._declared_tools())

    def _tool_descriptions(self) -> dict[str, str]:
        """
        Returns the description of each declared tool by name.
        """
        return {name: getattr(tool, "description", None) or "" for name, tool in self._declared_tools().items()}

    def ungated_tool_names(self) -> list[str]:
        """
        Returns the tools a run of the agent can call that carry no gate: one added to an agent after it was
        loaded, and every tool of a code agent whose executor is not the local one.
        """
        return SmolagentsToolGate.ungated(self.agent)

    def _declared_tools(self) -> dict[str, Any]:
        """
        Returns the tools a run can call by name, the agent's own first; a name two agents share is kept once.
        """
        declared: dict[str, Any] = {}
        for agent in SmolagentsToolGate.agents(self.agent):
            for name, tool in SmolagentsToolGate.tools(agent).items():
                declared.setdefault(name, tool)
        return declared


class SmolagentsModule(Module):
    """
    SmolagentsModule class provides a module for smolagents based agents.
    """

    def __init__(self, agents: list[SmolagentsSupportedAgent], runner: SmolagentsRunner = None):
        """
        Initializes a SmolagentsModule instance.

        :param agents: List of agents in the module.
        :param runner: Custom runner associated with the module.
        """
        super().__init__()
        if runner is not None:
            self.runner = runner
        elif AKConfig.get().trace.enabled:
            self.runner = Trace.get().smolagents()
        else:
            self.runner = SmolagentsRunner()
        self.load(agents)

    def _wrap(self, agent: SmolagentsSupportedAgent, agents: list[SmolagentsSupportedAgent]) -> BaseAgent:
        """
        Wraps the provided agent in a SmolagentsAgent instance.

        :param agent: Agent to wrap.
        :param agents: List of agents in the module.
        :return: SmolagentsAgent instance.
        """
        name = getattr(agent, "name", "smolagent")
        return SmolagentsAgent(name, self.runner, agent)

    def load(self, agents: list[SmolagentsSupportedAgent]) -> "SmolagentsModule":
        """
        Loads the specified agents into the module by replacing current agents.

        :param agents: List of agents to load.
        :return: SmolagentsModule instance.
        """
        super().load(agents)
        return self

    def _native_agent_name(self, agent: SmolagentsSupportedAgent) -> str:
        """
        smolagents agents are registered under their `name`, falling back to a fixed name when unset.
        :param agent: The native smolagents agent.
        :return: The registered agent name.
        """
        return getattr(agent, "name", "smolagent")


class SmolagentsToolBuilder(ToolBuilder):
    """
    Tool builder for smolagents.

    Wraps generic tool functions into smolagents-compatible tool definitions
    using the smolagents tool helper.
    """

    @classmethod
    def _wrap(cls, func: Callable) -> Callable:
        """
        Patch the docstring of a function so that it strictly adheres to
        smolagents' JSON schema generator requirements which strictly require Google-format.

        :param func: Original python function
        :return: Wrapped function with patched docstring
        """
        doc = func.__doc__ or func.__name__
        if "Args:" not in doc:
            sig = inspect.signature(func)
            args_lines = []
            for name, param in sig.parameters.items():
                args_lines.append(f"    {name}: {name}")
            if args_lines:
                doc += "\n\nArgs:\n" + "\n".join(args_lines)

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)

        wrapper.__doc__ = doc
        return wrapper

    @classmethod
    def bind(cls, funcs: list[Callable]) -> list[Any]:
        """
        Bind generic tool functions to smolagents tool definitions.

        :param funcs: List of generic tool functions to bind.
        :return: List of smolagents-compatible tool definitions.
        :raises TypeError: If any item in funcs is not callable.
        """
        tools = []
        for func in funcs:
            if not callable(func):
                raise TypeError(f"Expected a callable, got {type(func).__name__}")
            patched_func = cls._wrap(func)
            tools.append(smol_tool(patched_func))
        return tools
