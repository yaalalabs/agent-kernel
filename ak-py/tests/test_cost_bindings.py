"""Framework bindings (spec §7.1-7.4): each model class sends its calls to the cost gateway, with the gateway's URL and
key and the running call's attribution headers, read from the context the framework carries to the model call.

Each framework is imported inside its own test class, so the crewai-only environment (crewai conflicts with the
`test` extra) collects this module too.
"""

import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import litellm
import pytest
from pydantic import BaseModel
from test_cost_client import _in_run, cost_gateway  # noqa: F401  (cost_gateway is a fixture)

from agentkernel.core.util.factory import AKConfigError

_GATEWAY_URL = "http://gateway.test/openai"
_RUN_HEADERS = {"x-user": "alice", "x-agent": "support", "x-request": "r-1"}


def _reply(content: str = "hi") -> litellm.ModelResponse:
    return litellm.ModelResponse(
        choices=[{"message": {"role": "assistant", "content": content}}],
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )


@pytest.fixture
def calls(monkeypatch):
    completion, acompletion = MagicMock(return_value=_reply()), AsyncMock(return_value=_reply())
    monkeypatch.setattr(litellm, "completion", completion)
    monkeypatch.setattr(litellm, "acompletion", acompletion)
    return SimpleNamespace(sync=completion, aio=acompletion)


class TestOpenAIAgents:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("agents")

    def test_built_on_the_gateway(self, cost_gateway):
        from agentkernel.openai import GatewayLitellmModel

        model = GatewayLitellmModel("openai/gpt-5")

        assert (model.base_url, model.api_key) == (_GATEWAY_URL, "sk-config")

    def test_headers_come_from_the_run_task(self, cost_gateway):
        from agents.model_settings import ModelSettings

        from agentkernel.openai import GatewayLitellmModel

        model = GatewayLitellmModel("openai/gpt-5")
        settings = ModelSettings(extra_headers={"x-user": "mallory", "x-trace": "t"})

        async def on_the_run_task():  # the SDK builds the request on the run's own task
            return model._merge_headers(settings)

        headers = _in_run("alice", "r-1")(lambda: asyncio.run(on_the_run_task()))

        assert headers["x-trace"] == "t"
        assert {key: headers[key] for key in _RUN_HEADERS} == _RUN_HEADERS

    def test_needs_a_cost_block(self):
        from agentkernel.openai import GatewayLitellmModel

        with pytest.raises(AKConfigError):
            GatewayLitellmModel("openai/gpt-5")


class TestGoogleADK:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("google.adk")

    def test_a_model_call_goes_through_the_gateway(self, cost_gateway, calls):
        from google.adk.models.lite_llm import LiteLlm
        from google.adk.models.llm_request import LlmRequest
        from google.genai import types

        from agentkernel.adk import GatewayLiteLLMClient

        llm = LiteLlm(model="openai/gpt-5", llm_client=GatewayLiteLLMClient())
        request = LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text="hello")])])

        async def generate():
            return [response async for response in llm.generate_content_async(request)]

        [response] = _in_run("alice", "r-1")(lambda: asyncio.run(generate()))

        assert response.content.parts[0].text == "hi"
        kwargs = calls.aio.call_args.kwargs
        assert (kwargs["api_base"], kwargs["api_key"]) == (_GATEWAY_URL, "sk-config")
        assert kwargs["extra_headers"] == _RUN_HEADERS

    def test_the_request_s_own_headers_are_kept(self, cost_gateway, calls):
        from agentkernel.adk import GatewayLiteLLMClient

        call = GatewayLiteLLMClient().acompletion("openai/gpt-5", [], None, extra_headers={"x-user": "mallory", "x-trace": "t"})
        _in_run("alice", "r-1")(lambda: asyncio.run(call))

        assert calls.aio.call_args.kwargs["extra_headers"] == {"x-trace": "t", **_RUN_HEADERS}

    def test_needs_a_cost_block(self):
        from agentkernel.adk import GatewayLiteLLMClient

        with pytest.raises(AKConfigError):
            GatewayLiteLLMClient()


