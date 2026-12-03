import builtins
from unittest.mock import Mock, patch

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


@pytest.fixture
def no_litellm(monkeypatch):
    """Imports of litellm fail, as on an install with only the openai extra (which doesn't depend on it)."""
    real_import = builtins.__import__

    def _no_litellm(name, *args, **kwargs):
        if name == "litellm":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_litellm)


def _reasoning_effort_rejection():
    """The 400 OpenAI sends to a model without reasoning that is asked for reasoning_effort."""
    import httpx
    import openai

    response = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    message = "Unsupported parameter: 'reasoning_effort' is not supported with this model."
    return openai.BadRequestError(message, response=response, body={"message": message, "param": "reasoning_effort"})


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
    @pytest.mark.parametrize("model, reasoning", [("gpt-6-luna", "none"), ("gpt-4.1-mini", None)])
    async def test_check_call_turns_reasoning_off_where_the_model_can(self, monkeypatch, mock_session, mock_agent, sample_requests, model, reasoning):
        """max_completion_tokens caps reasoning tokens too, so a reasoning model is sent reasoning_effort="none"."""
        monkeypatch.setattr(AKConfig.get().guardrail.input, "model", model)
        guardrail = OpenAIInputGuardrail()
        guardrail._guardrails_client = Mock()

        result = await guardrail.on_run(mock_session, mock_agent, sample_requests)

        assert result == sample_requests
        kwargs = guardrail._guardrails_client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == model
        assert kwargs["max_completion_tokens"] == 16
        assert "max_tokens" not in kwargs
        assert kwargs.get("reasoning_effort") == reasoning

    @pytest.mark.asyncio
    async def test_without_litellm_a_reasoning_model_still_gets_reasoning_off(
        self, monkeypatch, no_litellm, mock_session, mock_agent, sample_requests
    ):
        """The openai extra doesn't install LiteLLM, and the 16-token check cap must not be spent on reasoning."""
        monkeypatch.setattr(AKConfig.get().guardrail.input, "model", "gpt-6-luna")
        guardrail = OpenAIInputGuardrail()
        guardrail._guardrails_client = Mock()

        assert await guardrail.on_run(mock_session, mock_agent, sample_requests) == sample_requests
        assert guardrail._guardrails_client.chat.completions.create.call_args.kwargs["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    async def test_without_litellm_a_model_rejecting_reasoning_effort_is_checked_without_it(
        self, monkeypatch, no_litellm, mock_session, mock_agent, sample_requests
    ):
        """The check still runs, rather than every request coming back as "unable to process your request"."""
        monkeypatch.setattr(AKConfig.get().guardrail.input, "model", "gpt-4.1-mini")
        guardrail = OpenAIInputGuardrail()
        guardrail._guardrails_client = Mock()
        create = guardrail._guardrails_client.chat.completions.create
        create.side_effect = [_reasoning_effort_rejection(), Mock()]

        assert await guardrail.on_run(mock_session, mock_agent, sample_requests) == sample_requests
        assert [c.kwargs.get("reasoning_effort") for c in create.call_args_list] == ["none", None]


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
    @pytest.mark.parametrize("model, reasoning", [("gpt-6-luna", "none"), ("gpt-4.1-mini", None)])
    async def test_check_call_turns_reasoning_off_where_the_model_can(
        self, monkeypatch, mock_session, mock_agent, sample_requests, sample_reply, model, reasoning
    ):
        """max_completion_tokens caps reasoning tokens too, so a reasoning model is sent reasoning_effort="none"."""
        monkeypatch.setattr(AKConfig.get().guardrail.output, "model", model)
        guardrail = OpenAIOutputGuardrail()
        guardrail._guardrails_client = Mock()

        result = await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply)

        assert result == sample_reply
        kwargs = guardrail._guardrails_client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == model
        assert kwargs["messages"][-1] == {"role": "assistant", "content": "I'm doing great!"}
        assert kwargs["max_completion_tokens"] == 16
        assert "max_tokens" not in kwargs
        assert kwargs.get("reasoning_effort") == reasoning

    @pytest.mark.asyncio
    async def test_without_litellm_a_reasoning_model_still_gets_reasoning_off(
        self, monkeypatch, no_litellm, mock_session, mock_agent, sample_requests, sample_reply
    ):
        """A failed output check lets the reply through unchecked, so the cap must not be spent on reasoning either."""
        monkeypatch.setattr(AKConfig.get().guardrail.output, "model", "gpt-6-luna")
        guardrail = OpenAIOutputGuardrail()
        guardrail._guardrails_client = Mock()

        assert await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply) == sample_reply
        assert guardrail._guardrails_client.chat.completions.create.call_args.kwargs["reasoning_effort"] == "none"

    @pytest.mark.asyncio
    async def test_without_litellm_a_model_rejecting_reasoning_effort_is_checked_without_it(
        self, monkeypatch, no_litellm, mock_session, mock_agent, sample_requests, sample_reply
    ):
        """The rejected call is sent again, so the reply is still checked rather than passed through on the error."""
        monkeypatch.setattr(AKConfig.get().guardrail.output, "model", "gpt-4.1-mini")
        guardrail = OpenAIOutputGuardrail()
        guardrail._guardrails_client = Mock()
        create = guardrail._guardrails_client.chat.completions.create
        create.side_effect = [_reasoning_effort_rejection(), Mock()]

        assert await guardrail.on_run(mock_session, sample_requests, mock_agent, sample_reply) == sample_reply
        assert [c.kwargs.get("reasoning_effort") for c in create.call_args_list] == ["none", None]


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
