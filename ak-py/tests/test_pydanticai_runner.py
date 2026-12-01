import asyncio
import logging
from contextlib import asynccontextmanager
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, FunctionToolset, RunContext
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessagesTypeAdapter,
    OutputToolResultEvent,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
    ToolReturnPart,
)
from pydantic_ai.models.test import TestModel
from pydantic_ai.run import AgentRunResultEvent
from pydantic_core import to_jsonable_python

from agentkernel.core import Session
from agentkernel.core.builder import SessionStoreBuilder
from agentkernel.core.config import AKConfig
from agentkernel.core.model import (
    AgentPausedReplyAny,
    AgentReplyAny,
    AgentReplyText,
    AgentRequestText,
    AgentResumeRequestAny,
    ResumeDecision,
)
from agentkernel.core.paused_run import PausedRunState
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.serde import BinarySerde
from agentkernel.core.tool import SystemToolFactory
from agentkernel.framework.pydanticai.pydanticai import FRAMEWORK, PydanticAIAgent, PydanticAIModule, PydanticAIRunner, PydanticAISession


class CalendarEvent(BaseModel):
    name: str
    date: str


def _bare_agent():
    """A mock AK agent carrying the members every runner reads before its native call (spec #758)."""
    mock_agent = MagicMock()
    mock_agent.run_options = {}
    mock_agent.resolve_run_options = AsyncMock(side_effect=lambda session, requests: dict(mock_agent.run_options))
    return mock_agent


def _mock_agent(output, messages=None):
    """
    Build a mock wrapping a native Pydantic AI agent whose ``run()`` returns a result with ``.output``.
    ``run()`` is an instance method on the agent itself, so the mock lives on ``mock_agent.agent.run``.
    """
    mock_run_result = MagicMock()
    mock_run_result.output = output
    mock_run_result.all_messages = MagicMock(return_value=messages or [])

    mock_agent = _bare_agent()
    mock_agent.agent = MagicMock()
    mock_agent.agent.run = AsyncMock(return_value=mock_run_result)
    return mock_agent


def _mock_stream_events_agent(events, on_stream=None, messages=None):
    """
    Build a mock agent whose ``run_stream_events`` is an async context manager yielding ``events`` and
    then the terminal ``AgentRunResultEvent``, so ``stream()`` can be driven (and closed mid-stream)
    without Pydantic AI's real anyio scopes. The deps the runner injected are recorded on
    ``captured_deps``; ``on_stream`` mutates them like a native tool would.

    The events themselves are real SDK objects (see the ``_text_*`` helpers), so these tests pin the
    wire shape rather than a mock's.
    """
    mock_agent = _bare_agent()
    mock_agent.captured_deps = None

    @asynccontextmanager
    async def run_stream_events(content, message_history=None, deps=None, **kwargs):
        mock_agent.captured_deps = deps

        async def stream():
            if on_stream is not None and deps is not None:
                on_stream(deps)
            for event in events:
                yield event
            result = MagicMock()
            result.all_messages = MagicMock(return_value=messages or [])
            yield AgentRunResultEvent(result=result)

        yield stream()

    mock_agent.agent = MagicMock()
    mock_agent.agent.run_stream_events = run_stream_events
    return mock_agent


def _text_start(index=0, content="", part_id=None, previous_part_kind=None):
    return PartStartEvent(index=index, part=TextPart(content=content, id=part_id), previous_part_kind=previous_part_kind)


def _text_delta(index=0, content="x"):
    return PartDeltaEvent(index=index, delta=TextPartDelta(content_delta=content))


def _text_end(index=0, next_part_kind=None):
    return PartEndEvent(index=index, part=TextPart(content=""), next_part_kind=next_part_kind)


def _thinking_start(index=0, content="", previous_part_kind=None):
    return PartStartEvent(index=index, part=ThinkingPart(content=content), previous_part_kind=previous_part_kind)


def _thinking_delta(index=0, content="reasoning"):
    return PartDeltaEvent(index=index, delta=ThinkingPartDelta(content_delta=content))


def _thinking_end(index=0, next_part_kind=None):
    return PartEndEvent(index=index, part=ThinkingPart(content=""), next_part_kind=next_part_kind)


def _tool_start(index=0, name="lookup", args=None, tool_call_id="t1"):
    return PartStartEvent(index=index, part=ToolCallPart(tool_name=name, args=args, tool_call_id=tool_call_id))


def _tool_args_delta(index=0, args_delta='{"q": "x"}', tool_call_id="t1"):
    return PartDeltaEvent(index=index, delta=ToolCallPartDelta(args_delta=args_delta, tool_call_id=tool_call_id))


def _tool_end(index=0, name="lookup", tool_call_id="t1"):
    return PartEndEvent(index=index, part=ToolCallPart(tool_name=name, args=None, tool_call_id=tool_call_id))


def _tool_result(name="lookup", content="42", tool_call_id="t1"):
    return FunctionToolResultEvent(part=ToolReturnPart(tool_name=name, content=content, tool_call_id=tool_call_id))


async def _collect(runner, events, session=None, on_stream=None, messages=None):
    """Drive PydanticAIRunner.stream over a scripted SDK event list and return the AK events."""
    session = session if session is not None else Session("stream-session")
    agent = _mock_stream_events_agent(events, on_stream=on_stream, messages=messages)
    collected = [event async for event in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]
    return collected, agent


def _shape(events):
    """The event sequence by discriminator. Derived ids are uuid4, so they cannot be asserted."""
    return [event.type for event in events]


