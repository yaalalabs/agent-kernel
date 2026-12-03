"""The request MultimodalPreHook sends to LiteLLM when it describes a new attachment."""

import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from test_cost_client import _in_run, cost_gateway  # noqa: F401  (cost_gateway is a fixture)

from agentkernel.core.config import AKConfig
from agentkernel.core.multimodal.hooks import MultimodalPreHook


def _llm_response(content):
    """Build a minimal litellm.acompletion response carrying the given content."""
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


@pytest.mark.parametrize("mime_type", ["image/png", "application/pdf"])
@pytest.mark.parametrize(
    "model, reasoning_effort",
    [("gpt-6-luna", "none"), ("anthropic/claude-sonnet-4-5", "none"), ("gpt-4.1-mini", None), ("gemini/gemini-2.5-pro", None)],
)
def test_description_call_turns_reasoning_off_where_the_model_can(monkeypatch, mime_type, model, reasoning_effort):
    """The capped call asks for reasoning off only from reasoning models that can turn it off."""
    monkeypatch.setattr(AKConfig.get().multimodal, "description_model", model)
    with patch("litellm.acompletion", new=AsyncMock(return_value=_llm_response(" A red square. "))) as acompletion:
        description = asyncio.run(MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type=mime_type))

    assert description == "A red square."
    kwargs = acompletion.call_args.kwargs
    assert kwargs["model"] == model
    assert kwargs["max_tokens"] == 50
    assert kwargs.get("reasoning_effort") == reasoning_effort
    assert kwargs["drop_params"] is True


def test_with_a_cost_block_the_description_goes_through_the_gateway(monkeypatch, cost_gateway):
    monkeypatch.setattr(AKConfig.get().multimodal, "description_model", "openai/gpt-5")
    with patch("litellm.acompletion", new=AsyncMock(return_value=_llm_response("A cat."))) as acompletion:
        describe = MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type="image/png")
        assert _in_run("alice", "r-1")(lambda: asyncio.run(describe)) == "A cat."

    kwargs = acompletion.call_args.kwargs
    assert (kwargs["api_base"], kwargs["api_key"]) == ("http://gateway.test/openai", "sk-config")
    assert kwargs["extra_headers"] == {"x-user": "alice", "x-agent": "support", "x-request": "r-1"}


def test_without_a_cost_block_cost_is_never_imported():
    """Agent Kernel's own calls go straight to LiteLLM, and nothing loads agentkernel.cost (a fresh interpreter, since
    this test session has imported it already)."""
    code = """
import asyncio, sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from agentkernel.core.config import AKConfig, _ThreadStoreConfig
from agentkernel.core.multimodal.hooks import MultimodalPreHook
from agentkernel.integration.thread.naming import ThreadNamingStrategy

reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="title"))])
AKConfig.get().thread = _ThreadStoreConfig(type="in_memory")
with patch("litellm.acompletion", new=AsyncMock(return_value=reply)), patch("litellm.completion", MagicMock(return_value=reply)):
    assert asyncio.run(MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type="image/png")) == "title"
    assert ThreadNamingStrategy().generate_name("hello there") == "title"
assert AKConfig.get().cost is None
assert not [name for name in sys.modules if name.startswith("agentkernel.cost")], "agentkernel.cost was imported"
"""
    env = {**os.environ, "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml"}
    env = {key: value for key, value in env.items() if not key.startswith("AK_COST")}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=120)
