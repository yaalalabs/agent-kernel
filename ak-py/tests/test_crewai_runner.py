import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("crewai")

from crewai import Agent as CrewAgent
from crewai.types.streaming import StreamChunk, StreamChunkType, ToolCallChunk
from pydantic import BaseModel

from agentkernel.core import Session
from agentkernel.core.builder import SessionStoreBuilder
from agentkernel.core.event import MessageEnd, MessageStart, TextDelta, ToolCallArgs, ToolCallEnd, ToolCallStart
from agentkernel.core.model import AgentReplyAny, AgentReplyText, AgentRequestText
from agentkernel.core.runtime import Runtime
from agentkernel.framework.crewai.crewai import CrewAIAgent, CrewAIModule, CrewAIRunner

FRAMEWORK_CONTEXT = Session.Keys.FRAMEWORK_CONTEXT.value


class ResearchReport(BaseModel):
    topic: str
    score: int


def _crew_output(pydantic=None, json_dict=None, raw=""):
    output = MagicMock(spec=["pydantic", "json_dict", "raw"])
    output.pydantic = pydantic
    output.json_dict = json_dict
    output.raw = raw
    return output


def _mock_agent(output_pydantic=None, output_json=None):
    agent = MagicMock(spec=["agent", "crew", "name", "output_pydantic", "output_json", "run_options", "resolve_run_options"])
    agent.name = "Researcher"
    agent.agent = MagicMock()
    agent.crew = [agent.agent]
    agent.run_options = {}
    agent.resolve_run_options = AsyncMock(side_effect=lambda session, requests: dict(agent.run_options))
    agent.output_pydantic = output_pydantic
    agent.output_json = output_json
    return agent


def _patches(runner, crew_output):
    crew = MagicMock()
    crew.kickoff_async = AsyncMock(return_value=crew_output)
    return (
        patch.object(runner, "_memory", return_value=None),
        patch("agentkernel.framework.crewai.crewai.Task"),
        patch("agentkernel.framework.crewai.crewai.Crew", return_value=crew),
    )


def _mock_crew(reply_text: str = "answer"):
    """Returns a Crew class mock whose instances reply with the given text."""
    crew_instance = MagicMock()
    result = MagicMock()
    result.raw = reply_text
    crew_instance.kickoff_async = AsyncMock(return_value=result)
    crew_cls = MagicMock(return_value=crew_instance)
    return crew_cls


