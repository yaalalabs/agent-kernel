"""The Microsoft Agent Framework binding (#954, spec.md "Framework bindings"): ``GatewayChatClient`` is a MAF chat client
that sends each request through ``GatewayLiteLLM``, per call, as the user of the run."""

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("agent_framework")
pytest.importorskip("litellm")

from agent_framework import Agent as MAFNativeAgent  # noqa: E402
from agent_framework import Content, Message  # noqa: E402
from agent_framework import tool as maf_tool  # noqa: E402

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.chat_service import ChatService  # noqa: E402
from agentkernel.core.model import BaseRunRequest, Principal  # noqa: E402
from agentkernel.core.runtime import Runtime  # noqa: E402
from agentkernel.core.session.in_memory import InMemorySessionStore  # noqa: E402
from agentkernel.cost import GatewayLiteLLM  # noqa: E402
from agentkernel.framework.maf.cost import GatewayChatClient  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"


@maf_tool
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


def _native(client: GatewayChatClient | None = None, tools=None) -> MAFNativeAgent:
    return MAFNativeAgent(client or GatewayChatClient("m"), name="assistant", instructions="Help.", tools=tools)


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
        response = await _native().run("hi")

        call = gateway_cost.calls[0]
        assert response.text == "ok"
        assert (call["model"], call["api_base"]) == ("gw/m", gateway_cost.GATEWAY_BASE)
        assert call["api_key"] == gateway_cost.key_of(ALICE_ID)
        assert call["extra_headers"]["x-ak-session-id"] == "s1" and call["extra_headers"]["x-ak-request-id"] == "req-1"
        assert call["messages"] == [{"role": "system", "content": "Help."}, {"role": "user", "content": "hi"}]

    @pytest.mark.asyncio
    async def test_a_tool_call_runs_the_tool_and_sends_its_result_back(self, gateway_cost):
        _in_run(ALICE)
        gateway_cost.reply(calls=[("call-1", "add", json.dumps({"a": 2, "b": 3}))])
        gateway_cost.reply(text="it is 5")

        response = await _native(tools=[add]).run("add 2 and 3")

        first, second = gateway_cost.calls
        assert response.text == "it is 5"
        assert first["tools"][0]["function"]["name"] == "add"
        assert second["messages"][-2]["tool_calls"] == [
            {"id": "call-1", "type": "function", "function": {"name": "add", "arguments": '{"a": 2, "b": 3}'}}
        ]
        assert second["messages"][-1] == {"role": "tool", "tool_call_id": "call-1", "content": "5"}
        assert second["messages"][-2]["content"] is None

    @pytest.mark.parametrize("mode", ["auto", "required"])
    def test_allowed_tools_limits_the_tools_sent(self, mode: str) -> None:
        @maf_tool
        def other(a: int) -> int:
            """Another tool."""
            return a

        kwargs = GatewayChatClient._kwargs_of({"tools": [add, other], "tool_choice": {"mode": mode, "allowed_tools": ["add"]}})
        assert [tool["function"]["name"] for tool in kwargs["tools"]] == ["add"]
        assert kwargs["tool_choice"] == mode and "allowed_tools" not in kwargs

    @pytest.mark.parametrize(
        "choice", [{"mode": "required", "allowed_tools": []}, {"mode": "required", "required_function_name": "add", "allowed_tools": []}]
    )
    def test_a_required_tool_choice_that_leaves_no_tools_is_refused(self, choice: dict) -> None:
        with pytest.raises(ValueError, match="no tool is left"):
            GatewayChatClient._kwargs_of({"tools": [add], "tool_choice": choice})

    def test_an_auto_tool_choice_that_leaves_no_tools_sends_none(self) -> None:
        kwargs = GatewayChatClient._kwargs_of({"tools": [add], "tool_choice": {"mode": "auto", "allowed_tools": []}})
        assert "tools" not in kwargs and "tool_choice" not in kwargs

    @pytest.mark.asyncio
    async def test_a_stream_stopped_early_closes_the_gateway_stream(self, gateway_cost, monkeypatch: pytest.MonkeyPatch) -> None:
        _in_run(ALICE)
        delta = SimpleNamespace(content="hel", tool_calls=None)
        chunk = SimpleNamespace(id="r1", model="m", usage=None, choices=[SimpleNamespace(finish_reason=None, delta=delta)])

        class _Chunks:
            closed = False

            def __aiter__(self) -> "_Chunks":
                return self

            async def __anext__(self) -> SimpleNamespace:
                return chunk  # never ends on its own

            async def aclose(self) -> None:
                self.closed = True

        chunks = _Chunks()

        async def acompletion(*args: Any, **kwargs: Any) -> _Chunks:
            return chunks

        monkeypatch.setattr(GatewayLiteLLM, "acompletion", acompletion)
        stream = GatewayChatClient("m")._stream([Message("user", [Content.from_text("hi")])], {})
        assert (await stream.__anext__()).text == "hel"
        await stream.aclose()
        assert chunks.closed

    def test_without_allowed_tools_every_tool_is_sent(self) -> None:
        kwargs = GatewayChatClient._kwargs_of({"tools": [add, {"type": "function", "function": {"name": "raw"}}], "tool_choice": "auto"})
        assert [tool["function"]["name"] for tool in kwargs["tools"]] == ["add", "raw"]

    @pytest.mark.asyncio
    async def test_a_model_named_in_the_options_wins(self, gateway_cost):
        _in_run(ALICE)
        await _native().run("hi", options={"model": "other"})

        assert gateway_cost.calls[0]["model"] == "gw/other"

    @pytest.mark.asyncio
    async def test_a_streamed_tool_call_is_reassembled_from_its_fragments(self, gateway_cost):
        _in_run(ALICE)
        gateway_cost.reply(calls=[("call-1", "add", json.dumps({"a": 2, "b": 3}))])
        gateway_cost.reply(text="it is 5")

        stream = _native(tools=[add]).run("add 2 and 3", stream=True)
        texts = [update.text async for update in stream]
        response = await stream.get_final_response()

        assert "".join(texts) == "it is 5" and response.text == "it is 5"
        assert all(call["stream"] is True and call["stream_options"]["include_usage"] is True for call in gateway_cost.calls)
        assert gateway_cost.calls[1]["messages"][-1] == {"role": "tool", "tool_call_id": "call-1", "content": "5"}

    @pytest.mark.asyncio
    async def test_two_concurrent_runs_never_share_a_key(self, gateway_cost):
        client = GatewayChatClient("m")

        async def run(principal):
            _in_run(principal)
            await _native(client).run("hi")

        await asyncio.gather(run(ALICE), run(BOB))

        assert {call["api_key"] for call in gateway_cost.calls} == {gateway_cost.key_of(ALICE_ID), gateway_cost.key_of(BOB_ID)}
        assert gateway_cost.key_of(ALICE_ID) != gateway_cost.key_of(BOB_ID)

    @pytest.mark.asyncio
    async def test_an_image_is_sent_as_an_image_part(self, gateway_cost):
        _in_run(ALICE)
        await _native().run(Message("user", [Content.from_text("what is this"), Content.from_data(data=b"abc", media_type="image/png")]))

        assert gateway_cost.calls[0]["messages"][-1]["content"] == [
            {"type": "text", "text": "what is this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}},
        ]

    @pytest.mark.asyncio
    async def test_content_it_cannot_send_is_refused_not_dropped(self, gateway_cost):
        _in_run(ALICE)
        with pytest.raises(ValueError, match="cannot send hosted_file content"):
            await _native().run(Message("user", [Content.from_hosted_file(file_id="file-1")]))
        assert gateway_cost.calls == []

    @pytest.mark.asyncio
    async def test_non_image_data_is_refused_not_sent_as_an_image(self, gateway_cost):
        _in_run(ALICE)
        with pytest.raises(ValueError, match="cannot send data content"):
            await _native().run(Message("user", [Content.from_data(data=b"%PDF", media_type="application/pdf")]))
        assert gateway_cost.calls == []


class TestAnApprovalRoundTrip:
    @pytest.mark.asyncio
    async def test_an_approved_call_is_sent_back_with_its_tool_call(self, gateway_cost):
        from agentkernel.core.model import AgentPausedReplyAny, AgentRequestText, ResumeDecision
        from agentkernel.core.paused_run import PausedRunState
        from agentkernel.framework.maf.maf import MAFAgent, MAFRunner

        refunded = []

        def refund(order_id: str) -> str:
            """Refund an order."""
            refunded.append(order_id)
            return f"refunded {order_id}"

        def build():
            native = MAFNativeAgent(
                GatewayChatClient("m"), name="refunds", instructions="x", tools=[maf_tool(refund, approval_mode="always_require")]
            )
            runner = MAFRunner()
            return runner, MAFAgent("refunds", runner, native)

        _in_run(ALICE)
        session = Session.current_session.get()
        gateway_cost.reply(calls=[("call-1", "refund", json.dumps({"order_id": "A1"}))])
        gateway_cost.reply(text="done")
        runner, agent = build()
        paused = await runner.run(agent, session, [AgentRequestText(prompt="refund please")])
        assert isinstance(paused, AgentPausedReplyAny) and refunded == []

        runner, agent = build()
        decisions = [ResumeDecision(id=i.id, status="approved") for i in paused.interruptions]
        reply = await runner.resume(agent, session, [], decisions, PausedRunState.get(session, paused.run_id))

        sent = gateway_cost.calls[-1]["messages"]
        assert refunded == ["A1"] and reply.response == "done"
        assert sent[-2]["role"] == "assistant" and sent[-2]["tool_calls"][0]["id"] == "call-1"
        assert sent[-1] == {"role": "tool", "tool_call_id": "call-1", "content": "refunded A1"}


class TestStructuredOutput:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("stream", [False, True], ids=["response", "stream"])
    async def test_a_response_format_is_sent_and_parsed(self, gateway_cost, stream):
        from pydantic import BaseModel

        class Answer(BaseModel):
            value: int

        _in_run(ALICE)
        gateway_cost.reply(text='{"value": 5}')
        options = {"response_format": Answer}
        if stream:
            response_stream = _native().run("five", stream=True, options=options)
            [_ async for _ in response_stream]
            response = await response_stream.get_final_response()
        else:
            response = await _native().run("five", options=options)

        assert gateway_cost.calls[0]["response_format"]["json_schema"]["name"] == "Answer"
        assert response.value == Answer(value=5)


class TestTheRefusalReachesTheCaller:
    def test_a_refusal_answers_with_the_gateways_status_and_message_key_redacted(self, gateway_cost):
        from agentkernel.framework.maf.maf import MAFModule

        gateway_cost.refuse()
        with Runtime(InMemorySessionStore()):
            MAFModule([_native()])
            status, body = ChatService().process_chat_request(BaseRunRequest(prompt="hi", session_id="s1", principal=ALICE))

        assert (status, body) == (429, {"error": "Budget exceeded for key [redacted]", "session_id": "s1"})


class TestTheExport:
    def test_importing_the_adapter_does_not_load_cost_management(self):
        code = "import sys, agentkernel.maf as m; assert 'agentkernel.cost.client' not in sys.modules; m.GatewayChatClient"
        subprocess.run([sys.executable, "-c", code], check=True)
