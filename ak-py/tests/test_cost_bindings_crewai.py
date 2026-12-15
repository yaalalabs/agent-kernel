"""The CrewAI binding (#954, spec.md "Framework bindings"): ``GatewayCrewLLM`` sends CrewAI's LiteLLM calls through
``GatewayLiteLLM``, per call, as the user of the run.

CrewAI conflicts with the `test` extra, so this suite runs only where CrewAI is installed beside it, as the other CrewAI
suites do.
"""

import asyncio
import contextvars
import copy
import subprocess
import sys
from typing import Any

import pytest

pytest.importorskip("crewai")
pytest.importorskip("litellm")

from crewai import Agent as CrewAgent  # noqa: E402
from crewai import Crew, Task  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.cost.client import GatewayLiteLLMModule  # noqa: E402
from agentkernel.framework.crewai.cost import GatewayCrewLLM  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"
MESSAGES = [{"role": "user", "content": "hi"}]


def _llm(model: str = "m", **kwargs) -> GatewayCrewLLM:
    return GatewayCrewLLM(model=model, api_key="sk-framework", **kwargs)


def _native(llm: GatewayCrewLLM | None = None) -> CrewAgent:
    return CrewAgent(role="assistant", goal="Help", backstory="Helps.", llm=llm or _llm())


def _in_run(principal: Principal, session_id: str = "s1") -> None:
    """Makes a run current in this context, as Runtime does."""
    session = Session(session_id)
    session._publish_run(principal, None, "req-1")
    Session.current_session.set(session)
    Agent.current_agent.set(type("FakeAgent", (), {"name": "assistant"})())


def _as(principal: Principal, call):
    """Runs ``call`` in a context of its own, so the run never leaks into the test thread's."""

    def run():
        _in_run(principal)
        return call()

    return contextvars.copy_context().run(run)


def _kickoff(native: CrewAgent) -> str:
    crew = Crew(agents=[native], tasks=[Task(description="Say hi", expected_output="A greeting", agent=native)])
    return str(crew.kickoff())


class TestTheCallGoesThroughTheGateway:
    def test_a_crew_run_is_the_users_built_from_the_run(self, gateway_cost):
        gateway_cost.reply(text="Final Answer: ok")

        assert _as(ALICE, lambda: _kickoff(_native())) == "ok"
        call = gateway_cost.calls[0]
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"
        assert "sk-framework" not in call.values()

    def test_a_model_crewai_would_send_to_a_native_sdk_still_goes_through_the_gateway(self, gateway_cost):
        llm = _llm("gpt-4o")
        _as(ALICE, lambda: llm.call(MESSAGES))

        assert type(llm) is GatewayCrewLLM and llm.is_litellm is True
        assert gateway_cost.calls[0]["model"] == "gw/gpt-4o"

    def test_a_stream_goes_through_the_gateway_and_asks_for_usage(self, gateway_cost):
        gateway_cost.reply(text="hello there")

        assert _as(ALICE, lambda: _llm(stream=True).call(MESSAGES)) == "hello there"
        assert gateway_cost.calls[0]["stream"] is True and gateway_cost.calls[0]["stream_options"]["include_usage"] is True

    @pytest.mark.asyncio
    async def test_the_async_calls_go_through_the_gateway(self, gateway_cost):
        _in_run(ALICE)
        gateway_cost.reply(text="first")
        gateway_cost.reply(text="second answer")

        assert await _llm().acall(MESSAGES) == "first"
        assert await _llm(stream=True).acall(MESSAGES) == "second answer"
        assert [call["api_key"] for call in gateway_cost.calls] == [gateway_cost.key_of(ALICE_ID)] * 2

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        llm = _llm()
        gateway_cost.reply(text="Final Answer: ok")
        gateway_cost.reply(text="Final Answer: ok")

        # As Agent Kernel runs CrewAI: kickoff_async, on a worker thread in a copy of the run's context.
        await asyncio.gather(*(asyncio.to_thread(_as, principal, lambda: _kickoff(_native(llm))) for principal in (ALICE, BOB)))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    @pytest.mark.parametrize("copier", [copy.copy, copy.deepcopy], ids=["copy", "deepcopy"])
    def test_a_copy_keeps_the_gateway(self, gateway_cost, copier):
        copied = copier(_llm())
        _as(ALICE, lambda: copied.call(MESSAGES))

        assert type(copied) is GatewayCrewLLM
        assert gateway_cost.calls[0]["api_key"] == gateway_cost.key_of(ALICE_ID)

    def test_the_handlers_read_the_stand_in(self):
        assert isinstance(GatewayCrewLLM._handle_non_streaming_response.__globals__["litellm"], GatewayLiteLLMModule)


class Answer(BaseModel):
    value: int


class TestStructuredOutputIsRefused:
    """CrewAI sends structured output through instructor over litellm.completion itself, around the gateway (#954)."""

    def test_a_response_model_call_is_refused_before_any_request(self, gateway_cost: Any) -> None:
        with pytest.raises(ValueError, match="structured output"):
            _as(ALICE, lambda: _llm().call(MESSAGES, response_model=Answer))
        assert gateway_cost.calls == [] and gateway_cost.key_of(ALICE_ID) is None

    def test_the_async_call_too(self, gateway_cost: Any) -> None:
        with pytest.raises(ValueError, match="structured output"):
            _as(ALICE, lambda: asyncio.run(_llm().acall(MESSAGES, response_model=Answer)))
        assert gateway_cost.calls == []

    def test_a_plain_call_still_goes_through(self, gateway_cost: Any) -> None:
        assert _as(ALICE, lambda: _llm().call(MESSAGES)) == "ok"

    @pytest.mark.parametrize("option", ["output_pydantic", "output_json"])
    def test_a_module_asking_for_structured_output_with_cost_on_is_refused(
        self, gateway_cost: Any, monkeypatch: pytest.MonkeyPatch, option: str
    ) -> None:
        from agentkernel.core.config import AKConfig, _CostConfig
        from agentkernel.framework.crewai.crewai import CrewAIModule

        cost = _CostConfig.model_validate({"gateway": {"type": "litellm", "base_url": "http://gateway.localhost:4000"}})
        monkeypatch.setattr(AKConfig.get(), "cost", cost)
        with Runtime(InMemorySessionStore()):
            CrewAIModule([_native()], **{option: {"assistant": Answer}})
            _, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        # The adapter's usual failed-run reply: the refusal's text, and nothing sent.
        assert "structured output can't be used with cost management" in body["result"] and gateway_cost.calls == []


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.crewai.crewai import CrewAIModule

        for _ in range(20):
            gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            CrewAIModule([_native()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})
        # CrewAI retries a failed task (only litellm's own errors skip its retry), so a refusal is repeated first: 9
        # refused calls at CrewAI 1.15.28's defaults, none of them spent.
        assert len(gateway_cost.calls) > 1


class TestTheExport:
    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.crewai as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayCrewLLM"
        subprocess.run([sys.executable, "-c", code], check=True)
