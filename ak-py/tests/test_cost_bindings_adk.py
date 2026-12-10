"""The google-adk binding (#954, spec.md "Framework bindings"): ``GatewayLiteLLMClient`` sends ADK's ``LiteLlm`` calls
through ``GatewayLiteLLM``, per call, as the user of the run."""

import asyncio
import contextvars
import subprocess
import sys

import pytest

pytest.importorskip("google.adk")
pytest.importorskip("litellm")

from google.adk.agents import LlmAgent  # noqa: E402
from google.adk.agents.run_config import RunConfig, StreamingMode  # noqa: E402
from google.adk.models.lite_llm import LiteLlm  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.framework.adk.cost import GatewayLiteLLMClient  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"


def _model() -> LiteLlm:
    return LiteLlm(model="m", llm_client=GatewayLiteLLMClient(), api_key="sk-framework")


def _native(model: LiteLlm | None = None) -> LlmAgent:
    return LlmAgent(name="assistant", instruction="Help.", model=model or _model())


def _in_run(principal: Principal, session_id: str = "s1") -> None:
    """Makes a run current in this task's context, as Runtime does."""
    session = Session(session_id)
    session._publish_run(principal, None, "req-1")
    Session.current_session.set(session)
    Agent.current_agent.set(type("FakeAgent", (), {"name": "assistant"})())


async def _run(native: LlmAgent, streaming: bool = False) -> str:
    """Runs the agent once through ADK's own runner; returns the final text."""
    runner = InMemoryRunner(agent=native, app_name="app")
    session = await runner.session_service.create_session(app_name="app", user_id="u")
    config = RunConfig(streaming_mode=StreamingMode.SSE if streaming else StreamingMode.NONE)
    text = ""
    message = types.Content(role="user", parts=[types.Part(text="hi")])
    async for event in runner.run_async(user_id="u", session_id=session.id, new_message=message, run_config=config):
        if event.content and event.content.parts and not event.partial:
            text = "".join(part.text or "" for part in event.content.parts)
    return text


class TestTheCallGoesThroughTheGateway:
    @pytest.mark.asyncio
    async def test_the_call_is_the_users_built_from_the_run(self, gateway_cost):
        _in_run(ALICE)
        assert await _run(_native()) == "ok"

        call = gateway_cost.calls[0]
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"
        assert call["messages"][-1]["content"] in ("hi", [{"type": "text", "text": "hi"}])

    @pytest.mark.asyncio
    async def test_a_stream_goes_through_the_gateway_and_asks_for_usage(self, gateway_cost):
        _in_run(ALICE)
        gateway_cost.reply(text="hello there")

        assert await _run(_native(), streaming=True) == "hello there"
        assert gateway_cost.calls[0]["stream"] is True and gateway_cost.calls[0]["stream_options"]["include_usage"] is True

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        model = _model()

        async def run(principal):
            _in_run(principal)
            await _run(_native(model))

        await asyncio.gather(run(ALICE), run(BOB))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    def test_the_sync_form_goes_through_the_gateway(self, gateway_cost):
        def call():
            _in_run(ALICE)
            GatewayLiteLLMClient().completion("m", [{"role": "user", "content": "hi"}], tools=None)

        contextvars.copy_context().run(call)  # the run stays out of the test thread's own context

        assert gateway_cost.calls[0]["api_key"] == gateway_cost.key_of(ALICE_ID) and gateway_cost.calls[0]["stream"] is False


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.adk.adk import GoogleADKModule

        gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            GoogleADKModule([_native()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})


class TestTheExport:
    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.adk as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayLiteLLMClient"
        subprocess.run([sys.executable, "-c", code], check=True)
