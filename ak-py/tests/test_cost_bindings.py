"""Framework bindings (spec §7.1-7.6): each model class sends its calls to the cost gateway, with the gateway's URL and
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

    def test_a_rotated_key_is_picked_up(self, cost_gateway, monkeypatch):
        from agentkernel.openai import GatewayLitellmModel

        model = GatewayLitellmModel("openai/gpt-5")
        monkeypatch.setattr(cost_gateway.config, "api_key", "sk-rotated")

        assert model.api_key == "sk-rotated"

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

    def test_a_caller_s_client_is_refused(self, cost_gateway):
        from agentkernel.smolagents import GatewayLiteLLMModel

        with pytest.raises(ValueError, match="client"):
            GatewayLiteLLMModel(model_id="openai/gpt-5", client=litellm)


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
        with pytest.raises(NotImplementedError, match="structured output"):
            llm.call("hello", None, None, None, None, None, _Report)
        with pytest.raises(NotImplementedError, match="structured output"):
            asyncio.run(llm.acall("hello", None, None, None, None, None, _Report))

    def test_an_agent_with_a_schema_and_a_gateway_llm_fails_at_build(self, cost_gateway):
        from agentkernel.crewai import GatewayCrewLLM
        from agentkernel.framework.crewai.crewai import CrewAIAgent

        crew = [SimpleNamespace(llm=None, function_calling_llm=GatewayCrewLLM(model="openai/gpt-5"))]
        with pytest.raises(AKConfigError, match="structured output"):
            CrewAIAgent._refuse_gateway_structured_output(crew)
        CrewAIAgent._refuse_gateway_structured_output([SimpleNamespace(llm="openai/gpt-5")])  # no binding: allowed

    @pytest.mark.parametrize("attr", ["output_pydantic", "output_json"])
    def test_a_schema_set_after_build_on_a_gateway_crew_is_refused(self, cost_gateway, attr):
        from agentkernel.crewai import GatewayCrewLLM
        from agentkernel.framework.crewai.crewai import CrewAIAgent

        agent = object.__new__(CrewAIAgent)  # only the crew matters to the setter
        agent._crew = [SimpleNamespace(llm=GatewayCrewLLM(model="openai/gpt-5"), function_calling_llm=None)]
        with pytest.raises(AKConfigError, match="structured output"):
            setattr(agent, attr, _Report)
        setattr(agent, attr, None)  # clearing a schema is always allowed

    def test_needs_a_cost_block(self):
        from agentkernel.crewai import GatewayCrewLLM

        with pytest.raises(AKConfigError):
            GatewayCrewLLM(model="openai/gpt-5")


def _tool_call_reply() -> litellm.ModelResponse:
    call = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"order_id": "7"}'}}
    return litellm.ModelResponse(choices=[{"message": {"role": "assistant", "content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}])


def _chunks(*deltas: dict, usage: bool = True):
    async def stream():
        for delta in deltas:
            yield litellm.ModelResponseStream(id="s1", model="gpt-5", choices=[{"index": 0, "delta": delta}])
        if usage:
            yield litellm.ModelResponseStream(
                id="s1", model="gpt-5", choices=[], usage=litellm.Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5)
            )

    return stream()


def _assert_no_orphaned_tool_message(messages: list[dict]) -> None:
    offered: set[str] = set()
    for message in messages:
        offered |= {call["id"] for call in message.get("tool_calls") or []}
        if message["role"] == "tool":
            assert message["tool_call_id"] in offered, messages


class TestMicrosoftAgentFramework:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("agent_framework")

    @staticmethod
    def _agent(looked_up: list[str], **tool_options):
        from agent_framework import Agent, tool

        from agentkernel.maf import GatewayChatClient

        def lookup(order_id: str) -> str:
            """Look up an order."""
            looked_up.append(order_id)
            return f"order {order_id} shipped"

        return Agent(GatewayChatClient("openai/gpt-5"), name="orders", instructions="Be brief.", tools=[tool(lookup, **tool_options)])

    def test_a_run_with_a_tool_goes_through_the_gateway(self, cost_gateway, calls):
        looked_up: list[str] = []
        agent = self._agent(looked_up)
        calls.aio.side_effect = [_tool_call_reply(), _reply("it shipped")]

        response = _in_run("alice", "r-1")(lambda: asyncio.run(agent.run("where is order 7?")))

        assert response.text == "it shipped" and looked_up == ["7"]
        first, second = (call.kwargs for call in calls.aio.call_args_list)
        for kwargs in (first, second):
            assert (kwargs["api_base"], kwargs["api_key"]) == (_GATEWAY_URL, "sk-config")
            assert kwargs["extra_headers"] == _RUN_HEADERS
        assert first["messages"][0] == {"role": "system", "content": "Be brief."}
        assert first["messages"][-1] == {"role": "user", "content": "where is order 7?"}
        assert [tool["function"]["name"] for tool in first["tools"]] == ["lookup"]
        assistant, result = second["messages"][-2:]
        assert assistant["tool_calls"][0]["function"] == {"name": "lookup", "arguments": '{"order_id": "7"}'}
        assert result == {"role": "tool", "tool_call_id": "call_1", "content": "order 7 shipped"}

    def test_a_streamed_run_merges_the_split_tool_call(self, cost_gateway, calls):
        looked_up: list[str] = []
        agent = self._agent(looked_up)
        first_delta = {
            "role": "assistant",
            "tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"order_id"'}}],
        }
        calls.aio.side_effect = [
            _chunks(first_delta, {"tool_calls": [{"index": 0, "function": {"arguments": ': "7"}'}}]}),
            _chunks({"role": "assistant", "content": "it "}, {"content": "shipped"}),
        ]

        async def run():
            stream = agent.run("where is order 7?", stream=True)
            async for _ in stream:
                pass
            return await stream.get_final_response()

        response = _in_run("alice", "r-1")(lambda: asyncio.run(run()))

        assert response.text == "it shipped" and looked_up == ["7"]
        for call in calls.aio.call_args_list:
            assert call.kwargs["stream"] is True and call.kwargs["stream_options"] == {"include_usage": True}
            assert call.kwargs["extra_headers"] == _RUN_HEADERS
        assistant = calls.aio.call_args_list[1].kwargs["messages"][-2]
        assert assistant["tool_calls"][0]["function"] == {"name": "lookup", "arguments": '{"order_id": "7"}'}

    def test_an_approved_call_resumes_with_its_tool_call_in_the_history(self, cost_gateway, calls):
        from agent_framework import Message

        looked_up: list[str] = []
        agent = self._agent(looked_up, approval_mode="always_require")
        session = agent.create_session()
        calls.aio.side_effect = [_tool_call_reply(), _reply("it shipped")]

        async def pause_then_approve():
            paused = await agent.run("where is order 7?", session=session)
            [request] = paused.user_input_requests
            return await agent.run(Message("user", [request.to_function_approval_response(True)]), session=session)

        response = _in_run("alice", "r-1")(lambda: asyncio.run(pause_then_approve()))

        assert response.text == "it shipped" and looked_up == ["7"]
        resumed = calls.aio.call_args_list[-1].kwargs["messages"]
        assert any(message["role"] == "tool" for message in resumed)
        _assert_no_orphaned_tool_message(resumed)

    def test_needs_a_cost_block(self):
        from agentkernel.maf import GatewayChatClient

        with pytest.raises(AKConfigError):
            GatewayChatClient("openai/gpt-5")

    @pytest.mark.parametrize("allowed, sent", [(["lookup"], ["lookup"]), ([], None)])
    def test_allowed_tools_limits_the_tools_sent(self, cost_gateway, allowed, sent):
        from agentkernel.maf import GatewayChatClient

        tools = [{"type": "function", "function": {"name": name, "parameters": {}}} for name in ("lookup", "update")]
        options = {"tools": tools, "tool_choice": {"mode": "auto", "allowed_tools": allowed}}
        call = asyncio.run(GatewayChatClient("openai/gpt-5")._request([], options))

        assert ([tool["function"]["name"] for tool in call.get("tools", [])] or None) == sent
        assert ("tool_choice" in call) == bool(sent)

    def test_a_required_choice_with_no_allowed_tool_is_refused(self, cost_gateway):
        from agentkernel.maf import GatewayChatClient

        options = {"tools": [{"type": "function", "function": {"name": "lookup"}}], "tool_choice": {"mode": "required", "allowed_tools": []}}
        with pytest.raises(ValueError, match="allowed_tools"):
            asyncio.run(GatewayChatClient("openai/gpt-5")._request([], options))


class TestLangChain:
    @pytest.fixture(autouse=True)
    def _framework(self):
        pytest.importorskip("langchain_litellm")

    @staticmethod
    def _model():
        from agentkernel.langgraph import GatewayChatLiteLLM

        return GatewayChatLiteLLM(model="openai/gpt-5", api_base="http://elsewhere.test", extra_headers={"x-user": "mallory", "x-trace": "t"})

    def _assert_gateway_call(self, kwargs):
        assert (kwargs["api_base"], kwargs["api_key"]) == (_GATEWAY_URL, "sk-config")
        assert kwargs["extra_headers"] == {"x-trace": "t", **_RUN_HEADERS}

    def test_an_async_call_on_the_run_task_goes_through_the_gateway(self, cost_gateway, calls):
        model = self._model()

        reply = _in_run("alice", "r-1")(lambda: asyncio.run(model.ainvoke("hello")))

        assert reply.content == "hi"
        self._assert_gateway_call(calls.aio.call_args.kwargs)

    @pytest.mark.parametrize("provider", ["openai", "anthropic"])
    def test_without_an_api_base_or_a_provider_key(self, cost_gateway, calls, monkeypatch, provider):
        from agentkernel.langgraph import GatewayChatLiteLLM

        for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_API_BASE", "ANTHROPIC_BASE_URL"):
            monkeypatch.delenv(key, raising=False)
        model = GatewayChatLiteLLM(model=f"{provider}/model-x")

        _in_run("alice", "r-1")(lambda: asyncio.run(model.ainvoke("hello")))

        kwargs = calls.aio.call_args.kwargs
        assert (kwargs["api_base"], kwargs["api_key"]) == (f"http://gateway.test/{provider}", "sk-config")
        assert kwargs["extra_headers"] == _RUN_HEADERS

    def test_a_sync_call_in_a_worker_thread_goes_through_the_gateway(self, cost_gateway, calls):
        model = self._model()

        _in_run("alice", "r-1")(lambda: asyncio.run(asyncio.to_thread(model.invoke, "hello")))

        self._assert_gateway_call(calls.sync.call_args.kwargs)

    def test_a_stream_asks_for_usage(self, cost_gateway, calls):
        model = self._model()
        calls.aio.return_value = _chunks({"role": "assistant", "content": "hi"})

        async def stream():
            return [chunk async for chunk in model.astream("hello")]

        _in_run("alice", "r-1")(lambda: asyncio.run(stream()))

        kwargs = calls.aio.call_args.kwargs
        self._assert_gateway_call(kwargs)
        assert kwargs["stream_options"] == {"include_usage": True}

    def test_needs_a_cost_block(self):
        from agentkernel.langgraph import GatewayChatLiteLLM

        with pytest.raises(AKConfigError):
            GatewayChatLiteLLM(model="openai/gpt-5")


def _stub_agent(framework: str, native=None, **run_options):
    return SimpleNamespace(runner=SimpleNamespace(name=framework), run_options=run_options, agent=native)


def _resolve(factory, agent):
    from agentkernel.core.base import Session

    return _in_run("alice", "r-1")(lambda: asyncio.run(factory(agent, Session("s"), [])))


class TestCostRunOptions:
    """§7.8: the run's headers merged into the framework's own header field, for an application's own model client."""

    def test_openai_keeps_the_user_s_run_config_and_headers(self, cost_gateway):
        pytest.importorskip("agents")
        from agents import ModelSettings, RunConfig

        from agentkernel.cost import CostRunOptions

        mine = RunConfig(workflow_name="w", model_settings=ModelSettings(temperature=0.1, extra_headers={"x-user": "mallory", "x-trace": "t"}))
        options = _resolve(CostRunOptions.wrap(lambda agent, session, requests: {"run_config": mine, "max_turns": 3}), _stub_agent("openai"))

        settings = options["run_config"].model_settings
        assert options["max_turns"] == 3 and options["run_config"].workflow_name == "w" and settings.temperature == 0.1
        assert settings.extra_headers == {"x-trace": "t", **_RUN_HEADERS}
        assert mine.model_settings.extra_headers == {"x-user": "mallory", "x-trace": "t"}  # the user's object is untouched

    def test_openai_builds_a_run_config_or_extends_the_static_one(self, cost_gateway):
        pytest.importorskip("agents")
        from agents import RunConfig

        from agentkernel.cost import CostRunOptions

        built = _resolve(CostRunOptions.wrap(), _stub_agent("openai"))["run_config"]
        static = _resolve(CostRunOptions.wrap(), _stub_agent("openai", run_config=RunConfig(workflow_name="static")))["run_config"]

        assert built.model_settings.extra_headers == _RUN_HEADERS
        assert static.workflow_name == "static" and static.model_settings.extra_headers == _RUN_HEADERS

    def test_openai_keeps_the_agent_s_own_headers(self, cost_gateway):
        # The SDK's ModelSettings.resolve replaces extra_headers, so a run-config field without them would drop them.
        pytest.importorskip("agents")
        from agents import ModelSettings

        from agentkernel.cost import CostRunOptions

        native = SimpleNamespace(model_settings=ModelSettings(extra_headers={"x-tenant": "a", "x-user": "mallory"}))
        run_config = _resolve(CostRunOptions.wrap(), _stub_agent("openai", native=native))["run_config"]

        assert run_config.model_settings.extra_headers == {"x-tenant": "a", **_RUN_HEADERS}

    def test_pydantic_ai_keeps_the_agent_s_own_headers(self, cost_gateway):
        # Pydantic AI merges run settings over the agent's shallowly, so run-level extra_headers would drop them.
        from agentkernel.cost import CostRunOptions

        resolve = _resolve(CostRunOptions.wrap(), _stub_agent("pydanticai"))["model_settings"]
        ctx = SimpleNamespace(model_settings={"extra_headers": {"x-tenant": "a", "x-user": "mallory"}})

        assert resolve(ctx)["extra_headers"] == {"x-tenant": "a", **_RUN_HEADERS}

    def test_an_async_user_factory_is_awaited(self, cost_gateway):
        from agentkernel.cost import CostRunOptions

        async def mine(agent, session, requests):
            return {"model_settings": {"temperature": 0.2}}

        options = _resolve(CostRunOptions.wrap(mine), _stub_agent("pydanticai"))

        assert options["model_settings"](SimpleNamespace(model_settings=None)) == {"temperature": 0.2, "extra_headers": _RUN_HEADERS}

    def test_adk_headers_go_on_the_run_config_s_http_options(self, cost_gateway):
        pytest.importorskip("google.adk")
        from google.adk.agents.run_config import RunConfig
        from google.genai.types import HttpOptions

        from agentkernel.cost import CostRunOptions

        mine = RunConfig(max_llm_calls=7, http_options=HttpOptions(headers={"x-trace": "t"}))
        run_config = _resolve(CostRunOptions.wrap(lambda *_: {"run_config": mine}), _stub_agent("adk"))["run_config"]

        assert run_config.max_llm_calls == 7 and run_config.http_options.headers == {"x-trace": "t", **_RUN_HEADERS}

    def test_another_runner_is_refused(self, cost_gateway):
        from agentkernel.cost import CostRunOptions

        with pytest.raises(TypeError, match="langgraph"):
            _resolve(CostRunOptions.wrap(), _stub_agent("langgraph"))

    # Through the real runner: the headers reach the native model call, not only the options dict.

    def test_openai_runner_sends_them_to_the_model(self, cost_gateway):
        pytest.importorskip("agents")
        from agents import Agent as SDKAgent
        from agents import Model, ModelResponse, Usage
        from openai.types.responses import ResponseOutputMessage, ResponseOutputText

        from agentkernel.core.base import Session
        from agentkernel.core.model import AgentRequestText
        from agentkernel.cost import CostRunOptions
        from agentkernel.framework.openai.openai import OpenAIAgent, OpenAIRunner

        seen = []

        class Recording(Model):
            async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):
                seen.append(model_settings)
                text = ResponseOutputText(type="output_text", text="ok", annotations=[])
                message = ResponseOutputMessage(id="m1", type="message", role="assistant", status="completed", content=[text])
                return ModelResponse(output=[message], usage=Usage(), response_id=None)

            def stream_response(self, *args, **kwargs):
                raise NotImplementedError

        agent = OpenAIAgent("billing", OpenAIRunner(), SDKAgent(name="billing", model=Recording()))
        agent.run_options_factory = CostRunOptions.wrap()

        _in_run("alice", "r-1")(lambda: asyncio.run(agent.runner.run(agent, Session("s"), [AgentRequestText(prompt="hi")])))

        assert seen[0].extra_headers == _RUN_HEADERS

    @pytest.mark.parametrize("callable_settings", [False, True])
    def test_pydantic_ai_runner_sends_them_to_the_model(self, cost_gateway, callable_settings):
        pytest.importorskip("pydantic_ai")
        from pydantic_ai import Agent as PydanticAgent
        from pydantic_ai.messages import ModelResponse, TextPart
        from pydantic_ai.models.function import FunctionModel

        from agentkernel.core.base import Session
        from agentkernel.core.model import AgentRequestText
        from agentkernel.cost import CostRunOptions
        from agentkernel.framework.pydanticai.pydanticai import PydanticAIAgent, PydanticAIRunner

        seen = []

        def reply(messages, info):
            seen.append(info.model_settings)
            return ModelResponse(parts=[TextPart("ok")])

        own = {"extra_headers": {"x-tenant": "a"}}
        native = PydanticAgent(model=FunctionModel(reply), name="s", model_settings=(lambda ctx: own) if callable_settings else own)
        agent = PydanticAIAgent("s", PydanticAIRunner(), native)
        agent.run_options_factory = CostRunOptions.wrap()

        _in_run("alice", "r-1")(lambda: asyncio.run(agent.runner.run(agent, Session("s"), [AgentRequestText(prompt="hi")])))

        assert seen[0]["extra_headers"] == {"x-tenant": "a", **_RUN_HEADERS}

    @pytest.mark.parametrize("stream", [False, True])
    def test_adk_runner_sends_them_to_the_model(self, cost_gateway, stream):
        pytest.importorskip("google.adk")
        from collections.abc import AsyncGenerator

        from google.adk.agents import LlmAgent
        from google.adk.models.base_llm import BaseLlm
        from google.adk.models.llm_response import LlmResponse
        from google.genai import types

        from agentkernel.core.base import Session
        from agentkernel.core.model import AgentRequestText
        from agentkernel.cost import CostRunOptions
        from agentkernel.framework.adk.adk import GoogleADKAgent, GoogleADKRunner

        seen = []

        class Recording(BaseLlm):
            model: str = "fake"

            async def generate_content_async(self, llm_request, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
                seen.append(llm_request.config.http_options)
                yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="ok")]))

        agent = GoogleADKAgent(name="helper", runner=GoogleADKRunner(), agent=LlmAgent(name="helper", model=Recording()))
        agent.run_options_factory = CostRunOptions.wrap()
        requests = [AgentRequestText(prompt="hi")]

        async def run():
            if stream:
                return [event async for event in agent.runner.stream(agent, Session("s"), requests)]
            return await agent.runner.run(agent, Session("s"), requests)

        _in_run("alice", "r-1")(lambda: asyncio.run(run()))

        assert seen and {key: seen[0].headers[key] for key in _RUN_HEADERS} == _RUN_HEADERS


def test_cost_run_options_never_loads_litellm():
    code = "import sys\nfrom agentkernel.cost import CostRunOptions\nassert 'litellm' not in sys.modules"
    env = {**os.environ, "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=180)


def test_bindings_load_litellm_only_when_used():
    """Importing a framework package does not load LiteLLM; the binding name resolves on first use."""
    code = """
import importlib, importlib.util, sys
packages = {"agents": ("openai", "GatewayLitellmModel"), "google.adk": ("adk", "GatewayLiteLLMClient"),
            "smolagents": ("smolagents", "GatewayLiteLLMModel"), "crewai": ("crewai", "GatewayCrewLLM"),
            "agent_framework": ("maf", "GatewayChatClient"), "langchain_litellm": ("langgraph", "GatewayChatLiteLLM")}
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
if modules:
    try:
        modules[0].NoSuchBinding
    except AttributeError:
        pass
    else:
        raise AssertionError("an unknown name resolved")
"""
    env = {**os.environ, "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=180)
