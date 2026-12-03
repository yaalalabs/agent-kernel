"""GatewayLiteLLM (spec §6): per-call attribution headers from the run's context, the gateway's base URL and key, and
stream usage requested."""

import asyncio
import contextvars
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import litellm
import pytest

import agentkernel.cost.manager as manager_module
from agentkernel.core.base import Agent, Session
from agentkernel.core.config import AKConfig, _CostConfig, _CostGatewayConfig
from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import Attribution, CostManager, GatewayLiteLLM, LLMGateway
from agentkernel.secret import SecretNotFoundError

_BASE_URL = "http://gateway.test"
_MESSAGES = [{"role": "user", "content": "hi"}]


class _Gateway(LLMGateway):
    name = "fake"

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        return {"x-user": attribution.user_id or "", "x-agent": attribution.agent_id or "", "x-request": attribution.request_id or ""}

    def is_budget_refusal(self, error: BaseException) -> bool:
        return False

    def model_base_url(self, model: str) -> str:
        return f"{_BASE_URL}/{model.split('/')[0]}"


def _gateway(api_key: str = "sk-config", secret: str | None = None) -> _Gateway:
    def get(key: str) -> str:
        if key == "COST_GATEWAY_API_KEY" and secret is not None:
            return secret
        raise SecretNotFoundError(key, "the environment")

    secrets = SimpleNamespace(get=get)
    return _Gateway(_CostGatewayConfig(type="fake", base_url=_BASE_URL, api_key=api_key), secrets)


@pytest.fixture
def gateway(monkeypatch):
    """A CostManager built on the fake gateway, so attribution comes from context the way a run sees it."""
    fake = _gateway()
    config = _CostConfig(gateway={"type": "fake", "base_url": _BASE_URL})
    monkeypatch.setattr(manager_module.AKConfig, "get", classmethod(lambda cls: SimpleNamespace(cost=config)))
    monkeypatch.setattr(manager_module.LLMGatewayFactory, "create", staticmethod(lambda config: fake))
    yield fake
    CostManager.reset()


@pytest.fixture
def cost_gateway(monkeypatch):
    """A cost block on the real AKConfig, served by the fake gateway: for the tests of GatewayLiteLLM's consumers,
    whose own config (thread, multimodal, guardrail) stays real."""
    fake = _gateway()
    monkeypatch.setattr(AKConfig.get(), "cost", _CostConfig(gateway={"type": "fake", "base_url": _BASE_URL}))
    monkeypatch.setattr(manager_module.LLMGatewayFactory, "create", staticmethod(lambda config: fake))
    yield fake
    CostManager.reset()


@pytest.fixture
def calls(monkeypatch):
    completion, acompletion = MagicMock(return_value="reply"), AsyncMock(return_value="reply")
    monkeypatch.setattr(litellm, "completion", completion)
    monkeypatch.setattr(litellm, "acompletion", acompletion)
    return SimpleNamespace(sync=completion, aio=acompletion)


@pytest.fixture(autouse=True)
def fresh_warning(monkeypatch):
    monkeypatch.setattr(GatewayLiteLLM, "_warned_unattributed", False)


def _enter_run(subject: str, request_id: str, agent: str = "support") -> None:
    """Publish a run on a fresh session in the current context, as Runtime does."""
    session = Session(f"session-{subject}")
    session._publish_run(Principal(subject=subject, provider="oidc"), None, request_id)
    Session.current_session.set(session)
    Agent.current_agent.set(SimpleNamespace(name=agent))


def _in_run(subject: str, request_id: str):
    """Run ``work`` inside a copied context holding a published run, so the test's own context stays clean."""

    def run(work):
        def inside():
            _enter_run(subject, request_id)
            return work()

        return contextvars.copy_context().run(inside)

    return run