class TestPydanticAIRunnerFrameworkContext:
    """
    framework_context injection and write-back for PydanticAIRunner. The context is injected as ``deps``,
    and tools mutating it through ``RunContext.deps`` round-trip back to the session.
    """

    @pytest.mark.asyncio
    async def test_context_injected_as_deps(self):
        runner = PydanticAIRunner()
        session = Session("s")
        session.set_framework_context({"user_id": "42"})

        mock_agent = _mock_agent(output="done")
        await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        _, kwargs = mock_agent.agent.run.call_args
        assert kwargs["deps"] == {"user_id": "42"}
        # History handling is unchanged by the injection.
        assert "message_history" in kwargs

    @pytest.mark.asyncio
    async def test_absent_key_passes_deps_none(self):
        """Matches today's implicit behaviour: no context set means the deps default."""
        runner = PydanticAIRunner()
        session = Session("s")

        mock_agent = _mock_agent(output="done")
        await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        _, kwargs = mock_agent.agent.run.call_args
        assert kwargs["deps"] is None
        assert session.get_framework_context() is None

    @pytest.mark.asyncio
    async def test_in_place_mutation_written_back(self):
        """A RunContext-taking tool mutating ctx.deps round-trips to the session key."""
        runner = PydanticAIRunner()
        session = Session("s")
        session.set_framework_context({"cart": []})

        mock_result = MagicMock()
        mock_result.output = "done"
        mock_result.all_messages = MagicMock(return_value=[])

        async def fake_run(content, message_history=None, deps=None):
            deps["cart"].append("apple")
            return mock_result

        mock_agent = _bare_agent()
        mock_agent.agent = MagicMock()
        mock_agent.agent.run = fake_run

        await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        assert session.get_framework_context() == {"cart": ["apple"]}

    @pytest.mark.asyncio
    async def test_error_leaves_stored_context_intact(self):
        runner = PydanticAIRunner()
        session = Session("s")
        session.set_framework_context({"cart": []})

        mock_agent = _bare_agent()
        mock_agent.agent = MagicMock()
        mock_agent.agent.run = AsyncMock(side_effect=Exception("boom"))

        reply = await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        assert isinstance(reply, AgentReplyText)
        assert session.get_framework_context() == {"cart": []}

    @pytest.mark.asyncio
    async def test_stream_normal_drain_writes_back(self):
        """Uses the real run_stream_events path: a native tool mutates ctx.deps, write-back stores it."""
        runner = PydanticAIRunner()
        session = Session("stream-session")
        session.set_framework_context({"cart": []})

        native = Agent(model=TestModel(custom_output_text="ok"), name="s", deps_type=dict)

        @native.tool
        def add_item(ctx: RunContext[dict], item: str) -> str:
            """Append an item to the caller's cart carried in deps."""
            ctx.deps["cart"].append("apple")
            return "added"

        agent = PydanticAIAgent("s", runner, native)

        deltas = [delta async for delta in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]

        assert deltas
        assert session.get_framework_context() == {"cart": ["apple"]}

    @pytest.mark.asyncio
    async def test_stream_disconnect_leaves_context_intact(self):
        """
        A client disconnect (GeneratorExit at a yield) skips the write-back after the delta loop.
        Mocks run_stream_events because closing the generator from the test task cannot unwind
        Pydantic AI's real anyio cancel scope.
        """
        runner = PydanticAIRunner()
        session = Session("stream-session")
        session.set_framework_context({"cart": []})

        mock_agent = _mock_stream_events_agent(
            [_text_start(content="hello"), _text_delta(content=" world"), _text_end()],
            on_stream=lambda deps: deps["cart"].append("apple"),
        )

        agen = runner.stream(mock_agent, session, [AgentRequestText(prompt="hi")])
        first = await agen.__anext__()
        assert first.type == "message_start"
        await agen.aclose()  # simulate client disconnect at the yield

        assert session.get_framework_context() == {"cart": []}

    @pytest.mark.asyncio
    async def test_stream_injects_deps_and_absent_key_passes_none(self):
        runner = PydanticAIRunner()
        session = Session("stream-session")

        _, mock_agent = await _collect(runner, [_text_start(content="hi"), _text_end()], session=session)
        assert mock_agent.captured_deps is None
        assert session.get_framework_context() is None

        session.set_framework_context({"user_id": "42"})
        _, mock_agent = await _collect(runner, [_text_start(content="hi"), _text_end()], session=session)
        assert mock_agent.captured_deps == {"user_id": "42"}

    @pytest.mark.asyncio
    async def test_stream_write_back_failure_is_logged_not_raised(self, caplog):
        """A non-picklable context must not turn an already-streamed response into a transport error."""
        runner = PydanticAIRunner()
        session = Session("stream-session")
        session.set_framework_context({"cart": []})

        native = Agent(model=TestModel(custom_output_text="ok"), name="s", deps_type=dict)

        @native.tool
        def stash_callable(ctx: RunContext[dict], item: str) -> str:
            """Store a non-picklable value, standing in for a tool that stashes a live handle."""
            ctx.deps["bad"] = lambda: 1
            return "stashed"

        agent = PydanticAIAgent("s", runner, native)

        with caplog.at_level(logging.ERROR, logger="ak.core.runner"):
            deltas = [delta async for delta in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]

        assert deltas
        assert session.get_framework_context() == {"cart": []}
        assert any("framework_context write-back was skipped" in r.message for r in caplog.records)


class TestPydanticAIRunnerErrorHandling:
    """Test error handling in PydanticAIRunner.run() method"""

    @pytest.mark.asyncio
    async def test_runner_with_none_reply_returns_empty_string(self):
        """Test that None outputs are converted to empty strings"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="hello")]

        reply = await runner.run(_mock_agent(output=None), session, requests)

        assert isinstance(reply, AgentReplyText)
        assert reply.response == ""

    @pytest.mark.asyncio
    async def test_runner_with_normal_text_reply(self):
        """Test normal text reply handling"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="what is 2+2?")]
        expected_reply = "The answer is 4"

        reply = await runner.run(_mock_agent(output=expected_reply), session, requests)

        assert isinstance(reply, AgentReplyText)
        assert reply.response == expected_reply

    @pytest.mark.asyncio
    async def test_runner_handles_generic_exception(self):
        """Test that generic exceptions are caught and normalized"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="test")]

        mock_agent = _bare_agent()
        mock_agent.agent = MagicMock()
        mock_agent.agent.run = AsyncMock(side_effect=Exception("Something went wrong"))

        reply = await runner.run(mock_agent, session, requests)

        assert isinstance(reply, AgentReplyText)
        # Error should be normalized - should start with "Error"
        assert reply.response.startswith("Error")

    @pytest.mark.asyncio
    async def test_runner_handles_service_unavailable_error(self):
        """Test that 503 Service Unavailable errors are properly normalized"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="test query")]

        class ServiceUnavailableError(Exception):
            def __init__(self):
                super().__init__("Service temporarily unavailable")
                self.status_code = 503

        mock_agent = _bare_agent()
        mock_agent.agent = MagicMock()
        mock_agent.agent.run = AsyncMock(side_effect=ServiceUnavailableError())

        reply = await runner.run(mock_agent, session, requests)

        assert isinstance(reply, AgentReplyText)
        assert "Error" in reply.response

    @pytest.mark.asyncio
    async def test_runner_handles_rate_limit_error(self):
        """Test that rate limit errors are properly normalized"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="too many requests")]

        class RateLimitError(Exception):
            def __init__(self):
                super().__init__("Rate limit exceeded")
                self.status_code = 429

        mock_agent = _bare_agent()
        mock_agent.agent = MagicMock()
        mock_agent.agent.run = AsyncMock(side_effect=RateLimitError())

        reply = await runner.run(mock_agent, session, requests)

        assert isinstance(reply, AgentReplyText)
        assert "Error" in reply.response

    @pytest.mark.asyncio
    async def test_runner_normalizes_numeric_reply(self):
        """Test that numeric outputs are converted to strings"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="what is 2+2?")]

        reply = await runner.run(_mock_agent(output=42), session, requests)

        assert isinstance(reply, AgentReplyText)
        assert reply.response == "42"
        assert isinstance(reply.response, str)

    @pytest.mark.asyncio
    async def test_runner_no_valid_content_short_circuits(self):
        """Test that a request list with no usable content short-circuits without invoking the agent"""
        runner = PydanticAIRunner()
        session = Session("test-session")
        mock_agent = _mock_agent(output="should not be used")

        reply = await runner.run(mock_agent, session, [])

        assert isinstance(reply, AgentReplyText)
        assert reply.response == "Sorry. No valid content found in the requests"
        mock_agent.agent.run.assert_not_called()