class TestCrewAIRunnerStructuredOutput:
    """Test structured output detection on the CrewOutput"""

    @pytest.mark.asyncio
    async def test_pydantic_output_returns_agent_reply_any(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="research AI")]
        agent = _mock_agent(output_pydantic=ResearchReport)
        output = _crew_output(pydantic=ResearchReport(topic="AI", score=9), raw='{"topic": "AI", "score": 9}')

        memory_patch, task_patch, crew_patch = _patches(runner, output)
        with memory_patch, task_patch, crew_patch:
            reply = await runner.run(agent, session, requests)

        assert isinstance(reply, AgentReplyAny)
        assert reply.content == {"topic": "AI", "score": 9}
        assert reply.prompt == "research AI"

    @pytest.mark.asyncio
    async def test_json_dict_output_returns_agent_reply_any(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="research AI")]
        agent = _mock_agent(output_json=ResearchReport)
        output = _crew_output(json_dict={"topic": "AI", "score": 7}, raw='{"topic": "AI", "score": 7}')

        memory_patch, task_patch, crew_patch = _patches(runner, output)
        with memory_patch, task_patch, crew_patch:
            reply = await runner.run(agent, session, requests)

        assert isinstance(reply, AgentReplyAny)
        assert reply.content == {"topic": "AI", "score": 7}

    @pytest.mark.asyncio
    async def test_structured_output_is_added_to_transcript(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="research AI")]
        agent = _mock_agent(output_pydantic=ResearchReport)
        output = _crew_output(pydantic=ResearchReport(topic="AI", score=9), raw='{"topic": "AI", "score": 9}')

        memory_patch, task_patch, crew_patch = _patches(runner, output)
        with memory_patch, task_patch, crew_patch:
            reply = await runner.run(agent, session, requests)

        # The structured exchange must survive into the next turn's context
        transcript = session.get(CrewAIRunner.TRANSCRIPT_KEY)
        assert transcript == ["User: research AI", f"Assistant: {str(reply)}"]

    @pytest.mark.asyncio
    async def test_raw_only_output_returns_text(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="say hi")]
        agent = _mock_agent()
        output = _crew_output(raw="Hi there!")

        memory_patch, task_patch, crew_patch = _patches(runner, output)
        with memory_patch, task_patch, crew_patch:
            reply = await runner.run(agent, session, requests)

        assert isinstance(reply, AgentReplyText)
        assert reply.response == "Hi there!"

    @pytest.mark.asyncio
    async def test_output_config_forwarded_to_task(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        requests = [AgentRequestText(prompt="research AI")]
        agent = _mock_agent(output_pydantic=ResearchReport)
        output = _crew_output(raw="ok")

        memory_patch, task_patch, crew_patch = _patches(runner, output)
        with memory_patch, task_patch as mock_task, crew_patch:
            await runner.run(agent, session, requests)

        _, kwargs = mock_task.call_args
        assert kwargs["output_pydantic"] is ResearchReport
        assert kwargs["output_json"] is None


class TestCrewAIModuleStructuredOutputConfig:
    """Test structured output schemas passed via the CrewAIModule constructor"""

    def _crew_agent(self, role="Researcher"):
        return CrewAgent(role=role, goal="Research topics", backstory="A researcher", verbose=False)

    def test_output_pydantic_forwarded_to_wrapped_agent(self):
        with Runtime(SessionStoreBuilder.build()):
            module = CrewAIModule([self._crew_agent()], output_pydantic={"Researcher": ResearchReport})
            wrapped = module.get_agent("Researcher")
            assert wrapped.output_pydantic is ResearchReport
            assert wrapped.output_json is None

    def test_output_json_forwarded_to_wrapped_agent(self):
        with Runtime(SessionStoreBuilder.build()):
            module = CrewAIModule([self._crew_agent()], output_json={"Researcher": ResearchReport})
            wrapped = module.get_agent("Researcher")
            assert wrapped.output_json is ResearchReport
            assert wrapped.output_pydantic is None

    def test_unmapped_agent_has_no_structured_output(self):
        with Runtime(SessionStoreBuilder.build()):
            agents = [self._crew_agent("Researcher"), self._crew_agent("Writer")]
            module = CrewAIModule(agents, output_pydantic={"Researcher": ResearchReport})
            assert module.get_agent("Researcher").output_pydantic is ResearchReport
            assert module.get_agent("Writer").output_pydantic is None
            assert module.get_agent("Writer").output_json is None

    def test_schemas_survive_reload(self):
        with Runtime(SessionStoreBuilder.build()):
            agent = self._crew_agent()
            module = CrewAIModule([agent], output_pydantic={"Researcher": ResearchReport})
            module.load([agent])
            assert module.get_agent("Researcher").output_pydantic is ResearchReport

    def test_property_setter_still_works(self):
        with Runtime(SessionStoreBuilder.build()):
            module = CrewAIModule([self._crew_agent()])
            wrapped = module.get_agent("Researcher")
            assert wrapped.output_pydantic is None
            wrapped.output_pydantic = ResearchReport
            assert wrapped.output_pydantic is ResearchReport


class TestDescribe:

    def test_without_transcript_returns_prompt(self):
        assert CrewAIRunner._describe("hello", None) == "hello"
        assert CrewAIRunner._describe("hello", []) == "hello"

    def test_with_transcript_prepends_history(self):
        description = CrewAIRunner._describe("Which countries hosted it?", ["User: Who won?", "Assistant: Sri Lanka"])
        assert "Previous conversation:" in description
        assert "User: Who won?" in description
        assert "Assistant: Sri Lanka" in description
        assert description.endswith("Current request:\nWhich countries hosted it?")


class TestTranscript:

    def test_none_session_returns_none(self):
        assert CrewAIRunner()._transcript(None) is None

    def test_creates_and_reuses_transcript(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        transcript = runner._transcript(session)
        assert transcript == []
        transcript.append("User: hi")
        assert runner._transcript(session) is transcript


class TestCrewAIRunnerFrameworkContext:
    """CrewAI declines per-run caller context: warn once, never inject, never write back."""

    @pytest.mark.asyncio
    async def test_non_empty_context_warns_once_and_is_preserved(self, caplog):
        runner = CrewAIRunner()
        session = Session("test-session")
        session.set(FRAMEWORK_CONTEXT, {"user_id": "42"})
        mock_agent = _mock_agent()

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew("ok")) as crew_cls,
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=None),
            caplog.at_level(logging.WARNING, logger="ak.crewai.runner"),
        ):
            await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        warnings = [record for record in caplog.records if "framework_context" in record.getMessage()]
        assert len(warnings) == 1
        crew_cls.return_value.kickoff_async.assert_awaited_once_with(inputs={})
        # The stored key is left untouched: no injection, no write-back.
        assert session.get(FRAMEWORK_CONTEXT) == {"user_id": "42"}

    @pytest.mark.asyncio
    async def test_warning_is_not_repeated_on_later_runs(self, caplog):
        """The condition holds on every turn of a seeded session — warn once per runner, not per turn."""
        runner = CrewAIRunner()
        session = Session("test-session")
        session.set(FRAMEWORK_CONTEXT, {"user_id": "42"})
        mock_agent = _mock_agent()

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew("ok")),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=None),
            caplog.at_level(logging.WARNING, logger="ak.crewai.runner"),
        ):
            await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])
            await runner.run(mock_agent, session, [AgentRequestText(prompt="again")])
            await runner.run(mock_agent, session, [AgentRequestText(prompt="and again")])

        warnings = [record for record in caplog.records if "framework_context" in record.getMessage()]
        assert len(warnings) == 1

    @pytest.mark.asyncio
    async def test_empty_context_logs_nothing_and_is_preserved(self, caplog):
        runner = CrewAIRunner()
        session = Session("test-session")
        session.set(FRAMEWORK_CONTEXT, {})
        mock_agent = _mock_agent()

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew("ok")),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=None),
            caplog.at_level(logging.WARNING, logger="ak.crewai.runner"),
        ):
            await runner.run(mock_agent, session, [AgentRequestText(prompt="hi")])

        warnings = [record for record in caplog.records if "framework_context" in record.getMessage()]
        assert warnings == []
        assert session.get(FRAMEWORK_CONTEXT) == {}


