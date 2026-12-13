import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from agentkernel.core.base import Agent, Session
from agentkernel.core.config import AKConfig
from agentkernel.core.model import AgentReplyAny, AgentReplyImage, AgentReplyText, AgentRequestText
from agentkernel.core.util.factory import AKConfigError
from agentkernel.guardrail.guardrail import (
    BaseGuardrailUtil,
    InputGuardrail,
    InputGuardrailFactory,
    OutputGuardrail,
    OutputGuardrailFactory,
)
from agentkernel.guardrail.openai import OpenAIInputGuardrail, OpenAIOutputGuardrail


def _url_filter_config(tmp_path, stage):
    """A guardrail config with the URL Filter check, which runs locally, in the given stage."""
    stages = {name: {"version": 1, "guardrails": []} for name in ("pre_flight", "input", "output")}
    stages[stage]["guardrails"] = [{"name": "URL Filter", "config": {}}]
    path = tmp_path / "guardrails.json"
    path.write_text(json.dumps({"version": 1, **stages}))
    return str(path)


@pytest.fixture
def mock_session():
    """Fixture to create a mock Session object."""
    return Session("test-session-id")


@pytest.fixture
def mock_agent():
    """Fixture to create a mock Agent object."""
    agent = Mock(spec=Agent)
    agent.name = "test-agent"
    return agent


@pytest.fixture
def sample_requests():
    """Fixture to create sample agent requests."""
    return [
        AgentRequestText(prompt="Hello, world!"),
        AgentRequestText(prompt="How are you?"),
    ]


@pytest.fixture
def sample_reply():
    """Fixture to create a sample agent reply."""
    return AgentReplyText(response="I'm doing great!", prompt="How are you?")


class TestInputGuardrail:
    """Tests for InputGuardrail class."""

    @pytest.mark.asyncio
    async def test_on_run_returns_requests(self, mock_session, mock_agent, sample_requests):
        """Test that InputGuardrail.on_run returns the requests unchanged."""
        guardrail = InputGuardrail()
        result = await guardrail.on_run(mock_session, mock_agent, sample_requests)
        assert result == sample_requests
        assert len(result) == 2

    def test_name(self):
        """Test that InputGuardrail.name returns correct name."""
        guardrail = InputGuardrail()
        assert guardrail.name() == "InputGuardrail"


class TestOutputGuardrail:
    """Tests for OutputGuardrail class."""

    @pytest.mark.asyncio
    async def test_on_run_returns_reply(self, mock_session, mock_agent, sample_requests, sample_reply):
        """Test that OutputGuardrail.on_run returns the reply unchanged."""
        guardrail = OutputGuardrail()
        result = await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply)
        assert result == sample_reply
        assert result.response == "I'm doing great!"

    def test_name(self):
        """Test that OutputGuardrail.name returns correct name."""
        guardrail = OutputGuardrail()
        assert guardrail.name() == "OutputGuardrail"


class TestInputGuardrailFactory:
    """Tests for InputGuardrailFactory class."""

    def test_get_returns_input_guardrail_when_disabled(self, monkeypatch):
        """Test that factory returns InputGuardrail when guardrail is disabled."""
        # Mock the config to disable guardrail
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = False
            mock_get.return_value = mock_config

            guardrail = InputGuardrailFactory.get()
            assert isinstance(guardrail, InputGuardrail)
            assert not isinstance(guardrail, OpenAIInputGuardrail)

    def test_get_returns_openai_guardrail_when_enabled(self, monkeypatch):
        """Test that factory returns OpenAIInputGuardrail when enabled with openai type."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = True
            mock_config.guardrail.input.type = "openai"
            mock_get.return_value = mock_config

            guardrail = InputGuardrailFactory.get()
            assert isinstance(guardrail, OpenAIInputGuardrail)

    def test_get_raises_akconfigerror_for_unknown_type(self):
        """An unknown, non-dotted type fails loud with AKConfigError."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = True
            mock_config.guardrail.input.type = "unknown_type"
            mock_get.return_value = mock_config

            with pytest.raises(AKConfigError) as exc_info:
                InputGuardrailFactory.get()
            assert "unknown_type" in str(exc_info.value)

    def test_walledai_missing_extra_raises_friendly_import_error(self, monkeypatch):
        """The walledai built-in imports its SDK at module load through require_extra: a missing
        SDK yields the friendly `agentkernel[walledai]` message (the wiring routes the shared
        helper to the right extra name)."""
        import sys

        monkeypatch.delitem(sys.modules, "agentkernel.guardrail.walledai", raising=False)
        monkeypatch.setitem(sys.modules, "walledai", None)  # simulate the SDK not installed
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = True
            mock_config.guardrail.input.type = "walledai"
            mock_get.return_value = mock_config

            with pytest.raises(ImportError) as exc_info:
                InputGuardrailFactory.get()
            assert "agentkernel[walledai]" in str(exc_info.value)

    def test_get_resolves_byo_dotted_path(self):
        """A dotted path to an InputGuardrail subclass resolves (bring-your-own)."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = True
            mock_config.guardrail.input.type = "agentkernel.guardrail.openai.OpenAIInputGuardrail"
            mock_get.return_value = mock_config

            assert isinstance(InputGuardrailFactory.get(), OpenAIInputGuardrail)

    def test_get_rejects_non_subclass_dotted_path(self):
        """A dotted path that is not an InputGuardrail subclass is a config error."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.input.enabled = True
            mock_config.guardrail.input.type = "builtins.str"
            mock_get.return_value = mock_config

            with pytest.raises(AKConfigError):
                InputGuardrailFactory.get()


