"""The smolagents binding (#954, spec.md "Framework bindings"): ``GatewayLiteLLMModel`` sends smolagents' model calls
through ``GatewayLiteLLM``, per call, as the user of the run."""

import asyncio
import contextvars
import json
import subprocess
import sys

import pytest

pytest.importorskip("smolagents")
pytest.importorskip("litellm")

from smolagents import ToolCallingAgent  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.cost.client import GatewayLiteLLMModule  # noqa: E402
from agentkernel.framework.smolagents.cost import GatewayLiteLLMModel  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"
FINAL = ("call-1", "final_answer", json.dumps({"answer": "ok"}))


def _model() -> GatewayLiteLLMModel:
    return GatewayLiteLLMModel(model_id="m", api_key="sk-framework", api_base="http://provider.example")


def _native(model: GatewayLiteLLMModel | None = None, **kwargs) -> ToolCallingAgent:
    return ToolCallingAgent(tools=[], model=model or _model(), name="assistant", max_steps=2, **kwargs)


def _in_run(principal: Principal, session_id: str = "s1") -> None:
    """Makes a run current in this context, as Runtime does."""
    session = Session(session_id)
    session._publish_run(principal, None, "req-1")
    Session.current_session.set(session)
    Agent.current_agent.set(type("FakeAgent", (), {"name": "assistant"})())


def _run_as(principal: Principal, native: ToolCallingAgent, **kwargs):
    """Runs the agent in a context of its own, so the run never leaks into the test thread's."""

    def run():
        _in_run(principal)
        result = native.run("hi", **kwargs)
        return list(result) if kwargs.get("stream") else result

    return contextvars.copy_context().run(run)


class TestTheCallGoesThroughTheGateway:
    def test_the_call_is_the_users_built_from_the_run(self, gateway_cost):
        gateway_cost.reply(calls=[FINAL])

        assert _run_as(ALICE, _native()) == "ok"
        call = gateway_cost.calls[0]
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"

    def test_the_models_own_key_and_base_do_not_survive(self, gateway_cost):
        gateway_cost.reply(calls=[FINAL])
        _run_as(ALICE, _native())

        call = gateway_cost.calls[0]
        assert "sk-framework" not in call.values() and "http://provider.example" not in call.values()

    def test_a_stream_goes_through_the_gateway_and_asks_for_usage(self, gateway_cost):
        gateway_cost.reply(calls=[FINAL])
        _run_as(ALICE, _native(stream_outputs=True), stream=True)

        call = gateway_cost.calls[0]
        assert call["stream"] is True and call["stream_options"]["include_usage"] is True
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        model = _model()
        gateway_cost.reply(calls=[FINAL])
        gateway_cost.reply(calls=[FINAL])

        # As Agent Kernel runs smolagents: on a worker thread, in a copy of the run's context.
        await asyncio.gather(*(asyncio.to_thread(_run_as, principal, _native(model)) for principal in (ALICE, BOB)))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    def test_the_client_is_the_stand_in(self):
        assert isinstance(_model().client, GatewayLiteLLMModule)

    def test_a_client_of_its_own_is_refused(self) -> None:
        with pytest.raises(ValueError, match="client"):
            GatewayLiteLLMModel(model_id="m", client=object())


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.smolagents.smolagents import SmolagentsModule

        gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            SmolagentsModule([_native()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})


class TestTheExport:
    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.smolagents as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayLiteLLMModel"
        subprocess.run([sys.executable, "-c", code], check=True)
