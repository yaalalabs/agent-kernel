"""The openai-agents binding (#954, spec.md "Framework bindings"): ``GatewayLitellmModel`` sends the SDK's own model call
through ``GatewayLiteLLM``, per call, as the user of the run."""

import asyncio
import subprocess
import sys

import pytest

pytest.importorskip("agents")
pytest.importorskip("litellm")

from agents import Agent as SDKAgent  # noqa: E402
from agents import Runner as SDKRunner  # noqa: E402
from agents.extensions.models.litellm_model import LitellmModel  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.cost.client import GatewayLiteLLMModule  # noqa: E402
from agentkernel.framework.openai.cost import GatewayLitellmModel  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"


def _native(model=None) -> SDKAgent:
    return SDKAgent(
        name="assistant", instructions="Help.", model=model or GatewayLitellmModel("m", api_key="sk-framework", base_url="http://provider.example")
    )


def _in_run(principal: Principal, session_id: str = "s1") -> None:
    """Makes a run current in this task's context, as Runtime does."""
    session = Session(session_id)
    session._publish_run(principal, None, "req-1")
    Session.current_session.set(session)
    Agent.current_agent.set(type("FakeAgent", (), {"name": "assistant"})())


class TestTheCallGoesThroughTheGateway:
    @pytest.mark.asyncio
    async def test_the_call_is_the_users_built_from_the_run(self, gateway_cost):
        _in_run(ALICE)
        result = await SDKRunner.run(_native(), "hi")

        call = gateway_cost.calls[0]
        assert result.final_output == "ok"
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"
        assert call["messages"][-1] == {"role": "user", "content": "hi"}

    @pytest.mark.asyncio
    async def test_the_frameworks_own_key_and_base_url_do_not_survive(self, gateway_cost):
        _in_run(ALICE)
        await SDKRunner.run(_native(), "hi")

        call = gateway_cost.calls[0]
        assert "sk-framework" not in call.values() and "base_url" not in call

    @pytest.mark.asyncio
    async def test_a_stream_goes_through_the_gateway_and_asks_for_usage(self, gateway_cost):
        _in_run(ALICE)
        gateway_cost.reply(text="hello there")
        streamed = SDKRunner.run_streamed(_native(), "hi")
        async for _ in streamed.stream_events():
            pass

        assert streamed.final_output == "hello there"
        assert gateway_cost.calls[0]["stream"] is True and gateway_cost.calls[0]["stream_options"]["include_usage"] is True

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        model = GatewayLitellmModel("m")

        async def run(principal):
            _in_run(principal)
            await SDKRunner.run(_native(model), "hi")

        await asyncio.gather(run(ALICE), run(BOB))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    @pytest.mark.asyncio
    async def test_a_plain_litellm_model_is_left_alone(self, gateway_cost):
        _in_run(ALICE)
        await SDKRunner.run(_native(LitellmModel("m", api_key="sk-framework")), "hi")

        assert gateway_cost.calls[0]["api_key"] == "sk-framework" and gateway_cost.key_of(ALICE_ID) is None


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.openai.openai import OpenAIModule

        gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            OpenAIModule([_native()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})
        assert len(gateway_cost.calls) == 1


class TestTheBindingFollowsTheInstalledSDK:
    def test_the_sdks_method_still_calls_the_module_litellm(self):
        # Fails when an openai-agents upgrade moves the call out of LitellmModel._fetch_response: the binding would
        # then send nothing through the gateway, so it refuses to import instead.
        assert "litellm" in LitellmModel._fetch_response.__code__.co_names
        assert GatewayLitellmModel._fetch_response.__code__ is LitellmModel._fetch_response.__code__

    def test_only_the_call_is_replaced(self):
        import litellm

        shim = GatewayLitellmModel._fetch_response.__globals__["litellm"]
        assert isinstance(shim, GatewayLiteLLMModule) and shim.types is litellm.types
        assert LitellmModel._fetch_response.__globals__["litellm"] is litellm

    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.openai as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayLitellmModel"
        subprocess.run([sys.executable, "-c", code], check=True)