class TestHeaders:
    def test_from_the_current_run(self, gateway, calls):
        _in_run("alice", "r-1")(lambda: GatewayLiteLLM().completion(model="openai/gpt-5", messages=_MESSAGES))

        assert calls.sync.call_args.kwargs["extra_headers"] == {"x-user": "alice", "x-agent": "support", "x-request": "r-1"}

    def test_caller_headers_kept_and_ak_keys_win(self, gateway):
        headers = _in_run("alice", "r-1")(lambda: GatewayLiteLLM().headers(extra_headers={"x-user": "mallory", "x-trace": "t"}))

        assert headers == {"x-user": "alice", "x-agent": "support", "x-request": "r-1", "x-trace": "t"}

    def test_a_caller_header_differing_only_by_case_is_dropped(self, gateway):
        headers = _in_run("alice", "r-1")(lambda: GatewayLiteLLM().headers(extra_headers={"X-User": "mallory"}))

        assert headers == {"x-user": "alice", "x-agent": "support", "x-request": "r-1"}

    def test_explicit_attribution_beats_context(self, gateway):
        explicit = Attribution(user_id="ak-system")

        headers = _in_run("alice", "r-1")(lambda: GatewayLiteLLM().headers(explicit))

        assert headers["x-user"] == "ak-system" and headers["x-agent"] == ""

    @pytest.mark.asyncio
    async def test_concurrent_runs_send_their_own(self, gateway, calls):
        async def run(subject: str, request_id: str) -> None:
            _enter_run(subject, request_id)  # each task runs in its own context copy
            await asyncio.sleep(0)  # interleave the two runs
            await GatewayLiteLLM().acompletion(model="openai/gpt-5", messages=_MESSAGES)

        await asyncio.gather(asyncio.create_task(run("alice", "r-a")), asyncio.create_task(run("bob", "r-b")))

        sent = sorted(call.kwargs["extra_headers"]["x-user"] + ":" + call.kwargs["extra_headers"]["x-request"] for call in calls.aio.call_args_list)
        assert sent == ["alice:r-a", "bob:r-b"]

    def test_outside_a_run_sent_unattributed_and_warned_once(self, gateway, calls, caplog):
        client = GatewayLiteLLM()
        with caplog.at_level(logging.WARNING, logger="ak.cost.client"):
            client.completion(model="openai/gpt-5", messages=_MESSAGES, extra_headers={"x-trace": "t"})
            client.completion(model="openai/gpt-5", messages=_MESSAGES)

        assert [call.kwargs["extra_headers"] for call in calls.sync.call_args_list] == [{"x-trace": "t"}, {}]
        assert caplog.text.count("sent unattributed") == 1

    def test_never_sets_the_litellm_global(self, gateway, calls):
        before = getattr(litellm, "headers", None)

        _in_run("alice", "r-1")(lambda: GatewayLiteLLM().completion(model="openai/gpt-5", messages=_MESSAGES))

        assert getattr(litellm, "headers", None) is before


class TestCallKwargs:
    def test_base_url_and_key_from_the_gateway(self, gateway, calls):
        GatewayLiteLLM().completion(model="anthropic/claude", messages=_MESSAGES, max_tokens=5)

        kwargs = calls.sync.call_args.kwargs
        assert kwargs["api_base"] == f"{_BASE_URL}/anthropic" and kwargs["api_key"] == "sk-config" and kwargs["max_tokens"] == 5
        assert "stream_options" not in kwargs

    def test_a_bare_model_name_gets_its_provider_s_base(self, gateway):
        # LiteLLM sends claude-haiku-4-5 to Anthropic, so the gateway's Anthropic base must serve it.
        assert GatewayLiteLLM().call_kwargs("claude-haiku-4-5", {})["api_base"] == f"{_BASE_URL}/anthropic"
        assert GatewayLiteLLM().call_kwargs("no-such-model", {})["api_base"] == f"{_BASE_URL}/no-such-model"  # LiteLLM cannot place it: as given

    def test_key_from_secrets_when_config_has_none(self):
        assert GatewayLiteLLM(_gateway(api_key="", secret="sk-secret")).call_kwargs("openai/gpt-5", {})["api_key"] == "sk-secret"

    def test_no_key_anywhere_raises_rather_than_fall_back_to_the_provider_env_key(self):
        with pytest.raises(SecretNotFoundError):
            GatewayLiteLLM(_gateway(api_key="")).call_kwargs("openai/gpt-5", {})

    @pytest.mark.asyncio
    async def test_streams_request_usage_and_keep_the_callers_options(self, gateway, calls):
        await GatewayLiteLLM().acompletion(model="openai/gpt-5", messages=_MESSAGES, stream=True, stream_options={"x": 1})

        assert calls.aio.call_args.kwargs["stream_options"] == {"x": 1, "include_usage": True}


def test_needs_a_cost_block_without_a_gateway(monkeypatch):
    monkeypatch.setattr(manager_module.AKConfig, "get", classmethod(lambda cls: SimpleNamespace(cost=None)))

    with pytest.raises(AKConfigError, match="requires a cost block"):
        GatewayLiteLLM()