class TestPydanticAIRunnerStructuredOutput:
    """Test structured output detection on AgentRunResult.output"""

    @pytest.mark.asyncio
    async def test_pydantic_output_returns_agent_reply_any(self):
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="extract the event")]

        reply = await runner.run(_mock_agent(output=CalendarEvent(name="Launch", date="2026-07-08")), session, requests)

        assert isinstance(reply, AgentReplyAny)
        assert reply.content == {"name": "Launch", "date": "2026-07-08"}
        assert reply.prompt == "extract the event"

    @pytest.mark.asyncio
    async def test_dict_output_returns_agent_reply_any(self):
        runner = PydanticAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="extract the event")]

        reply = await runner.run(_mock_agent(output={"name": "Launch", "date": "2026-07-08"}), session, requests)

        assert isinstance(reply, AgentReplyAny)
        assert reply.content == {"name": "Launch", "date": "2026-07-08"}


class TestPydanticAIRunnerStreaming:
    """
    PydanticAIRunner.stream() yields AK events and persists session history from the streamed result,
    mirroring the run() tests. Uses the real TestModel streaming path rather than mocks, so this is
    what proves `run_stream_events` is driven correctly against the real SDK.
    """

    @pytest.mark.asyncio
    async def test_stream_yields_bracketed_events_and_persists_history(self):
        runner = PydanticAIRunner()
        session = Session("stream-session")
        native = Agent(model=TestModel(custom_output_text="hello world from stream"), name="s")
        agent = PydanticAIAgent("s", runner, native)

        events = [event async for event in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]

        # Real events from the real SDK: the message is bracketed and its deltas reassemble into it.
        assert events
        assert events[0].type == "message_start"
        assert events[-1].type == "message_end"
        assert "".join(e.content for e in events if e.type == "text_delta") == "hello world from stream"
        # One message, so every boundary and delta carries the same id.
        assert len({e.message_id for e in events}) == 1

        # The streamed run persisted its message history into the framework session (jsonable form),
        # so a follow-up turn resumes the conversation just like the run() path.
        fw_session = session.get(FRAMEWORK)
        assert isinstance(fw_session, PydanticAISession)
        assert fw_session.messages
        assert ModelMessagesTypeAdapter.validate_python(fw_session.messages)

    @pytest.mark.asyncio
    async def test_stream_no_valid_content_yields_nothing(self):
        """A request list with no usable content short-circuits before invoking the agent."""
        runner = PydanticAIRunner()
        session = Session("stream-session")
        native = Agent(model=TestModel(custom_output_text="unused"), name="s")
        agent = PydanticAIAgent("s", runner, native)

        deltas = [delta async for delta in runner.stream(agent, session, [])]

        assert deltas == []
        assert session.get(FRAMEWORK) is None