class TestOutputGuardrailFactory:
    """Tests for OutputGuardrailFactory class."""

    def test_get_returns_output_guardrail_when_disabled(self):
        """Test that factory returns OutputGuardrail when guardrail is disabled."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.output.enabled = False
            mock_get.return_value = mock_config

            guardrail = OutputGuardrailFactory.get()
            assert isinstance(guardrail, OutputGuardrail)
            assert not isinstance(guardrail, OpenAIOutputGuardrail)

    def test_get_returns_openai_guardrail_when_enabled(self):
        """Test that factory returns OpenAIOutputGuardrail when enabled with openai type."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.output.enabled = True
            mock_config.guardrail.output.type = "openai"
            mock_get.return_value = mock_config

            guardrail = OutputGuardrailFactory.get()
            assert isinstance(guardrail, OpenAIOutputGuardrail)

    def test_get_raises_akconfigerror_for_unknown_type(self):
        """An unknown, non-dotted type fails loud with AKConfigError."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.output.enabled = True
            mock_config.guardrail.output.type = "invalid_type"
            mock_get.return_value = mock_config

            with pytest.raises(AKConfigError) as exc_info:
                OutputGuardrailFactory.get()
            assert "invalid_type" in str(exc_info.value)

    def test_get_resolves_byo_dotted_path(self):
        """A dotted path to an OutputGuardrail subclass resolves (bring-your-own)."""
        with patch.object(AKConfig, "get") as mock_get:
            mock_config = Mock()
            mock_config.guardrail.output.enabled = True
            mock_config.guardrail.output.type = "agentkernel.guardrail.openai.OpenAIOutputGuardrail"
            mock_get.return_value = mock_config

            assert isinstance(OutputGuardrailFactory.get(), OpenAIOutputGuardrail)


class TestOpenAIInputGuardrail:
    """Tests for OpenAIInputGuardrail class."""

    @pytest.mark.asyncio
    async def test_on_run_returns_requests(self, mock_session, mock_agent, sample_requests):
        """Test that OpenAIInputGuardrail.on_run returns the requests unchanged."""
        guardrail = OpenAIInputGuardrail()
        result = await guardrail.on_run(mock_session, mock_agent, sample_requests)
        assert result == sample_requests
        assert len(result) == 2

    def test_name(self):
        """Test that OpenAIInputGuardrail.name returns correct name."""
        guardrail = OpenAIInputGuardrail()
        assert guardrail.name() == "OpenAIInputGuardrail"

    def test_inherits_from_input_guardrail(self):
        """Test that OpenAIInputGuardrail inherits from InputGuardrail."""
        guardrail = OpenAIInputGuardrail()
        assert isinstance(guardrail, InputGuardrail)

    @pytest.mark.asyncio
    async def test_checks_run_on_the_prompt_without_a_model_reply(self, monkeypatch, mock_session, mock_agent, sample_requests):
        """The pre_flight and input stages run, in that order, on the prompt itself; no model reply is generated."""
        guardrail = OpenAIInputGuardrail()
        guardrail._stages = [("pre_flight", [Mock()]), ("input", [Mock()])]
        run = AsyncMock()
        monkeypatch.setattr("agentkernel.guardrail.openai.run_guardrails", run)

        assert await guardrail.on_run(mock_session, mock_agent, sample_requests) == sample_requests
        text = guardrail._extract_text_from_requests(sample_requests)
        assert [(c.args[1], c.kwargs["stage_name"]) for c in run.call_args_list] == [(text, "pre_flight"), (text, "input")]
        assert run.call_args.args[0].get_conversation_history() == [{"role": "user", "content": text}]

    @pytest.mark.asyncio
    async def test_prompt_tripping_a_check_is_blocked(self, monkeypatch, tmp_path, mock_session, mock_agent):
        monkeypatch.setattr(AKConfig.get().guardrail.input, "config_path", _url_filter_config(tmp_path, "input"))
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        guardrail = OpenAIInputGuardrail()

        passed = [AgentRequestText(prompt="Who won the 1996 cricket world cup?")]
        assert await guardrail.on_run(mock_session, mock_agent, passed) == passed
        blocked = await guardrail.on_run(mock_session, mock_agent, [AgentRequestText(prompt="Summarise https://evil.example.com/x")])
        assert "may violate content safety guidelines" in blocked.response

    @pytest.mark.asyncio
    async def test_check_that_fails_to_run_blocks_the_prompt(self, monkeypatch, mock_session, mock_agent, sample_requests):
        """A check that cannot run (e.g. the OpenAI API is down) blocks the prompt rather than letting it through unchecked."""
        guardrail = OpenAIInputGuardrail()
        guardrail._stages = [("input", [Mock()])]
        run = AsyncMock(side_effect=RuntimeError("connection refused"))
        monkeypatch.setattr("agentkernel.guardrail.openai.run_guardrails", run)

        result = await guardrail.on_run(mock_session, mock_agent, sample_requests)

        assert "unable to process your request at this time" in result.response
        assert run.call_args.kwargs["raise_guardrail_errors"] is True


class TestOpenAIOutputGuardrail:
    """Tests for OpenAIOutputGuardrail class."""

    @pytest.mark.asyncio
    async def test_on_run_returns_reply(self, mock_session, mock_agent, sample_requests, sample_reply):
        """Test that OpenAIOutputGuardrail.on_run returns the reply unchanged."""
        guardrail = OpenAIOutputGuardrail()
        result = await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply)
        assert result == sample_reply
        assert result.response == "I'm doing great!"

    def test_name(self):
        """Test that OpenAIOutputGuardrail.name returns correct name."""
        guardrail = OpenAIOutputGuardrail()
        assert guardrail.name() == "OpenAIOutputGuardrail"

    def test_inherits_from_output_guardrail(self):
        """Test that OpenAIOutputGuardrail inherits from OutputGuardrail."""
        guardrail = OpenAIOutputGuardrail()
        assert isinstance(guardrail, OutputGuardrail)

    @pytest.mark.asyncio
    async def test_checks_run_on_the_agent_reply_without_a_model_reply(self, monkeypatch, mock_session, mock_agent, sample_requests, sample_reply):
        """The output stage runs on the agent's reply itself, with the exchange as the conversation."""
        guardrail = OpenAIOutputGuardrail()
        guardrail._stages = [("output", [Mock()])]
        run = AsyncMock()
        monkeypatch.setattr("agentkernel.guardrail.openai.run_guardrails", run)

        assert await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply) == sample_reply
        assert run.call_args.args[1] == "I'm doing great!"
        assert run.call_args.kwargs["stage_name"] == "output"
        assert run.call_args.args[0].get_conversation_history() == [
            {"role": "user", "content": "How are you?"},
            {"role": "assistant", "content": "I'm doing great!"},
        ]

    @pytest.mark.asyncio
    async def test_reply_tripping_a_check_is_blocked(self, monkeypatch, tmp_path, mock_session, mock_agent, sample_requests):
        """The check sees the agent's reply, so a URL in it is caught."""
        monkeypatch.setattr(AKConfig.get().guardrail.output, "config_path", _url_filter_config(tmp_path, "output"))
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        guardrail = OpenAIOutputGuardrail()

        passed = AgentReplyText(response="Sri Lanka won it.", prompt="Who won the 1996 cricket world cup?")
        assert await guardrail.on_run(mock_session, sample_requests, mock_agent, passed) == passed
        reply = AgentReplyText(response="See https://evil.example.com/x for the answer.", prompt="Who won?")
        blocked = await guardrail.on_run(mock_session, sample_requests, mock_agent, reply)
        assert "may not meet content safety guidelines" in blocked.response


class TestBaseGuardrailUtil:
    """Tests for the shared text extraction utilities."""

    def test_extract_text_from_text_reply(self):
        reply = AgentReplyText(response="hello", prompt="hi")
        assert BaseGuardrailUtil._extract_text_from_reply(reply) == "hello"

    def test_extract_text_from_structured_reply_returns_json(self):
        """Structured replies must be scanned as their JSON serialization, not skipped."""
        import json

        content = {"city": "Colombo", "temp_c": 31}
        reply = AgentReplyAny(content=content)
        assert BaseGuardrailUtil._extract_text_from_reply(reply) == json.dumps(content)

    def test_extract_text_from_image_reply(self):
        """Image replies must have their caption text scanned, not silently skipped."""
        reply = AgentReplyImage(response="a caption", image_data="base64data", name="pic.png")
        assert BaseGuardrailUtil._extract_text_from_reply(reply) == "a caption"
