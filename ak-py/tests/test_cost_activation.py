"""Cost management switched on by a cost block (#954, spec.md "Cost manager" and "Agent Kernel's own calls"): built at
startup, and Agent Kernel's own LLM calls (attachment descriptions, analyze_attachments, thread naming) sent through
the gateway client as the right user. Without the block nothing changes."""

import asyncio
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from agentkernel.api.http import RESTAPI
from agentkernel.core.config import AKConfig, _CostConfig, _ThreadStoreConfig
from agentkernel.core.model import Principal
from agentkernel.core.multimodal.hooks import MultimodalPreHook
from agentkernel.core.util.error_util import GatewayError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import CostManager, GatewayCapabilities, GatewayLiteLLM, LLMGateway
from agentkernel.cost.model import Attribution
from agentkernel.integration.thread import naming as naming_module
from agentkernel.integration.thread.manager import ConversationThreadManager
from agentkernel.integration.thread.naming import ThreadNamingStrategy
from agentkernel.integration.thread.recorder import ThreadRecorder
from agentkernel.integration.thread.store.in_memory import InMemoryThreadStore
from agentkernel.pipeline.agent_runner import AgentRunner

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
GATEWAY = f"{__name__}._Gateway"


class _Gateway(LLMGateway):
    capabilities = GatewayCapabilities(user_keys=True)

    def route(self, model: str) -> tuple[str, str]:
        return model, self._config.base_url

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        return {}

    def error_from(self, error: Exception) -> GatewayError | None:
        return None