class TestPydanticAIRunnerStreamEvents:
    """The event mapping added in PR 6. Every stream is driven by the part events; the ids come from
    the framework where it supplies one and are derived where it does not."""

    @pytest.mark.asyncio
    async def test_a_message_is_bracketed_around_its_deltas(self):
        events, _ = await _collect(PydanticAIRunner(), [_text_start(content="he"), _text_delta(content="llo"), _text_end()])
        assert _shape(events) == ["message_start", "text_delta", "text_delta", "message_end"]
        assert "".join(e.content for e in events if e.type == "text_delta") == "hello"
        assert len({e.message_id for e in events}) == 1

    @pytest.mark.asyncio
    async def test_the_providers_part_id_is_used_when_it_supplies_one(self):
        events, _ = await _collect(PydanticAIRunner(), [_text_start(content="hi", part_id="prov-1"), _text_end()])
        assert {e.message_id for e in events} == {"prov-1"}

    @pytest.mark.asyncio
    async def test_an_empty_start_emits_no_delta(self):
        events, _ = await _collect(PydanticAIRunner(), [_text_start(content=""), _text_end()])
        assert _shape(events) == ["message_start", "message_end"]

    @pytest.mark.asyncio
    async def test_reasoning_maps_to_its_own_stream_and_never_to_the_answer(self):
        """§4 rule 5: reasoning must not reach `StreamChunk.delta`, so it can never be a TextDelta."""
        events, _ = await _collect(PydanticAIRunner(), [_thinking_start(content="th"), _thinking_delta(content="inking"), _thinking_end()])
        assert _shape(events) == ["reasoning_start", "reasoning_delta", "reasoning_delta", "reasoning_end"]
        assert "".join(e.content for e in events if e.type == "reasoning_delta") == "thinking"

    @pytest.mark.asyncio
    async def test_reasoning_and_the_answer_do_not_share_an_id(self):
        events, _ = await _collect(
            PydanticAIRunner(),
            [_thinking_start(index=0, content="t"), _thinking_end(index=0), _text_start(index=1, content="a"), _text_end(index=1)],
        )
        reasoning = {e.message_id for e in events if e.type.startswith("reasoning")}
        answer = {e.message_id for e in events if e.type in ("message_start", "text_delta", "message_end")}
        assert reasoning and answer and not (reasoning & answer)

    @pytest.mark.asyncio
    async def test_a_tool_call_opens_fills_and_closes_on_its_own_id(self):
        events, _ = await _collect(
            PydanticAIRunner(),
            [_tool_start(args=None), _tool_args_delta(args_delta='{"q": "x"}'), _tool_end()],
        )
        assert _shape(events) == ["tool_call_start", "tool_call_args", "tool_call_end"]
        assert {e.tool_call_id for e in events} == {"t1"}
        assert [e.delta for e in events if e.type == "tool_call_args"] == ['{"q": "x"}']

    @pytest.mark.asyncio
    async def test_dict_arguments_are_serialised(self):
        """Providers differ: some stream JSON text, others hand over a parsed dict."""
        events, _ = await _collect(PydanticAIRunner(), [_tool_start(args={"q": "x"}), _tool_end()])
        assert [e.delta for e in events if e.type == "tool_call_args"] == ['{"q": "x"}']

    @pytest.mark.asyncio
    async def test_a_tool_result_correlates_to_the_call(self):
        events, _ = await _collect(PydanticAIRunner(), [_tool_start(), _tool_end(), _tool_result(content="42")])
        assert _shape(events) == ["tool_call_start", "tool_call_end", "tool_call_result"]
        assert {e.tool_call_id for e in events} == {"t1"}
        assert [e.content for e in events if e.type == "tool_call_result"] == ["42"]

    @pytest.mark.asyncio
    async def test_an_output_tool_result_closes_its_call_too(self):
        """A structured-output run's final-answer call must resolve, not hang.

        With `output_type` set, the model's answer arrives as an ordinary tool-call part — so the
        part events bracket it — but its result comes back as `OutputToolResultEvent` rather than
        `FunctionToolResultEvent`. Dropping it leaves a tool card an AG-UI client can never close.
        Pydantic AI's own AG-UI adapter emits the result for output tools through the same path it
        uses for function tools.
        """
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _tool_start(name="final_result", tool_call_id="o1"),
                _tool_end(name="final_result", tool_call_id="o1"),
                OutputToolResultEvent(part=ToolReturnPart(tool_name="final_result", content={"city": "x"}, tool_call_id="o1")),
            ],
        )
        assert _shape(events) == ["tool_call_start", "tool_call_end", "tool_call_result"]
        assert {e.tool_call_id for e in events} == {"o1"}
        assert [e.content for e in events if e.type == "tool_call_result"] == ['{"city": "x"}']

    @pytest.mark.asyncio
    async def test_the_tool_call_event_is_ignored_so_calls_are_not_doubled(self):
        """The part events already opened, filled and closed the call — the same reason OpenAI ignores
        `message_output_created`."""
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _tool_start(args={"q": "x"}),
                _tool_end(),
                FunctionToolCallEvent(part=ToolCallPart(tool_name="lookup", args={"q": "x"}, tool_call_id="t1")),
            ],
        )
        assert _shape(events).count("tool_call_start") == 1

    @pytest.mark.asyncio
    async def test_a_repeated_index_gets_a_new_id_rather_than_colliding(self):
        """The deviation from §10's sketch. `index` is scoped to one response and the SDK states a
        repeat *replaces* the part, so using it as the id would splice two unrelated messages into one
        bubble in any AG-UI client. The old stream is closed before the new one opens."""
        events, _ = await _collect(
            PydanticAIRunner(),
            [_text_start(index=0, content="first"), _text_start(index=0, content="second"), _text_end(index=0)],
        )
        assert _shape(events) == ["message_start", "text_delta", "message_end", "message_start", "text_delta", "message_end"]
        ids = [e.message_id for e in events if e.type == "message_start"]
        assert len(set(ids)) == 2

    @pytest.mark.asyncio
    async def test_a_delta_for_a_part_that_never_opened_is_dropped(self):
        """There is no id to correlate it to, and inventing one strands the fragment in a message no
        boundary describes."""
        events, _ = await _collect(PydanticAIRunner(), [_text_delta(index=7, content="orphan")])
        assert events == []

    @pytest.mark.asyncio
    async def test_an_unclosed_part_is_closed_when_the_stream_drains(self):
        events, _ = await _collect(PydanticAIRunner(), [_text_start(content="hi")])
        assert _shape(events) == ["message_start", "text_delta", "message_end"]

    @pytest.mark.asyncio
    async def test_a_missing_terminal_event_is_logged_rather_than_losing_history_silently(self, caplog):
        """The write-back is the only thing carrying the conversation into the next turn. Without the
        terminal event there is nothing to read `all_messages()` off, and the next request would start
        with no history — so the absence has to be audible."""
        session = Session("stream-session")
        agent = _mock_stream_events_agent([_text_start(content="hi"), _text_end()])

        # Drop the terminal AgentRunResultEvent the double normally appends.
        original = agent.agent.run_stream_events

        @asynccontextmanager
        async def without_result(*args, **kwargs):
            async with original(*args, **kwargs) as events:

                async def filtered():
                    async for event in events:
                        if getattr(event, "event_kind", None) != "agent_run_result":
                            yield event

                yield filtered()

        agent.agent.run_stream_events = without_result

        with caplog.at_level(logging.WARNING, logger="ak.pydanticai.runner"):
            collected = [event async for event in PydanticAIRunner().stream(agent, session, [AgentRequestText(prompt="hi")])]

        assert collected  # the response still streamed
        assert session.get(FRAMEWORK).messages == []
        assert any("conversation history was not persisted" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_the_history_write_back_reads_the_terminal_result_event(self):
        """`all_messages()` now comes off the `agent_run_result` event captured as it passed, not off
        the context manager's value."""
        session = Session("stream-session")
        events, _ = await _collect(PydanticAIRunner(), [_text_start(content="hi"), _text_end()], session=session, messages=[{"kind": "request"}])
        assert events
        assert session.get(FRAMEWORK).messages == [{"kind": "request"}]


class TestPydanticAIRunnerAdjacentParts:
    """A model can split one response across several parts of the same kind, and each must not become
    its own assistant bubble. The SDK marks the seam with `previous_part_kind` / `next_part_kind`
    precisely so a UI can group them, and Pydantic AI's own AG-UI adapter uses exactly those fields
    (`pydantic_ai/ui/ag_ui/_event_stream.py`, `follows_text`). Matching it is what makes a split
    response look the same through AK as through the first-party path."""

    @pytest.mark.asyncio
    async def test_adjacent_text_parts_are_one_message(self):
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _text_start(index=0, content="one "),
                _text_end(index=0, next_part_kind="text"),
                _text_start(index=1, content="two", previous_part_kind="text"),
                _text_end(index=1),
            ],
        )
        assert _shape(events) == ["message_start", "text_delta", "text_delta", "message_end"]
        assert len({event.message_id for event in events}) == 1
        assert "".join(e.content for e in events if e.type == "text_delta") == "one two"

    @pytest.mark.asyncio
    async def test_adjacent_thinking_parts_are_one_trace(self):
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _thinking_start(index=0, content="rea"),
                _thinking_end(index=0, next_part_kind="thinking"),
                _thinking_start(index=1, content="soning", previous_part_kind="thinking"),
                _thinking_end(index=1),
            ],
        )
        assert _shape(events) == ["reasoning_start", "reasoning_delta", "reasoning_delta", "reasoning_end"]
        assert len({event.message_id for event in events}) == 1

    @pytest.mark.asyncio
    async def test_a_thinking_part_between_two_text_parts_breaks_the_merge(self):
        """Only *adjacent same-kind* parts group. Reasoning in between means the answer resumes as a
        new message, which is what actually happened."""
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _text_start(index=0, content="a"),
                _text_end(index=0, next_part_kind="thinking"),
                _thinking_start(index=1, content="t", previous_part_kind="text"),
                _thinking_end(index=1, next_part_kind="text"),
                _text_start(index=2, content="b", previous_part_kind="thinking"),
                _text_end(index=2),
            ],
        )
        assert _shape(events) == [
            "message_start",
            "text_delta",
            "message_end",
            "reasoning_start",
            "reasoning_delta",
            "reasoning_end",
            "message_start",
            "text_delta",
            "message_end",
        ]
        assert len({event.message_id for event in events}) == 3

    @pytest.mark.asyncio
    async def test_a_promised_continuation_that_never_arrives_is_closed_on_drain(self):
        """`next_part_kind` is a promise about the next part, not a guarantee the run makes it there.
        Held-open streams are drained too, or a client waits forever for a message that never closes."""
        events, _ = await _collect(PydanticAIRunner(), [_text_start(index=0, content="hi"), _text_end(index=0, next_part_kind="text")])
        assert _shape(events) == ["message_start", "text_delta", "message_end"]

    @pytest.mark.asyncio
    async def test_tool_call_parts_are_not_grouped(self):
        """Each call carries its own tool_call_id, so there is nothing to group — and grouping them
        would merge two distinct calls into one."""
        events, _ = await _collect(
            PydanticAIRunner(),
            [
                _tool_start(index=0, tool_call_id="t1"),
                PartEndEvent(index=0, part=ToolCallPart(tool_name="lookup", args=None, tool_call_id="t1"), next_part_kind="tool-call"),
                _tool_start(index=1, tool_call_id="t2"),
                _tool_end(index=1, tool_call_id="t2"),
            ],
        )
        assert _shape(events) == ["tool_call_start", "tool_call_end", "tool_call_start", "tool_call_end"]
        assert [e.tool_call_id for e in events] == ["t1", "t1", "t2", "t2"]