class TestCrewAIRunnerRun:

    @pytest.mark.asyncio
    async def test_follow_up_prompt_includes_previous_conversation(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        mock_agent = _mock_agent()

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew("Sri Lanka")) as crew_cls,
            patch("agentkernel.framework.crewai.crewai.Task") as task_cls,
            patch.object(runner, "_memory", return_value=None),
        ):
            reply = await runner.run(mock_agent, session, [AgentRequestText(prompt="Who won the 1996 cricket world cup?")])
            assert isinstance(reply, AgentReplyText)
            assert reply.response == "Sri Lanka"
            # First turn has no history
            assert task_cls.call_args.kwargs["description"] == "Who won the 1996 cricket world cup?"

            crew_cls.return_value.kickoff_async.return_value.raw = "Arjuna Ranatunga"
            reply = await runner.run(mock_agent, session, [AgentRequestText(prompt="Who captained that team? Answer with only the captain's name.")])
            assert reply.response == "Arjuna Ranatunga"

            description = task_cls.call_args.kwargs["description"]
            assert "User: Who won the 1996 cricket world cup?" in description
            assert "Assistant: Sri Lanka" in description
            assert description.endswith("Current request:\nWho captained that team? Answer with only the captain's name.")

    @pytest.mark.asyncio
    async def test_transcript_is_capped(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        mock_agent = _mock_agent()

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew()),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=None),
        ):
            for i in range(CrewAIRunner.TRANSCRIPT_MAX_LINES):
                await runner.run(mock_agent, session, [AgentRequestText(prompt=f"question {i}")])

        transcript = session.get(CrewAIRunner.TRANSCRIPT_KEY)
        assert len(transcript) == CrewAIRunner.TRANSCRIPT_MAX_LINES
        # Oldest lines are dropped, most recent turn is kept
        assert transcript[-2] == f"User: question {CrewAIRunner.TRANSCRIPT_MAX_LINES - 1}"

    @pytest.mark.asyncio
    async def test_memory_failure_does_not_fail_run(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        mock_agent = _mock_agent()

        memory = MagicMock()
        memory.remember.side_effect = RuntimeError("Memory requires an embedder")

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", _mock_crew("still works")) as crew_cls,
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=memory),
        ):
            reply = await runner.run(mock_agent, session, [AgentRequestText(prompt="hello")])

        assert reply.response == "still works"
        # Broken memory is not handed to the crew
        assert crew_cls.call_args.kwargs["memory"] is None

    @pytest.mark.asyncio
    async def test_error_reply_is_not_added_to_transcript(self):
        runner = CrewAIRunner()
        session = Session("test-session")
        mock_agent = _mock_agent()

        crew_cls = _mock_crew()
        crew_cls.return_value.kickoff_async.side_effect = RuntimeError("boom")

        with (
            patch("agentkernel.framework.crewai.crewai.Crew", crew_cls),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch.object(runner, "_memory", return_value=None),
        ):
            await runner.run(mock_agent, session, [AgentRequestText(prompt="hello")])

        assert session.get(CrewAIRunner.TRANSCRIPT_KEY) == []