class TestSmolagents:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("smolagents")

    @pytest.mark.parametrize("stream", [False, True])
    def test_a_model_call_in_agent_kernel_s_worker_thread_goes_through_the_gateway(self, cost_gateway, calls, stream):
        from agentkernel.smolagents import GatewayLiteLLMModel

        model = GatewayLiteLLMModel(model_id="openai/gpt-5")
        messages = [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]
        if stream:
            calls.sync.return_value = iter([])
            generate = lambda: list(model.generate_stream(messages))  # noqa: E731
        else:
            generate = lambda: model.generate(messages)  # noqa: E731

        # Agent Kernel runs smolagents' agent.run in asyncio.to_thread, which copies the run's context.
        _in_run("alice", "r-1")(lambda: asyncio.run(asyncio.to_thread(generate)))

        kwargs = calls.sync.call_args.kwargs
        assert (kwargs["api_base"], kwargs["api_key"]) == (_GATEWAY_URL, "sk-config")
        assert kwargs["extra_headers"] == _RUN_HEADERS
        if stream:
            assert kwargs["stream_options"] == {"include_usage": True}

    def test_needs_a_cost_block(self):
        from agentkernel.smolagents import GatewayLiteLLMModel

        with pytest.raises(AKConfigError):
            GatewayLiteLLMModel(model_id="openai/gpt-5")


class _Report(BaseModel):
    summary: str


class TestCrewAI:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("crewai")

    def test_the_binding_stays_on_the_litellm_path(self, cost_gateway):
        from agentkernel.crewai import GatewayCrewLLM

        llm = GatewayCrewLLM(model="openai/gpt-5")

        assert type(llm) is GatewayCrewLLM and llm.is_litellm

    def test_params_go_to_the_gateway_with_the_run_s_headers(self, cost_gateway):
        from agentkernel.crewai import GatewayCrewLLM

        llm = GatewayCrewLLM(model="openai/gpt-5", base_url="http://elsewhere.test", stream=True)

        params = _in_run("alice", "r-1")(lambda: llm._prepare_completion_params("hello"))

        assert "base_url" not in params
        assert (params["api_base"], params["api_key"]) == (_GATEWAY_URL, "sk-config")
        assert params["extra_headers"] == _RUN_HEADERS
        assert params["stream_options"] == {"include_usage": True}

    def test_structured_output_is_refused(self, cost_gateway):
        from agentkernel.crewai import GatewayCrewLLM

        llm = GatewayCrewLLM(model="openai/gpt-5")

        with pytest.raises(NotImplementedError, match="structured output"):
            llm.call("hello", response_model=_Report)
        with pytest.raises(NotImplementedError, match="structured output"):
            asyncio.run(llm.acall("hello", response_model=_Report))

    def test_an_agent_with_a_schema_and_a_gateway_llm_fails_at_build(self, cost_gateway):
        from agentkernel.crewai import GatewayCrewLLM
        from agentkernel.framework.crewai.crewai import CrewAIAgent

        crew = [SimpleNamespace(llm=None, function_calling_llm=GatewayCrewLLM(model="openai/gpt-5"))]
        with pytest.raises(AKConfigError, match="structured output"):
            CrewAIAgent._refuse_gateway_structured_output(crew)
        CrewAIAgent._refuse_gateway_structured_output([SimpleNamespace(llm="openai/gpt-5")])  # no binding: allowed

    def test_needs_a_cost_block(self):
        from agentkernel.crewai import GatewayCrewLLM

        with pytest.raises(AKConfigError):
            GatewayCrewLLM(model="openai/gpt-5")


def test_bindings_load_litellm_only_when_used():
    """Importing a framework package does not load LiteLLM; the binding name resolves on first use."""
    code = """
import importlib, importlib.util, sys
packages = {"agents": ("openai", "GatewayLitellmModel"), "google.adk": ("adk", "GatewayLiteLLMClient"),
            "smolagents": ("smolagents", "GatewayLiteLLMModel"), "crewai": ("crewai", "GatewayCrewLLM")}
def installed(sdk):
    try:
        return importlib.util.find_spec(sdk) is not None
    except ModuleNotFoundError:  # a missing parent package
        return False
present = {sdk: names for sdk, names in packages.items() if installed(sdk)}
modules = [importlib.import_module(f"agentkernel.{module}") for module, _ in present.values()]
assert "litellm" not in sys.modules, "importing a framework package loaded litellm"
for module, (_, name) in zip(modules, present.values()):
    assert getattr(module, name).__name__ == name
try:
    modules[0].NoSuchBinding
except AttributeError:
    pass
else:
    raise AssertionError("an unknown name resolved")
"""
    env = {**os.environ, "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=180)