class TestPydanticAISessionSerialization:
    """
    Serialization round-trip that has no analog in the sibling adapters: their session state is
    plain dicts/strings, but PydanticAISession holds Pydantic AI message history. It is stored in
    the jsonable form (to_jsonable_python) precisely so a BinarySerde pickle survives Pydantic AI's
    fast release cadence — this test guards that the history survives a pickle round-trip intact.
    """

    @staticmethod
    def _real_history() -> list:
        """Produce a non-trivial history of real ModelRequest/ModelResponse instances via TestModel."""

        async def go() -> list:
            agent = Agent(model=TestModel(), name="serde")
            r1 = await agent.run("hello")
            r2 = await agent.run("and again", message_history=r1.all_messages())
            return r2.all_messages()

        return asyncio.run(go())

    def test_session_survives_binaryserde_roundtrip(self):
        messages = self._real_history()
        jsonable = to_jsonable_python(messages)
        assert len(messages) >= 2 and all(isinstance(m, dict) for m in jsonable)

        fw_session = PydanticAISession()
        fw_session.messages = jsonable

        restored: PydanticAISession = BinarySerde.loads(BinarySerde.dumps(fw_session))

        assert isinstance(restored, PydanticAISession)
        assert restored.messages == jsonable
        # The jsonable form reconstructs into real Pydantic AI messages identically.
        reconstructed = ModelMessagesTypeAdapter.validate_python(restored.messages)
        assert len(reconstructed) == len(messages)
        assert to_jsonable_python(reconstructed) == jsonable

    def test_session_nested_in_full_session_roundtrip(self):
        """The stores pickle the whole Session; the PydanticAISession under FRAMEWORK survives it."""
        jsonable = to_jsonable_python(self._real_history())
        session = Session("serde-session")
        fw_session = PydanticAISession()
        fw_session.messages = jsonable
        session.set(FRAMEWORK, fw_session)

        restored_session: Session = BinarySerde.loads(BinarySerde.dumps(session))
        restored_fw = restored_session.get(FRAMEWORK)

        assert isinstance(restored_fw, PydanticAISession)
        assert restored_fw.messages == jsonable


class TestPydanticAIMultimodalWiring:
    """
    Guards design.md's explicit requirement: missing override_system_prompt/attach_tool would make
    multimodal support silently degrade rather than error. With multimodal enabled, both wiring
    points must fire during PydanticAIAgent.__init__ — this test fails loudly if either breaks,
    instead of passing vacuously.
    """

    def test_multimodal_wiring_fires_on_init(self, monkeypatch):
        # Enable multimodal for this test only (monkeypatch restores afterwards).
        monkeypatch.setattr(AKConfig.get().multimodal, "enabled", True)

        # With multimodal on, the system-tool prompt suffix is non-empty — so override_system_prompt
        # has real content to register.
        suffix = SystemToolFactory.get_system_prompt_suffix()
        assert suffix

        native = Agent(model=TestModel(), name="mm", description="multimodal agent")

        # Spy on instructions() — Pydantic AI's instructions have no public read-back, so we assert
        # override_system_prompt fired by observing the decorator registration call itself.
        with mock.patch.object(native, "instructions", wraps=native.instructions) as instructions_spy:
            PydanticAIAgent("mm", PydanticAIRunner(), native)

        # override_system_prompt() invoked the instructions decorator during __init__.
        assert instructions_spy.called

        # attach_tool() registered the multimodal analyze-attachments system tool on the toolset.
        function_toolset = next(ts for ts in native.toolsets if isinstance(ts, FunctionToolset))
        assert any("analyze" in name for name in function_toolset.tools)


class TestPydanticAIAgentDescription:
    """get_description() returns description= when set, else falls back to string instructions."""

    def test_description_returned_when_set(self):
        native = Agent(model=TestModel(), name="d", description="a described agent", instructions="ignored")
        assert PydanticAIAgent("d", PydanticAIRunner(), native).get_description() == "a described agent"

    def test_falls_back_to_instructions_when_description_unset(self):
        native = Agent(model=TestModel(), name="i", instructions="you do math")
        assert PydanticAIAgent("i", PydanticAIRunner(), native).get_description() == "you do math"

    def test_falls_back_to_a_static_instruction_part(self):
        from pydantic_ai.messages import InstructionPart

        native = Agent(model=TestModel(), name="i", instructions=["you do math", InstructionPart(content="show steps")])
        assert PydanticAIAgent("i", PydanticAIRunner(), native).get_description() == "you do math show steps"

    def test_skips_dynamic_and_function_instructions(self):
        from pydantic_ai.messages import InstructionPart

        native = Agent(
            model=TestModel(),
            name="i",
            instructions=["you do math", InstructionPart(content="per run", dynamic=True), lambda: "from a function"],
        )
        assert PydanticAIAgent("i", PydanticAIRunner(), native).get_description() == "you do math"

    def test_empty_when_neither_set(self):
        native = Agent(model=TestModel(), name="n")
        assert PydanticAIAgent("n", PydanticAIRunner(), native).get_description() == ""


def _capturing_stream_agent(captured: dict):
    """A mock agent whose run_stream_events records its keywords and yields only the terminal result event."""
    mock_agent = _bare_agent()

    @asynccontextmanager
    async def run_stream_events(content, **kwargs):
        captured.clear()
        captured.update(kwargs)

        async def stream():
            result = MagicMock()
            result.all_messages = MagicMock(return_value=[])
            yield AgentRunResultEvent(result=result)

        yield stream()

    mock_agent.agent = MagicMock()
    mock_agent.agent.run_stream_events = run_stream_events
    return mock_agent