class TestCrewAIRunOptions:
    """Declared run options reach the per-run Crew(...) constructor; agents/tasks/memory stay AK-owned (spec #754)."""

    def test_reserved_keys(self):
        assert set(CrewAIAgent.RESERVED_RUN_OPTIONS) == {"agents", "tasks", "memory", "stream"}

    @pytest.mark.asyncio
    async def test_options_reach_crew_and_verbose_is_overridable(self):
        runner = CrewAIRunner()
        agent = _mock_agent()
        callback = object()
        agent.run_options = {"step_callback": callback, "verbose": True, "max_rpm": 30, "agents": "bypassed"}

        memory_patch, task_patch, crew_patch = _patches(runner, _crew_output(raw="answer"))
        with memory_patch, task_patch, crew_patch as crew_cls:
            await runner.run(agent, Session("s"), [AgentRequestText(prompt="research AI")])

        kwargs = crew_cls.call_args.kwargs
        assert kwargs["step_callback"] is callback
        assert kwargs["verbose"] is True
        assert kwargs["max_rpm"] == 30
        assert kwargs["agents"] == agent.crew  # the bypassed 'agents' value is overwritten, not honoured
        assert kwargs["memory"] is None
        assert "tasks" in kwargs

    @pytest.mark.asyncio
    async def test_empty_options_reproduce_todays_crew_kwargs(self):
        runner = CrewAIRunner()
        agent = _mock_agent()

        memory_patch, task_patch, crew_patch = _patches(runner, _crew_output(raw="answer"))
        with memory_patch, task_patch, crew_patch as crew_cls:
            await runner.run(agent, Session("s"), [AgentRequestText(prompt="research AI")])

        kwargs = crew_cls.call_args.kwargs
        assert set(kwargs) == {"agents", "tasks", "verbose", "memory", "stream"}
        assert kwargs["verbose"] is False

    @pytest.mark.asyncio
    async def test_run_uses_the_resolved_options_and_resolves_once_per_run(self):
        runner = CrewAIRunner()
        session = Session("s")
        requests = [AgentRequestText(prompt="research AI")]
        agent = _mock_agent()
        agent.run_options = {"max_rpm": 30}
        agent.resolve_run_options = AsyncMock(return_value={"max_rpm": 5, "verbose": True})  # the factory-merged mapping

        memory_patch, task_patch, crew_patch = _patches(runner, _crew_output(raw="answer"))
        with memory_patch, task_patch, crew_patch as crew_cls:
            await runner.run(agent, session, requests)

        agent.resolve_run_options.assert_awaited_once_with(session, requests)
        kwargs = crew_cls.call_args.kwargs
        assert kwargs["max_rpm"] == 5
        assert kwargs["verbose"] is True
        assert kwargs["agents"] == agent.crew
        assert set(kwargs) == {"agents", "tasks", "verbose", "memory", "max_rpm", "stream"}

    @pytest.mark.asyncio
    async def test_a_rejected_request_returns_before_resolving(self):
        runner = CrewAIRunner()
        agent = _mock_agent()

        reply = await runner.run(agent, Session("s"), [AgentRequestText(prompt="   ")])

        assert "No valid text prompt" in reply.response
        agent.resolve_run_options.assert_not_awaited()

    def test_module_resolves_the_agent_by_role_and_rejects_reserved_keys(self):
        native = CrewAgent(role="Researcher", goal="Research topics", backstory="A researcher", verbose=False)

        with Runtime(SessionStoreBuilder.build()):
            module = CrewAIModule([native])

            with pytest.raises(ValueError) as exc:
                module.run_options(native, tasks=[])
            assert "'tasks'" in str(exc.value)
            assert "'crewai'" in str(exc.value)

            module.run_options(native, max_rpm=30)
            assert module.get_agent("Researcher").run_options == {"max_rpm": 30}

            hook = object()
            module.pre_hook(native, [hook]).post_hook(native, [hook])  # resolved by role through the base class
            assert module.get_agent("Researcher").pre_hooks == [hook]
            assert module.get_agent("Researcher").post_hooks == [hook]


