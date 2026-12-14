"""The gateway client (#954, spec.md "Gateway client"): per-call kwargs from the run, Agent Kernel's values winning,
gateway refusals as GatewayError with the key redacted, and the first-call 401 retry."""

import asyncio
import os
from typing import Any

import pytest

litellm = pytest.importorskip("litellm")

from agentkernel.core.base import Agent, Session  # noqa: E402
from agentkernel.core.config import AKConfig, _CostGatewayConfig  # noqa: E402
from agentkernel.core.model import Principal  # noqa: E402
from agentkernel.core.util.error_util import GatewayError  # noqa: E402
from agentkernel.core.util.factory import AKConfigError  # noqa: E402
from agentkernel.cost import (  # noqa: E402
    CostManager,
    GatewayAttributionError,
    GatewayCapabilities,
    GatewayLiteLLM,
    GatewayLiteLLMModule,
    InMemoryUserKeyStore,
    KeyRecord,
    LLMGateway,
    UserKeyManager,
)
from agentkernel.cost.model import Attribution, UserKey  # noqa: E402
from agentkernel.identity.credential.store import CredentialCipher  # noqa: E402

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")
BOB = Principal(subject="bob", provider="oidc", namespace="https://issuer.example")
ALICE_ID, BOB_ID = "https://issuer.example|alice", "https://issuer.example|bob"
MESSAGES = [{"role": "user", "content": "hi"}]


class _Gateway(LLMGateway):
    """A gateway with no admin API: routes, attribution and the LiteLLM SDK's error envelope."""

    capabilities = GatewayCapabilities(user_keys=True)

    def route(self, model: str) -> tuple[str, str]:
        return f"gw/{model}", "http://gateway.localhost:4000/v1"

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        return {"x-ak-session-id": attribution.session_id or "", "x-ak-request-id": attribution.request_id or ""}

    def attribution_body(self, attribution: Attribution) -> dict:
        return {"metadata": {"ak": {"agent": attribution.agent_id}}}

    def error_from(self, error: BaseException) -> GatewayError | None:
        return self._envelope_error(error)

    def create_user_key(self, user_id, budget, key) -> UserKey:
        return UserKey(key=key, alias=self.alias_for(user_id))


class _Recorder:
    """Stands in for litellm.completion / acompletion: records each call, raising the errors it is given in turn."""

    def __init__(self, *errors: Exception):
        self.calls: list[dict] = []
        self.errors = list(errors)

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return {"choices": [{"message": {"content": "ok"}}]}

    async def acall(self, **kwargs):
        return self(**kwargs)


def _refusal(key: str = "") -> Exception:
    message = f"budget exceeded for key {key}" if key else "budget exceeded"
    return litellm.RateLimitError(message="OpenAIException - budget exceeded", model="m", llm_provider="openai", body={"message": message})


def _unauthorized() -> Exception:
    return litellm.AuthenticationError(message="invalid api key", llm_provider="openai", model="m")


@pytest.fixture
def store():
    InMemoryUserKeyStore._entries.clear()
    yield InMemoryUserKeyStore(CredentialCipher(os.urandom(CredentialCipher.KEY_BYTES)))
    InMemoryUserKeyStore._entries.clear()


@pytest.fixture
def manager(store):
    gateway = _Gateway(_CostGatewayConfig(type="x", base_url="http://gateway.localhost:4000"))
    yield CostManager(gateway, UserKeyManager(gateway, store, None), None)
    gateway.close()


@pytest.fixture
def client(manager, monkeypatch):
    monkeypatch.setattr(GatewayLiteLLM, "_RETRY_AFTER", 0)
    return GatewayLiteLLM(manager)