class TestPydanticAIRunOptions:
    """Declared run options reach agent.run; stream drops event_stream_handler with one warning (spec #754)."""

    def test_reserved_keys(self):
        assert set(PydanticAIAgent.RESERVED_RUN_OPTIONS) == {"user_prompt", "message_history", "deps", "deferred_tool_results"}

    @pytest.mark.asyncio
    async def test_options_are_forwarded_to_run_beside_the_ak_owned_keys(self):
        runner = PydanticAIRunner()
        usage_limits, handler = object(), object()
        mock_agent = _mock_agent("ok")
        mock_agent.run_options = {"usage_limits": usage_limits, "event_stream_handler": handler}

        await runner.run(mock_agent, Session("s"), [AgentRequestText(prompt="hi")])

        kwargs = mock_agent.agent.run.call_args.kwargs
        assert kwargs["usage_limits"] is usage_limits
        assert kwargs["event_stream_handler"] is handler
        assert set(kwargs) == {"usage_limits", "event_stream_handler", "message_history", "deps"}

    @pytest.mark.asyncio
    async def test_stream_drops_the_handler_with_one_warning_and_keeps_the_declared_dict(self, caplog):
        runner = PydanticAIRunner()
        usage_limits, handler = object(), object()
        captured: dict = {}
        mock_agent = _capturing_stream_agent(captured)
        mock_agent.run_options = {"usage_limits": usage_limits, "event_stream_handler": handler}

        with caplog.at_level(logging.WARNING, logger="ak.pydanticai.runner"):
            _ = [e async for e in runner.stream(mock_agent, Session("s"), [AgentRequestText(prompt="hi")])]
            first = dict(captured)
            _ = [e async for e in runner.stream(mock_agent, Session("t"), [AgentRequestText(prompt="hi")])]

        assert first["usage_limits"] is usage_limits
        assert "event_stream_handler" not in first
        assert set(first) == {"usage_limits", "message_history", "deps"}
        assert mock_agent.run_options["event_stream_handler"] is handler
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "event_stream_handler" in r.getMessage()]
        assert len(warnings) == 1

    @pytest.mark.asyncio
    async def test_run_uses_the_resolved_options_and_resolves_once_per_run(self):
        runner = PydanticAIRunner()
        session = Session("s")
        requests = [AgentRequestText(prompt="hi")]
        static_limits, run_limits = object(), object()
        mock_agent = _mock_agent("ok")
        mock_agent.run_options = {"usage_limits": static_limits}
        mock_agent.resolve_run_options = AsyncMock(return_value={"usage_limits": run_limits})  # the factory-merged mapping

        await runner.run(mock_agent, session, requests)

        mock_agent.resolve_run_options.assert_awaited_once_with(session, requests)
        kwargs = mock_agent.agent.run.call_args.kwargs
        assert kwargs["usage_limits"] is run_limits
        assert set(kwargs) == {"usage_limits", "message_history", "deps"}

    @pytest.mark.asyncio
    async def test_stream_filters_the_resolved_options_and_resolves_once_per_stream(self, caplog):
        runner = PydanticAIRunner()
        session = Session("s")
        requests = [AgentRequestText(prompt="hi")]
        run_limits, handler = object(), object()
        captured: dict = {}
        mock_agent = _capturing_stream_agent(captured)
        mock_agent.run_options = {}
        mock_agent.resolve_run_options = AsyncMock(return_value={"usage_limits": run_limits, "event_stream_handler": handler})

        with caplog.at_level(logging.WARNING, logger="ak.pydanticai.runner"):
            _ = [e async for e in runner.stream(mock_agent, session, requests)]

        mock_agent.resolve_run_options.assert_awaited_once_with(session, requests)
        assert captured["usage_limits"] is run_limits
        assert "event_stream_handler" not in captured
        assert set(captured) == {"usage_limits", "message_history", "deps"}
        assert len([r for r in caplog.records if r.levelno == logging.WARNING and "event_stream_handler" in r.getMessage()]) == 1

    def test_stream_run_options_takes_a_mapping_and_returns_a_filtered_copy(self):
        runner = PydanticAIRunner()
        handler = object()
        options = {"usage_limits": 1, "event_stream_handler": handler}

        filtered = runner._stream_run_options(options)

        assert filtered == {"usage_limits": 1}
        assert options == {"usage_limits": 1, "event_stream_handler": handler}  # the input mapping is untouched

    @pytest.mark.asyncio
    async def test_a_request_without_content_returns_before_resolving_in_both_modes(self):
        runner = PydanticAIRunner()
        mock_agent = _mock_agent("ok")

        reply = await runner.run(mock_agent, Session("s"), [])
        _ = [e async for e in runner.stream(mock_agent, Session("s"), [])]

        assert "No valid content" in reply.response
        mock_agent.resolve_run_options.assert_not_awaited()

    def test_reserved_keys_are_rejected_at_declaration_through_the_module(self):
        native = Agent(TestModel(), name="reserved-keys-agent")

        with Runtime(SessionStoreBuilder.build()):
            module = PydanticAIModule([native])

            for key in ("user_prompt", "message_history", "deps", "deferred_tool_results"):
                with pytest.raises(ValueError) as exc:
                    module.run_options(native, **{key: object()})
                assert f"'{key}'" in str(exc.value)
                assert "'pydanticai'" in str(exc.value)

            module.run_options(native, retries=2)
            assert module.get_agent("reserved-keys-agent").run_options == {"retries": 2}


