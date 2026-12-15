"""The LangChain / LangGraph binding (#954, spec.md "Framework bindings"): ``GatewayChatLiteLLM`` sends langchain-litellm's
calls through ``GatewayLiteLLM``, per call, as the user of the run."""

import asyncio
import contextvars
import subprocess
import sys

import pytest

pytest.importorskip("langchain_litellm")
pytest.importorskip("langgraph")

from langchain_core.messages import HumanMessage  # noqa: E402
from langgraph.graph import END, START, MessagesState, StateGraph  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.cost.client import GatewayLiteLLMModule  # noqa: E402
from agentkernel.framework.langgraph.cost import GatewayChatLiteLLM  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"


def _model() -> GatewayChatLiteLLM:
    return GatewayChatLiteLLM(model="m", api_key="sk-framework", api_base="http://provider.example")


def _graph(model: GatewayChatLiteLLM | None = None):
    model = model or _model()

    async def call(state: MessagesState):
        return {"messages": [await model.ainvoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("model", call)
    builder.add_edge(START, "model")
    builder.add_edge("model", END)
    return builder.compile(name="assistant")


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


class TestTheCallGoesThroughTheGateway:
    def test_the_call_is_the_users_built_from_the_run(self, gateway_cost):
        reply = _as(ALICE, lambda: _model().invoke([HumanMessage("hi")]))

        call = gateway_cost.calls[0]
        assert reply.content == "ok"
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"
        assert "sk-framework" not in call.values() and "http://provider.example" not in call.values()

    def test_a_stream_goes_through_the_gateway_and_asks_for_usage(self, gateway_cost):
        gateway_cost.reply(text="hello there")
        chunks = _as(ALICE, lambda: list(_model().stream([HumanMessage("hi")])))

        assert "".join(chunk.content for chunk in chunks) == "hello there"
        assert gateway_cost.calls[0]["stream"] is True and gateway_cost.calls[0]["stream_options"]["include_usage"] is True

    @pytest.mark.asyncio
    async def test_a_graph_run_goes_through_the_gateway(self, gateway_cost):
        _in_run(ALICE)
        state = await _graph().ainvoke({"messages": [HumanMessage("hi")]})

        assert state["messages"][-1].content == "ok"
        assert gateway_cost.calls[0]["api_key"] == gateway_cost.key_of(ALICE_ID)

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        graph = _graph()

        async def run(principal):
            _in_run(principal)
            await graph.ainvoke({"messages": [HumanMessage("hi")]})

        await asyncio.gather(run(ALICE), run(BOB))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    def test_a_copy_or_a_tool_binding_keeps_the_gateway(self):
        model = _model()

        assert isinstance(model.client, GatewayLiteLLMModule)
        assert isinstance(model.model_copy().client, GatewayLiteLLMModule)
        assert isinstance(model.bind_tools([]).bound.client, GatewayLiteLLMModule)


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.langgraph.langgraph import LangGraphModule

        gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            LangGraphModule([_graph()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})


class TestTheExport:
    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.langgraph as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayChatLiteLLM"
        subprocess.run([sys.executable, "-c", code], check=True)