@pytest.fixture
def recorder(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(litellm, "completion", recorder)
    monkeypatch.setattr(litellm, "acompletion", recorder.acall)
    return recorder


def _run(principal: Principal, session_id: str = "s1", request_id: str = "req-1"):
    """Publish a run as Runtime does and make it current; returns a reset function."""
    session = Session(session_id)
    session._publish_run(principal, None, request_id)
    agent = type("FakeAgent", (), {"name": "assistant"})()
    tokens = Session.current_session.set(session), Agent.current_agent.set(agent)
    return lambda: (Agent.current_agent.reset(tokens[1]), Session.current_session.reset(tokens[0]))


@pytest.fixture
def in_run():
    reset = _run(ALICE)
    yield
    reset()


class TestCallKwargs:
    def test_the_call_is_built_from_the_run(self, client, manager, in_run):
        call = client.call_kwargs("gpt-4o-mini")
        assert call["model"] == "gw/gpt-4o-mini" and call["api_base"] == "http://gateway.localhost:4000/v1"
        assert call["api_key"] == manager.keys.known_key(ALICE_ID) and call["api_key"].startswith("sk-ak-")
        assert call["extra_headers"] == {"x-ak-session-id": "s1", "x-ak-request-id": "req-1"}
        assert call["metadata"] == {"ak": {"agent": "assistant"}}

    def test_a_named_user_and_session_win(self, client, manager, in_run):
        call = client.call_kwargs("m", user_id=BOB_ID, session_id="s9")
        assert call["api_key"] == manager.keys.known_key(BOB_ID) and call["extra_headers"]["x-ak-session-id"] == "s9"

    def test_outside_a_run_without_a_user_nothing_is_sent(self, client, recorder):
        with pytest.raises(GatewayAttributionError):
            client.completion("m", MESSAGES)
        assert not recorder.calls

    def test_agent_kernels_values_win_over_the_callers(self, client, manager, in_run):
        call = client.call_kwargs(
            "m",
            api_key="sk-framework",
            base_url="https://api.openai.com/v1",
            api_base="https://elsewhere",
            extra_headers={"x-ak-session-id": "forged", "x-trace": "keep"},
            metadata={"ak": {"agent": "forged", "extra": 1}, "tags": ["t"]},
        )
        assert call["api_key"] == manager.keys.known_key(ALICE_ID) and call["api_base"] == "http://gateway.localhost:4000/v1"
        assert "base_url" not in call
        assert call["extra_headers"] == {"x-ak-session-id": "s1", "x-trace": "keep", "x-ak-request-id": "req-1"}
        assert call["metadata"] == {"ak": {"agent": "assistant", "extra": 1}, "tags": ["t"]}

    def test_a_callers_credential_header_is_dropped_and_its_other_headers_kept(self, client: GatewayLiteLLM, in_run: None) -> None:
        call = client.call_kwargs(
            "m",
            headers={"Authorization": "Bearer other", "X-Api-Key": "other", "x-trace": "keep"},
            extra_headers={"authorization": "Bearer other", "API-KEY": "other", "x-trace": "keep"},
        )
        assert call["headers"] == {"x-trace": "keep"}
        assert call["extra_headers"] == {"x-trace": "keep", "x-ak-session-id": "s1", "x-ak-request-id": "req-1"}

    def test_a_callers_attribution_header_in_another_case_is_replaced(self, client: GatewayLiteLLM, in_run: None) -> None:
        call = client.call_kwargs(
            "m",
            headers={"X-AK-Session-ID": "forged", "x-trace": "keep"},
            extra_headers={"X-Ak-Request-Id": "forged", "x-trace": "keep"},
        )
        assert call["headers"] == {"x-trace": "keep"}
        assert call["extra_headers"] == {"x-trace": "keep", "x-ak-session-id": "s1", "x-ak-request-id": "req-1"}

    def test_a_callers_custom_llm_provider_is_dropped(self, client: GatewayLiteLLM, in_run: None) -> None:
        call = client.call_kwargs("gpt-4o-mini", custom_llm_provider="openai")
        assert "custom_llm_provider" not in call and call["model"] == "gw/gpt-4o-mini"

    @pytest.mark.parametrize(
        "name, value",
        [("client", object()), ("fallbacks", [{"model": "openai/gpt-4o-mini", "api_key": "other"}]), ("model_list", [{"model_name": "m"}])],
    )
    def test_a_kwarg_that_would_route_around_the_gateway_is_refused(
        self, client: GatewayLiteLLM, manager: CostManager, recorder: _Recorder, in_run: None, name: str, value: Any
    ) -> None:
        with pytest.raises(ValueError, match=name):
            client.completion("m", [], **{name: value})
        with pytest.raises(ValueError, match=name):
            asyncio.run(client.acall_kwargs("m", **{name: value}))
        # Refused before the key lookup: a new user gets no key for a call that was never going to be sent.
        assert recorder.calls == [] and manager.keys.known_key(ALICE_ID) is None

    @pytest.mark.parametrize("name", ["client", "fallbacks", "model_list"])
    @pytest.mark.parametrize("empty", [None, []])
    def test_an_empty_routing_kwarg_is_left_out_of_the_call(
        self, client: GatewayLiteLLM, recorder: _Recorder, in_run: None, name: str, empty: list[Any] | None
    ) -> None:
        client.completion("m", [], **{name: empty})
        assert name not in recorder.calls[0]

    def test_a_stream_asks_for_usage_and_keeps_the_callers_options(self, client, in_run):
        call = client.call_kwargs("m", stream=True, stream_options={"other": True})
        assert call["stream_options"] == {"other": True, "include_usage": True}
        assert "stream_options" not in client.call_kwargs("m")

    def test_the_async_form_builds_the_same_call(self, client, in_run):
        assert asyncio.run(client.acall_kwargs("m")) == client.call_kwargs("m")

    def test_two_concurrent_runs_never_share_a_key(self, client, manager):
        async def run_as(principal):
            reset = _run(principal)
            try:
                await asyncio.sleep(0)
                return (await client.acall_kwargs("m"))["api_key"]
            finally:
                reset()

        async def both():
            return await asyncio.gather(run_as(ALICE), run_as(BOB))

        alice, bob = asyncio.run(both())
        assert alice != bob and (alice, bob) == (manager.keys.known_key(ALICE_ID), manager.keys.known_key(BOB_ID))


class TestTheCall:
    def test_the_call_goes_through_litellm_with_the_built_kwargs(self, client, recorder, in_run):
        assert client.completion("m", MESSAGES, temperature=0)["choices"]
        (sent,) = recorder.calls
        assert sent["messages"] == MESSAGES and sent["temperature"] == 0 and sent["model"] == "gw/m"

    def test_the_litellm_module_is_left_alone(self, client, recorder, in_run):
        before = (litellm.api_key, getattr(litellm, "headers", None), litellm.api_base)
        client.completion("m", MESSAGES)
        asyncio.run(client.acompletion("m", MESSAGES))
        assert (litellm.api_key, getattr(litellm, "headers", None), litellm.api_base) == before

    def test_a_refusal_is_the_gateways_status_and_message_with_the_key_redacted(self, client, manager, recorder, in_run):
        key = client.call_kwargs("m")["api_key"]
        recorder.errors.append(_refusal(key))
        with pytest.raises(GatewayError) as raised:
            client.completion("m", MESSAGES)
        assert (raised.value.status_code, raised.value.message) == (429, "budget exceeded for key [redacted]")
        # Not chained: a traceback of the original litellm error would print the key.
        assert key not in str(raised.value) and raised.value.__cause__ is None and raised.value.__suppress_context__

    def test_an_error_that_is_not_the_gateways_is_raised_as_it_came(self, client, recorder, in_run):
        error = litellm.APIConnectionError(message="connection refused", llm_provider="openai", model="m")
        recorder.errors.append(error)
        with pytest.raises(litellm.APIConnectionError) as raised:
            client.completion("m", MESSAGES)
        assert raised.value is error and raised.value.__cause__ is not error

    def test_the_async_call_converts_the_same_way(self, client, recorder, in_run):
        recorder.errors.append(_refusal())
        with pytest.raises(GatewayError) as raised:
            asyncio.run(client.acompletion("m", MESSAGES))
        assert raised.value.status_code == 429


class TestFirstCall401:
    @pytest.mark.parametrize("asynchronous", [False, True])
    def test_a_new_key_is_retried_once(self, client, recorder, in_run, asynchronous):
        recorder.errors.append(_unauthorized())
        call = (lambda: asyncio.run(client.acompletion("m", MESSAGES))) if asynchronous else (lambda: client.completion("m", MESSAGES))
        assert call()["choices"] and len(recorder.calls) == 2

    def test_a_second_401_is_raised(self, client, recorder, in_run):
        recorder.errors.extend([_unauthorized(), _unauthorized()])
        with pytest.raises(litellm.AuthenticationError):
            client.completion("m", MESSAGES)
        assert len(recorder.calls) == 2

    def test_a_key_read_as_active_is_not_retried(self, client, manager, store, recorder, in_run):
        store.put_if_absent(ALICE_ID, KeyRecord(key="sk-ak-old-value", alias=manager.gateway.alias_for(ALICE_ID), active=True))
        recorder.errors.append(_unauthorized())
        with pytest.raises(litellm.AuthenticationError):
            client.completion("m", MESSAGES)
        assert len(recorder.calls) == 1

    def test_a_key_past_the_window_is_not_retried(self, client, recorder, in_run, monkeypatch):
        monkeypatch.setattr(GatewayLiteLLM, "_NEW_KEY_WINDOW", 0)
        recorder.errors.append(_unauthorized())
        with pytest.raises(litellm.AuthenticationError):
            client.completion("m", MESSAGES)
        assert len(recorder.calls) == 1


class TestConstruction:
    def test_without_a_cost_block_it_refuses(self, monkeypatch):
        monkeypatch.setattr(AKConfig.get(), "cost", None)
        with pytest.raises(AKConfigError, match="cost block"):
            GatewayLiteLLM()

    def test_it_takes_the_process_manager(self, manager, monkeypatch):
        monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: manager))
        assert GatewayLiteLLM()._manager is manager