class TestCrewAIRunnerCannotPause:
    """
    The docs tell users this framework cannot pause; that claim is only true if the runner says so.

    It declares nothing — `supports_pause` is inherited `False` — which is the point: a framework
    without a durable, programmatic pause needs no declaration, and `resume` keeps its raising
    default rather than pretending.
    """

    def test_supports_pause_is_false(self):
        assert CrewAIRunner().supports_pause is False

    def test_it_declares_nothing_itself(self):
        """Inherited, not overridden: adding `supports_pause = False` here would be noise."""
        assert "supports_pause" not in CrewAIRunner.__dict__

    @pytest.mark.asyncio
    async def test_resume_raises_and_names_the_runner(self):
        runner = CrewAIRunner()
        with pytest.raises(NotImplementedError, match=runner.name):
            await runner.resume(None, Session("s"), [], [], None)

    @pytest.mark.asyncio
    async def test_resume_stream_raises_and_names_the_runner(self):
        runner = CrewAIRunner()
        with pytest.raises(NotImplementedError, match=runner.name):
            async for _ in runner.resume_stream(None, Session("s"), [], [], None):
                pass


class _CrewAsyncStream:
    """Minimal stand-in for CrewAI's CrewStreamingOutput."""

    def __init__(self, chunks, result):
        self._chunks = chunks
        self._result = result

    def __aiter__(self):
        async def iterate():
            for chunk in self._chunks:
                yield chunk

        return iterate()

    async def aclose(self):
        return None

    @property
    def result(self):
        return self._result