class _Gated:
    """
    A real agent whose tools defer or need approval, driven by `FunctionModel` so no model is called.

    Built rather than mocked because the assertion that matters is what the **model receives** as a
    tool's return value, and a mock can only prove the adapter passed along what the test gave it.
    """

    def __init__(self, *, approvals=False, calls=True, repeat=False):
        from pydantic_ai import DeferredToolRequests
        from pydantic_ai.exceptions import ApprovalRequired, CallDeferred
        from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
        from pydantic_ai.models.function import FunctionModel

        self.returns: list[tuple[str, object]] = []
        self.prompts: list[str] = []
        self._rounds = 0

        def model_fn(messages, info):
            done = [p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
            self.returns = [(p.tool_name, p.content) for p in done]
            raw = [p.content for m in messages for p in m.parts if getattr(p, "part_kind", "") == "user-prompt"]
            self.prompts = [t for c in raw for t in (c if isinstance(c, list) else [c])]
            self._rounds += 1
            if not done or (repeat and self._rounds == 2):
                parts = []
                if calls:
                    parts.append(ToolCallPart("ask_size", {"q": "size?"}, tool_call_id=f"c{self._rounds}"))
                if approvals:
                    parts.append(ToolCallPart("refund", {"amount": 100}, tool_call_id=f"a{self._rounds}"))
                return ModelResponse(parts=parts)
            return ModelResponse(parts=[TextPart("all done")])

        agent = Agent(FunctionModel(model_fn), output_type=[str, DeferredToolRequests])

        @agent.tool(name="ask_size")
        def _ask(ctx: RunContext, q: str) -> str:
            raise CallDeferred

        @agent.tool(name="refund", requires_approval=True)
        def _refund(ctx: RunContext, amount: int) -> str:
            return f"refunded {amount}"

        self.agent = PydanticAIAgent(name="gated", runner=PydanticAIRunner(), agent=agent)


def _resume_requests(*decisions, prompt=None):
    requests = [AgentRequestText(prompt=prompt)] if prompt else []
    return requests + [AgentResumeRequestAny(decisions=list(decisions))], list(decisions)


class TestPydanticAIPauseDetection:
    def test_the_runner_declares_the_capability(self):
        assert PydanticAIRunner().supports_pause is True

    @pytest.mark.asyncio
    async def test_a_deferred_call_returns_a_paused_reply(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()

        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        assert isinstance(reply, AgentPausedReplyAny)
        assert reply.interruptions[0].kind == "input_required"
        assert reply.interruptions[0].tool_name == "ask_size"
        assert reply.answer_together is True, "_reject_partial refuses a resume that leaves one unanswered; a surface has to know"

    @pytest.mark.asyncio
    async def test_an_approval_and_a_deferred_call_get_different_kinds(self):
        """ "May I?" and "what is it?" are different questions; one kind would lose that."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(approvals=True)

        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        kinds = {i.tool_name: i.kind for i in reply.interruptions}
        assert kinds == {"ask_size": "input_required", "refund": "tool_call"}

    @pytest.mark.asyncio
    async def test_the_user_no_longer_receives_a_dataclass_repr(self):
        """The bug this detection fixes: DeferredToolRequests is a dataclass, so from_output
        returned None and the adapter fell through to str(result.output)."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()

        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        assert not isinstance(reply, AgentReplyText)
        assert "DeferredToolRequests(" not in str(reply.content)

    @pytest.mark.asyncio
    async def test_the_arguments_ride_along(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()

        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        assert reply.interruptions[0].arguments == '{"q": "size?"}'

    @pytest.mark.asyncio
    async def test_the_record_carries_its_own_history_and_survives_a_pickle(self):
        import pickle

        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        record = PausedRunState.get(pickle.loads(pickle.dumps(session)), reply.run_id)

        assert record is not None
        assert record.payload["messages"]

    @pytest.mark.asyncio
    async def test_it_replaces_only_its_own_framework_s_pause(self):
        """A session shared with another framework's agent keeps that agent's pause."""
        from agentkernel.core.event import PausedInterruption

        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        foreign = PausedRunState.add(
            session,
            agent="support",
            runner="openai",
            interruptions=[PausedInterruption(id="openai-1", kind="tool_call", tool_name="issue_refund")],
        )

        await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        assert foreign.id in [r.id for r in PausedRunState.list(session)]
        assert [r.runner for r in PausedRunState.list(session) if r.id != foreign.id] == ["pydanticai"]


class TestPydanticAIResume:
    @pytest.mark.asyncio
    async def test_the_chosen_value_is_what_the_model_receives(self):
        """The assertion the spec asks for: not that the run completed, but what reached the model."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))

        reply = await runner.resume(g.agent, session, requests, decisions, record)

        assert reply.response == "all done"
        assert g.returns == [("ask_size", "large")]

    @pytest.mark.asyncio
    async def test_a_list_reaches_the_model_as_a_list(self):
        """Why the payload type had to widen past dict: the value is passed through untouched."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload=["damaged", "wrong_item"]))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert g.returns == [("ask_size", ["damaged", "wrong_item"])]

    @pytest.mark.asyncio
    async def test_free_text_is_used_when_there_is_no_payload(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, message="medium"))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert g.returns == [("ask_size", "medium")]

    @pytest.mark.asyncio
    async def test_the_resume_clears_its_record(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert PausedRunState.list(session) == []

    @pytest.mark.asyncio
    async def test_a_prompt_alongside_a_decision_is_native_here(self):
        """Supplying the results is what lifts the framework's own guard against a new prompt."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"), prompt="and the weather?")

        reply = await runner.resume(g.agent, session, requests, decisions, record)

        assert reply.response == "all done"
        assert "and the weather?" in g.prompts


class TestPydanticAIResumeEnvelope:
    """A resumed turn is not a second-class one: same context, same options as an ordinary run."""

    @pytest.mark.asyncio
    async def test_framework_context_survives_a_resume(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        session.set_framework_context({"user_id": "42"})
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert session.get_framework_context() == {"user_id": "42"}

    @pytest.mark.asyncio
    async def test_a_declared_run_option_reaches_the_resumed_call(self):
        """`deferred_tool_results` is the other half: an AK-owned key is still written last."""
        from pydantic_ai.usage import UsageLimits

        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))
        limits = UsageLimits(request_limit=10)
        g.agent.run_options["usage_limits"] = limits
        captured = {}

        original = g.agent.agent.run

        async def _capture(*args, **kwargs):
            captured.update(kwargs)
            return await original(*args, **kwargs)

        g.agent.agent.run = _capture
        await runner.resume(g.agent, session, requests, decisions, record)

        assert captured["usage_limits"] is limits
        assert captured["deferred_tool_results"] is not None

    @pytest.mark.asyncio
    async def test_a_tool_on_the_resumed_turn_sees_the_resume_request(self):
        from agentkernel.core import ToolContext as TC

        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))
        seen = {}

        original = g.agent.agent.run

        async def _capture(*args, **kwargs):
            seen["requests"] = TC.get().requests
            return await original(*args, **kwargs)

        g.agent.agent.run = _capture
        await runner.resume(g.agent, session, requests, decisions, record)

        assert any(isinstance(r, AgentResumeRequestAny) for r in seen["requests"])


class TestPydanticAIApprovals:
    @pytest.mark.parametrize("message", [None, "not during business hours"])
    def test_a_denial_never_reaches_the_model_as_a_bare_result(self, message):
        """``ToolDenied.message`` is what the model sees, so it has to say the call was refused."""
        denied = PydanticAIRunner()._approval(ResumeDecision(id="call-1", status="denied", message=message))

        assert denied.message != message, "the human's words must not stand in for the call's output"
        assert "refused" in denied.message
        if message:
            assert message in denied.message

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status,expected", [("approved", "refunded 100"), ("denied", None), ("cancelled", None)])
    async def test_the_three_verbs_render_onto_the_approval_channel(self, status, expected):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(calls=False, approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="refund it")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, status=status, message="too much"))

        await runner.resume(g.agent, session, requests, decisions, record)

        returned = dict(g.returns).get("refund")
        if expected:
            assert returned == expected
        else:
            assert returned != "refunded 100"

    @pytest.mark.asyncio
    async def test_cancelled_does_not_read_as_a_refusal(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(calls=False, approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="refund it")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, status="cancelled"))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert "not a refusal" in str(dict(g.returns).get("refund"))

    @pytest.mark.asyncio
    async def test_an_object_payload_overrides_the_tool_arguments(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(calls=False, approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="refund it")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, status="approved", payload={"amount": 25}))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert dict(g.returns).get("refund") == "refunded 25"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", ["large", ["red", "blue"], 3], ids=["string", "list", "number"])
    async def test_any_other_payload_shape_is_refused_rather_than_dropped(self, payload):
        """It would otherwise become override_args, which must be an object, and vanish silently."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(calls=False, approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="refund it")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, status="approved", payload=payload))

        with pytest.raises(ValueError, match="only carry a JSON object"):
            await runner.resume(g.agent, session, requests, decisions, record)

    @pytest.mark.asyncio
    async def test_the_refusal_names_the_offending_decision(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(calls=False, approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="refund it")])
        record = PausedRunState.get(session, paused.run_id)
        offender = paused.interruptions[0].id
        requests, decisions = _resume_requests(ResumeDecision(id=offender, status="approved", payload="large"))

        with pytest.raises(ValueError, match=offender):
            await runner.resume(g.agent, session, requests, decisions, record)

    @pytest.mark.asyncio
    async def test_a_deferred_call_still_carries_any_shape(self):
        """The rejection is about override_args, so the other channel must be untouched."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload=["red", "blue"]))

        await runner.resume(g.agent, session, requests, decisions, record)

        assert dict(g.returns).get("ask_size") == ["red", "blue"]


class TestPydanticAIRejectsAPartialResume:
    """
    Raised above the `try`, which is what `pytest.raises` here is really asserting.

    The framework's own message names the expected and received ids — genuinely useful — and the
    adapter's `except Exception` would replace it with "Sorry, something went wrong".
    """

    @pytest.mark.asyncio
    async def test_leaving_one_unanswered_is_refused(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))

        with pytest.raises(ValueError, match="every deferred tool call resolved"):
            await runner.resume(g.agent, session, requests, decisions, record)

    @pytest.mark.asyncio
    async def test_the_record_is_left_intact_so_the_human_can_answer_again(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated(approvals=True)
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])
        record = PausedRunState.get(session, paused.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=paused.interruptions[0].id, payload="large"))

        with pytest.raises(ValueError):
            await runner.resume(g.agent, session, requests, decisions, record)

        assert PausedRunState.get(session, paused.run_id) is not None


def _streamable_gated(approvals=False):
    """A gated agent on TestModel, which supports streaming where FunctionModel needs a second hook."""
    from pydantic_ai import DeferredToolRequests
    from pydantic_ai.exceptions import CallDeferred
    from pydantic_ai.models.test import TestModel

    agent = Agent(TestModel(), output_type=[str, DeferredToolRequests])

    @agent.tool(name="ask_size")
    def _ask(ctx: RunContext, q: str) -> str:
        raise CallDeferred

    if approvals:

        @agent.tool(name="refund", requires_approval=True)
        def _refund(ctx: RunContext, amount: int) -> str:
            return f"refunded {amount}"

    return PydanticAIAgent(name="gated", runner=PydanticAIRunner(), agent=agent)


def _repeating_streamable_gated():
    """
    A streaming agent that defers again once the first deferral is answered.

    `TestModel` cannot be steered into a second deferral — a resumed run goes straight to output —
    so this one drives `FunctionModel`'s `stream_function`, which is the only way to reach the
    pause-again branch of `resume_stream`.
    """
    from pydantic_ai import DeferredToolRequests
    from pydantic_ai.exceptions import CallDeferred
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    rounds = {"n": 0}

    async def stream_fn(messages, info):
        rounds["n"] += 1
        answered = any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts)
        if not answered or rounds["n"] == 2:
            yield {0: DeltaToolCall(name="ask_size", json_args='{"q": "size?"}', tool_call_id=f"c{rounds['n']}")}
        else:
            yield "all done"

    agent = Agent(FunctionModel(stream_function=stream_fn), output_type=[str, DeferredToolRequests])

    @agent.tool(name="ask_size")
    def _ask(ctx: RunContext, q: str) -> str:
        raise CallDeferred

    return PydanticAIAgent(name="gated", runner=PydanticAIRunner(), agent=agent)


class TestPydanticAIStreamingPause:
    @pytest.mark.asyncio
    async def test_a_streamed_deferred_call_ends_with_run_paused(self):
        from agentkernel.core.event import RunPaused

        runner, session, agent = PydanticAIRunner(), Session("s"), _streamable_gated()

        events = [e async for e in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]

        assert isinstance(events[-1], RunPaused)
        assert events[-1].agent == "gated"
        assert events[-1].interruptions[0].tool_name == "ask_size"

    @pytest.mark.asyncio
    async def test_resume_stream_delivers_the_value_and_clears_the_record(self):
        from agentkernel.core.event import RunPaused

        runner, session, agent = PydanticAIRunner(), Session("s"), _streamable_gated()
        events = [e async for e in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]
        record = PausedRunState.get(session, events[-1].run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=events[-1].interruptions[0].id, payload="large"))

        resumed = [e async for e in runner.resume_stream(agent, session, requests, decisions, record)]

        assert not any(isinstance(e, RunPaused) for e in resumed)
        assert PausedRunState.list(session) == []

    @pytest.mark.asyncio
    async def test_a_streamed_resume_that_pauses_again_emits_a_fresh_run_paused(self):
        """Answer one question, get asked the next — the flow the feature exists for, streamed."""
        from agentkernel.core.event import RunPaused

        runner, session, agent = PydanticAIRunner(), Session("s"), _repeating_streamable_gated()
        events = [e async for e in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]
        first = events[-1]
        record = PausedRunState.get(session, first.run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=first.interruptions[0].id, payload="large"))

        resumed = [e async for e in runner.resume_stream(agent, session, requests, decisions, record)]

        again = resumed[-1]
        assert isinstance(again, RunPaused)
        assert again.run_id != first.run_id
        assert [i.id for i in again.interruptions] == ["c2"]
        assert [r.id for r in PausedRunState.list(session)] == [again.run_id]

    @pytest.mark.asyncio
    async def test_resume_stream_refuses_a_partial_resume_before_streaming(self):
        runner, session, agent = PydanticAIRunner(), Session("s"), _streamable_gated(approvals=True)
        events = [e async for e in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]
        record = PausedRunState.get(session, events[-1].run_id)
        requests, decisions = _resume_requests(ResumeDecision(id=record.interruptions[0].id, payload="large"))

        with pytest.raises(ValueError, match="every deferred tool call resolved"):
            _ = [e async for e in runner.resume_stream(agent, session, requests, decisions, record)]


class TestAnOrdinaryTurnWhileAPauseIsPending:
    """
    `design.md` pins a different reply per adapter here; this is Pydantic AI's.

    The framework refuses a new prompt while tool calls are unprocessed, so the turn fails either
    way. Raised above the `try` so it fails saying why, instead of "Sorry, something went wrong".
    """

    @pytest.mark.asyncio
    async def test_it_is_refused_with_a_message_that_names_the_waiting_run(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        with pytest.raises(ValueError, match=paused.run_id):
            await runner.run(g.agent, session, [AgentRequestText(prompt="something else")])

    @pytest.mark.asyncio
    async def test_the_message_points_at_the_resume_block(self):
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        with pytest.raises(ValueError, match="resume"):
            await runner.run(g.agent, session, [AgentRequestText(prompt="something else")])

    @pytest.mark.asyncio
    async def test_the_pause_survives_the_refusal(self):
        """Refusing the turn must not cost the human their pending decision."""
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        with pytest.raises(ValueError):
            await runner.run(g.agent, session, [AgentRequestText(prompt="something else")])

        assert PausedRunState.get(session, paused.run_id) is not None

    @pytest.mark.asyncio
    async def test_a_streamed_turn_is_refused_the_same_way(self):
        """The requirement does not distinguish the execution modes, and `stream()` reaches the same
        framework refusal — but as a raw `UserError` out of `Runtime.stream` unless it is caught here.

        `stream()` is a generator, so the guard fires on the first iteration rather than at the call.
        """
        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        paused = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        with pytest.raises(ValueError, match=paused.run_id):
            async for _ in runner.stream(g.agent, session, [AgentRequestText(prompt="something else")]):
                pass

        assert PausedRunState.get(session, paused.run_id) is not None

    @pytest.mark.asyncio
    async def test_another_framework_s_pause_does_not_block_this_one(self):
        """The guard is scoped to this runner, like the replacement rule it mirrors."""
        from agentkernel.core.event import PausedInterruption

        runner, session, g = PydanticAIRunner(), Session("s"), _Gated()
        PausedRunState.add(
            session,
            agent="support",
            runner="openai",
            interruptions=[PausedInterruption(id="openai-1", kind="tool_call", tool_name="issue_refund")],
        )

        reply = await runner.run(g.agent, session, [AgentRequestText(prompt="hi")])

        assert isinstance(reply, AgentPausedReplyAny)
