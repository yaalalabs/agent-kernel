"""reasoning_off_params: which LiteLLM models are asked to turn reasoning off."""

import builtins
from unittest.mock import Mock

import pytest

from agentkernel.core.util.reasoning import DirectReasoningOffCall, reasoning_off_params


@pytest.mark.parametrize("model", ["gpt-6-luna", "openai/gpt-6-luna", "anthropic/claude-sonnet-4-5", "gemini/gemini-2.5-flash"])
def test_reasoning_model_that_can_turn_reasoning_off_gets_none(model):
    assert reasoning_off_params(model) == {"reasoning_effort": "none"}


@pytest.mark.parametrize("model", ["gemini/gemini-2.5-pro", "vertex_ai/gemini-2.5-pro", "gemini-2.5-pro"])
def test_reasoning_model_that_cannot_turn_reasoning_off_gets_nothing(model):
    """LiteLLM would send thinkingBudget=0, which Gemini 2.5 Pro rejects."""
    assert reasoning_off_params(model) == {}


@pytest.mark.parametrize("model", ["gpt-5-2025-08-07", "openai/gpt-5-2025-08-07", "gpt-5-mini"])
def test_reasoning_model_whose_info_rejects_none_effort_gets_nothing(model):
    """LiteLLM marks supports_none_reasoning_effort false for these, and OpenAI rejects reasoning_effort="none"."""
    assert reasoning_off_params(model) == {}


@pytest.mark.parametrize("model", ["gpt-4.1-mini", "openai/gpt-4o-mini"])
def test_non_reasoning_model_gets_nothing(model):
    assert reasoning_off_params(model) == {}


def test_without_litellm_gets_nothing(monkeypatch):
    real_import = builtins.__import__

    def _no_litellm(name, *args, **kwargs):
        if name == "litellm":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_litellm)
    assert reasoning_off_params("gpt-6-luna") == {}


@pytest.fixture
def no_litellm(monkeypatch):
    """Imports of litellm fail, as on an install with only the openai extra."""
    real_import = builtins.__import__

    def _no_litellm(name, *args, **kwargs):
        if name == "litellm":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_litellm)


def _rejection(param: str = "reasoning_effort", message: str = "Unsupported parameter: 'reasoning_effort'"):
    """The 400 OpenAI sends for a parameter the model doesn't take."""
    import httpx
    import openai

    response = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    return openai.BadRequestError(message, response=response, body={"message": message, "param": param})


class TestDirectReasoningOffCall:
    """A direct provider call gets reasoning_effort="none" where the model takes it, with or without LiteLLM."""

    @pytest.mark.parametrize("model, expected", [("gpt-6-luna", "none"), ("gpt-4.1-mini", None), ("gpt-5-mini", None)])
    def test_litellm_decides_for_a_model_it_knows(self, model, expected):
        create = Mock(return_value="ok")
        assert DirectReasoningOffCall().create(create, model=model, max_completion_tokens=16) == "ok"
        create.assert_called_once()
        assert create.call_args.kwargs.get("reasoning_effort") == expected
        assert create.call_args.kwargs["max_completion_tokens"] == 16

    def test_without_litellm_a_reasoning_model_gets_none(self, no_litellm):
        create = Mock(return_value="ok")
        DirectReasoningOffCall().create(create, model="gpt-6-luna")
        create.assert_called_once_with(model="gpt-6-luna", reasoning_effort="none")

    def test_a_model_litellm_does_not_know_gets_none(self):
        create = Mock(return_value="ok")
        DirectReasoningOffCall().create(create, model="gpt-99-unreleased")
        create.assert_called_once_with(model="gpt-99-unreleased", reasoning_effort="none")

    def test_a_rejected_reasoning_effort_is_sent_again_without_it_and_remembered(self, no_litellm):
        create = Mock(side_effect=[_rejection(), "first", "second"])
        call = DirectReasoningOffCall()

        assert call.create(create, model="gpt-4.1-mini") == "first"
        assert call.create(create, model="gpt-4.1-mini") == "second"

        assert [c.kwargs.get("reasoning_effort") for c in create.call_args_list] == ["none", None, None]

    def test_the_rejection_is_remembered_per_instance(self, no_litellm):
        create = Mock(side_effect=[_rejection(), "first", _rejection(), "second"])
        DirectReasoningOffCall().create(create, model="gpt-4.1-mini")
        DirectReasoningOffCall().create(create, model="gpt-4.1-mini")
        assert create.call_count == 4

    def test_a_rejected_none_value_is_also_sent_again_without_it(self, no_litellm):
        """gpt-5 takes reasoning_effort but not "none"; OpenAI names the parameter in that 400 too."""
        create = Mock(side_effect=[_rejection(message="Unsupported value: 'reasoning_effort' does not support 'none'"), "ok"])
        assert DirectReasoningOffCall().create(create, model="gpt-5") == "ok"

    @pytest.mark.parametrize("error", [_rejection(param="messages", message="Invalid 'messages'"), RuntimeError("reasoning_effort")])
    def test_other_errors_are_raised(self, no_litellm, error):
        """Only a 400 about reasoning_effort is retried: anything else, even naming the parameter, reaches the caller."""
        create = Mock(side_effect=error)
        with pytest.raises(type(error)):
            DirectReasoningOffCall().create(create, model="gpt-6-luna")
        create.assert_called_once()