def _response(content: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class _Client:
    """Stands in for GatewayLiteLLM: records what Agent Kernel's own calls send it."""

    def __init__(self, reply: str = "through the gateway", error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.reply, self.error = reply, error

    def completion(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return _response(self.reply)

    async def acompletion(self, **kwargs: Any) -> SimpleNamespace:
        return self.completion(**kwargs)


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    CostManager.reset()
    yield
    CostManager.reset()


@pytest.fixture
def cost_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AKConfig.get(), "cost", _CostConfig.model_validate({"gateway": {"type": GATEWAY, "base_url": "http://gw:4000"}}))


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    client = _Client()
    monkeypatch.setattr(GatewayLiteLLM, "if_enabled", classmethod(lambda cls: client))
    return client


class TestStartup:
    def test_the_rest_app_builds_cost_management_before_serving(self, cost_on: None) -> None:
        RESTAPI.build_app(handlers=[])
        assert CostManager._instance is not None

    def test_a_block_that_cannot_be_built_stops_the_app(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(AKConfig.get(), "cost", _CostConfig.model_validate({"gateway": {"type": "no.such.Gateway", "base_url": "http://gw"}}))
        with pytest.raises(AKConfigError):
            RESTAPI.build_app(handlers=[])

    def test_without_a_block_nothing_is_built(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        RESTAPI.build_app(handlers=[])
        AgentRunner._build_cost()
        assert CostManager._instance is None

    def test_the_agent_runner_builds_it(self, cost_on: None) -> None:
        AgentRunner._build_cost()
        assert CostManager._instance is not None

    def test_the_agent_runner_builds_it_on_start(self, cost_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
        built = []
        monkeypatch.setattr(AgentRunner, "_build_cost", staticmethod(lambda: built.append(True)))
        monkeypatch.setattr("agentkernel.pipeline.agent_runner.QueueTransportFactory.resolve_type", staticmethod(lambda: "sqs"))
        monkeypatch.setattr(AgentRunner, "_validate_credential_store", staticmethod(lambda *a: None))
        monkeypatch.setattr(AgentRunner, "_build_credentials", staticmethod(lambda: None))
        monkeypatch.setattr(AgentRunner, "start", lambda self: None)
        monkeypatch.setattr(AgentRunner, "__init__", lambda self: None)
        monkeypatch.setattr("agentkernel.pipeline.agent_runner.ThreadRunner.install_shutdown_signal_handlers", staticmethod(lambda log: None))
        monkeypatch.setattr(AKConfig.get().execution, "mode", None)
        AgentRunner.run()
        assert built == [True]


class TestTheSwitch:
    def test_without_a_block_there_is_no_client_and_no_manager_import(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        monkeypatch.delitem(sys.modules, "agentkernel.cost.manager", raising=False)
        assert GatewayLiteLLM.if_enabled() is None and "agentkernel.cost.manager" not in sys.modules

    def test_with_a_block_the_client_is_on_the_process_manager(self, cost_on: None) -> None:
        assert GatewayLiteLLM.if_enabled()._manager is CostManager.get()


class TestAttachmentDescriptions:
    @pytest.mark.parametrize("mime_type", ["image/png", "application/pdf"])
    def test_they_go_through_the_gateway(self, client: _Client, mime_type: str) -> None:
        with patch("litellm.acompletion", new=AsyncMock()) as direct:
            description = asyncio.run(MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type=mime_type))
        assert description == "through the gateway" and client.calls[0]["max_tokens"] == 50 and not direct.called

    def test_a_refusal_gives_the_existing_fallback(self, client: _Client) -> None:
        client.error = GatewayError(429, "budget exceeded")
        description = asyncio.run(MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type="image/png"))
        assert "budget exceeded" not in description and client.calls

    def test_without_cost_they_call_litellm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        with patch("litellm.acompletion", new=AsyncMock(return_value=_response("direct"))) as direct:
            assert asyncio.run(MultimodalPreHook()._describe_attachment_briefly(data="aW1n", mime_type="image/png")) == "direct"
        direct.assert_called_once()


class TestAnalyzeAttachments:
    def test_the_tool_call_is_sent_to_the_gateway_client(self, client: _Client, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentkernel.core.multimodal import tools

        att = SimpleNamespace(url=None, mime_type="image/png", data="aW1n", name="a.png")
        manager = SimpleNamespace(get_attachment_data=lambda attachment_ids: [att])
        monkeypatch.setattr(tools, "AttachmentStorageManager", lambda session_id: manager)
        monkeypatch.setattr(tools.ToolContext, "get", staticmethod(lambda: SimpleNamespace(session=SimpleNamespace(id="s1"))))
        with patch("litellm.completion") as direct:
            assert tools.analyze_attachments(["a1"], "what is it?") == "through the gateway"
        assert client.calls[0]["messages"][0]["content"][0] == {"type": "text", "text": "what is it?"} and not direct.called

    def test_a_refusal_keeps_the_gateways_status_and_message(self, client: _Client, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentkernel.core.multimodal import tools

        att = SimpleNamespace(url=None, mime_type="image/png", data="aW1n", name="a.png")
        manager = SimpleNamespace(get_attachment_data=lambda attachment_ids: [att])
        monkeypatch.setattr(tools, "AttachmentStorageManager", lambda session_id: manager)
        monkeypatch.setattr(tools.ToolContext, "get", staticmethod(lambda: SimpleNamespace(session=SimpleNamespace(id="s1"))))
        client.error = GatewayError(429, "Budget exceeded for key [redacted]")
        assert tools.analyze_attachments(["a1"], "what is it?") == (
            "Attachment analysis was refused by the LLM gateway (429): Budget exceeded for key [redacted]"
        )


class TestThreadNaming:
    @pytest.fixture
    def threads(self) -> Iterator[ConversationThreadManager]:
        AKConfig.get().thread = _ThreadStoreConfig(type="in_memory")
        ConversationThreadManager.reset()
        InMemoryThreadStore._threads.clear()
        InMemoryThreadStore._messages.clear()
        yield ConversationThreadManager.get()
        AKConfig.get().thread = None
        ConversationThreadManager.reset()
        InMemoryThreadStore._threads.clear()
        InMemoryThreadStore._messages.clear()

    def test_the_naming_call_is_charged_to_the_recorders_user(self, client: _Client, threads: ConversationThreadManager) -> None:
        req = SimpleNamespace(principal=ALICE, session_id="s1", group_id=None, thread_name=None, prompt="Plan a trip to Paris", resume=None)
        with patch.object(threads, "append_message"):
            ThreadRecorder(threads).pre_run(req, [])
        (call,) = client.calls
        assert (call["user_id"], call["session_id"]) == ("https://issuer.example|alice", "s1")
        assert threads.get_thread("s1", user_id="alice").name == "through the gateway"

    def test_a_custom_generate_name_calling_complete_is_attributed_too(self, client: _Client, threads: ConversationThreadManager) -> None:
        class Custom(ThreadNamingStrategy):
            def generate_name(self, prompt: str) -> str:
                return self._complete(f"name: {prompt}").upper()

        ConversationThreadManager.set_naming_strategy(Custom())
        with ThreadNamingStrategy.attributed("iss|bob", "s2"):
            thread = ConversationThreadManager.get().get_or_create_thread("s2", "bob", first_prompt="hello")
        assert thread.name == "THROUGH THE GATEWAY" and (client.calls[0]["user_id"], client.calls[0]["session_id"]) == ("iss|bob", "s2")

    def test_explicit_arguments_win_over_the_attribution(self, client: _Client, threads: ConversationThreadManager) -> None:
        with ThreadNamingStrategy.attributed("iss|bob", "s2"):
            ThreadNamingStrategy()._complete("x", user_id="iss|carol", session_id="s3")
        assert (client.calls[0]["user_id"], client.calls[0]["session_id"]) == ("iss|carol", "s3")

    def test_outside_a_creation_with_cost_on_naming_falls_back_to_the_prompt(self, cost_on: None, threads: ConversationThreadManager) -> None:
        # No attribution and no run: the gateway client fails closed and naming uses the prompt prefix.
        with patch("litellm.completion") as direct:
            thread = threads.get_or_create_thread("s3", "alice", first_prompt="Help me plan a trip")
        assert thread.name == "Help me plan a trip" and not direct.called

    def test_the_attribution_ends_with_the_block(self) -> None:
        with ThreadNamingStrategy.attributed("iss|bob", "s2"):
            pass
        assert naming_module._naming_attribution.get() == (None, None)