def _reads_litellm():
    return litellm.completion


class TestTheModuleStandIn:
    """GatewayLiteLLMModule: the `litellm` module as a binding hands it to a framework."""

    def test_a_call_goes_through_the_process_client_per_call(self, manager, recorder, in_run, monkeypatch):
        monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: manager))
        GatewayLiteLLMModule().completion(model="m", messages=MESSAGES, api_key="sk-framework")

        assert recorder.calls[0]["api_key"] == manager.keys.known_key(ALICE_ID) and recorder.calls[0]["model"] == "gw/m"

    def test_the_async_call_too(self, manager, recorder, in_run, monkeypatch):
        monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: manager))
        asyncio.run(GatewayLiteLLMModule().acompletion(model="m", messages=MESSAGES))

        assert recorder.calls[0]["api_key"] == manager.keys.known_key(ALICE_ID)

    def test_anything_else_is_litellms(self):
        assert GatewayLiteLLMModule().types is litellm.types

    def test_a_rebound_function_reads_the_stand_in(self):
        rebound = GatewayLiteLLMModule.rebound(_reads_litellm)

        assert isinstance(rebound.__globals__["litellm"], GatewayLiteLLMModule)
        assert _reads_litellm.__globals__["litellm"] is litellm  # the original is left alone

    def test_a_function_that_no_longer_calls_litellm_is_refused(self):
        with pytest.raises(ImportError, match="no longer calls the module's litellm"):
            GatewayLiteLLMModule.rebound(_run)

    def test_a_function_with_a_closure_is_refused(self):
        def outer():
            seen = litellm

            def inner():
                return litellm.completion, seen

            return inner

        with pytest.raises(ImportError):
            GatewayLiteLLMModule.rebound(outer())