class TestCrewAIRunnerStreaming:
    def test_supports_streaming_is_true(self):
        assert CrewAIRunner().supports_streaming is True

    @pytest.mark.asyncio
    async def test_stream_maps_text_and_tool_calls_and_updates_the_transcript(self):
        chunks = [
            StreamChunk(content="Hello ", chunk_type=StreamChunkType.TEXT),
            StreamChunk(content="world", chunk_type=StreamChunkType.TEXT),
            StreamChunk(
                content="",
                chunk_type=StreamChunkType.TOOL_CALL,
                tool_call=ToolCallChunk(tool_id="t1", tool_name="lookup", arguments='{"q": "x"}', index=0),
            ),
            StreamChunk(content="answer", chunk_type=StreamChunkType.TEXT),
        ]
        output = _crew_output(raw="answer")
        crew = MagicMock()
        crew.kickoff_async = AsyncMock(return_value=_CrewAsyncStream(chunks, output))
        crew_cls = MagicMock(return_value=crew)

        runner = CrewAIRunner()
        session = Session("s")
        agent = _mock_agent()

        with (
            patch.object(runner, "_memory", return_value=None),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch("agentkernel.framework.crewai.crewai.Crew", crew_cls),
        ):
            events = [event async for event in runner.stream(agent, session, [AgentRequestText(prompt="hi")])]

        assert [event.type for event in events] == [
            "message_start",
            "text_delta",
            "text_delta",
            "message_end",
            "tool_call_start",
            "tool_call_args",
            "tool_call_end",
            "message_start",
            "text_delta",
            "message_end",
        ]
        assert [event.content for event in events if isinstance(event, TextDelta)] == ["Hello ", "world", "answer"]
        start = next(event for event in events if isinstance(event, ToolCallStart))
        assert (start.tool_call_id, start.name) == ("t1", "lookup")
        assert next(event for event in events if isinstance(event, ToolCallArgs)).delta == '{"q": "x"}'
        assert crew_cls.call_args.kwargs["stream"] is True
        assert session.get(CrewAIRunner.TRANSCRIPT_KEY) == ["User: hi", "Assistant: answer"]

    @pytest.mark.asyncio
    async def test_stream_closes_an_open_tool_call_before_the_final_message_end(self):
        chunks = [
            StreamChunk(
                content="",
                chunk_type=StreamChunkType.TOOL_CALL,
                tool_call=ToolCallChunk(tool_id="t1", tool_name="lookup", arguments='{"q": "x"}', index=0),
            )
        ]
        crew = MagicMock()
        crew.kickoff_async = AsyncMock(return_value=_CrewAsyncStream(chunks, _crew_output(raw="")))
        runner = CrewAIRunner()

        with (
            patch.object(runner, "_memory", return_value=None),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch("agentkernel.framework.crewai.crewai.Crew", return_value=crew),
        ):
            events = [event async for event in runner.stream(_mock_agent(), Session("s"), [AgentRequestText(prompt="hi")])]

        assert [event.type for event in events] == ["tool_call_start", "tool_call_args", "tool_call_end"]

    @pytest.mark.asyncio
    async def test_stream_does_not_reuse_a_closed_call_id_for_an_id_less_call(self):
        chunks = [
            StreamChunk(
                content="",
                chunk_type=StreamChunkType.TOOL_CALL,
                tool_call=ToolCallChunk(tool_id="t1", tool_name="lookup", arguments="{}", index=0),
            ),
            StreamChunk(content="between", chunk_type=StreamChunkType.TEXT),
            StreamChunk(
                content="",
                chunk_type=StreamChunkType.TOOL_CALL,
                tool_call=ToolCallChunk(tool_id="", tool_name="lookup", arguments="{}", index=0),
            ),
        ]
        crew = MagicMock()
        crew.kickoff_async = AsyncMock(return_value=_CrewAsyncStream(chunks, _crew_output(raw="")))
        runner = CrewAIRunner()

        with (
            patch.object(runner, "_memory", return_value=None),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch("agentkernel.framework.crewai.crewai.Crew", return_value=crew),
        ):
            events = [event async for event in runner.stream(_mock_agent(), Session("s"), [AgentRequestText(prompt="hi")])]

        starts = [event.tool_call_id for event in events if isinstance(event, ToolCallStart)]
        assert len(starts) == 2
        assert starts[0] != starts[1]

    @pytest.mark.asyncio
    async def test_stream_emits_the_rejection_reply_for_an_invalid_prompt(self):
        runner = CrewAIRunner()

        events = [event async for event in runner.stream(_mock_agent(), Session("s"), [AgentRequestText(prompt="   ")])]

        assert [event.type for event in events] == ["message_start", "text_delta", "message_end"]
        assert events[1].content

    @pytest.mark.asyncio
    async def test_run_builds_a_non_streaming_crew(self):
        output = _crew_output(raw="answer")
        crew = MagicMock()
        crew.kickoff_async = AsyncMock(return_value=output)
        crew_cls = MagicMock(return_value=crew)
        runner = CrewAIRunner()

        with (
            patch.object(runner, "_memory", return_value=None),
            patch("agentkernel.framework.crewai.crewai.Task"),
            patch("agentkernel.framework.crewai.crewai.Crew", crew_cls),
        ):
            reply = await runner.run(_mock_agent(), Session("s"), [AgentRequestText(prompt="hi")])

        assert isinstance(reply, AgentReplyText)
        assert crew_cls.call_args.kwargs["stream"] is False
