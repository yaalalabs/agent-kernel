"""Claude through the cost gateway (spec §7.7): with a cost block, each run's CLI environment carries the gateway's
Anthropic base URL, its key and the run's attribution headers, over the user's own env."""

import pytest
from claude_agent_sdk import ClaudeAgentOptions
from test_cost_client import _in_run, cost_gateway  # noqa: F401  (cost_gateway is a fixture)

from agentkernel.core.builder import SessionStoreBuilder
from agentkernel.core.runtime import Runtime
from agentkernel.framework.claude.claude import ClaudeAgentSpec, ClaudeModule, ClaudeSession
from agentkernel.secret import SecretNotFoundError


@pytest.fixture
def runtime():
    with Runtime(SessionStoreBuilder.build()) as rt:
        yield rt


def _options(env=None, run_options=None, subject="alice"):
    spec = ClaudeAgentSpec(name="general", description="A helpful agent", options=ClaudeAgentOptions(env=env or {}))
    agent = ClaudeModule([spec]).get_agent("general")
    return _in_run(subject, "r-1")(lambda: agent.runner._native_options(agent, run_options or {}, ClaudeSession(), stream=False))


def test_a_run_s_cli_env_points_at_the_gateway_with_its_headers(runtime, cost_gateway):
    env = _options().env

    assert env == {
        "ANTHROPIC_BASE_URL": "http://gateway.test/anthropic",
        "ANTHROPIC_API_KEY": "sk-config",
        "ANTHROPIC_AUTH_TOKEN": "",
        "CLAUDE_CODE_OAUTH_TOKEN": "",
        "ANTHROPIC_CUSTOM_HEADERS": "x-user: alice\nx-agent: support\nx-request: r-1",
    }


def test_the_user_s_env_is_kept_and_the_gateway_keys_win(runtime, cost_gateway):
    env = _options(env={"DEBUG": "1", "ANTHROPIC_API_KEY": "sk-own"}, run_options={"env": {"TRACE": "on"}}).env

    assert env["TRACE"] == "on" and env["ANTHROPIC_API_KEY"] == "sk-config"
    assert "DEBUG" not in env  # a run option replaces the declared env, as for any other option


def test_the_declared_env_survives_without_a_run_option(runtime, cost_gateway):
    env = _options(env={"DEBUG": "1"}).env

    assert env["DEBUG"] == "1" and env["ANTHROPIC_BASE_URL"] == "http://gateway.test/anthropic"


def test_without_a_cost_block_the_env_is_untouched(runtime):
    assert _options(env={"DEBUG": "1"}).env == {"DEBUG": "1"}


@pytest.mark.parametrize("inherited", [False, True])
def test_a_cloud_provider_that_would_bypass_the_gateway_is_refused(runtime, cost_gateway, monkeypatch, inherited):
    if inherited:
        monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    with pytest.raises(ValueError, match="CLAUDE_CODE_USE_BEDROCK"):
        _options(env=None if inherited else {"CLAUDE_CODE_USE_BEDROCK": "true"})


@pytest.mark.parametrize("inherited", [False, True])
def test_a_bearer_token_is_blanked_so_the_gateway_key_is_the_only_credential(runtime, cost_gateway, monkeypatch, inherited):
    if inherited:
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok")
    env = _options(env=None if inherited else {"ANTHROPIC_AUTH_TOKEN": "tok"}).env

    assert env["ANTHROPIC_AUTH_TOKEN"] == "" and env["ANTHROPIC_API_KEY"] == "sk-config"


def test_the_user_s_custom_headers_are_kept_and_attribution_wins(runtime, cost_gateway):
    env = _options(env={"ANTHROPIC_CUSTOM_HEADERS": "x-tenant: a\nX-User: mallory\n"}).env

    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "x-tenant: a\nx-user: alice\nx-agent: support\nx-request: r-1"


def test_a_line_break_in_an_attribution_header_is_refused(runtime, cost_gateway):
    with pytest.raises(ValueError, match="line break"):
        _options(subject="alice\nx-user: victim")


def test_a_missing_gateway_key_fails_the_run(runtime, cost_gateway, monkeypatch):
    monkeypatch.setattr(cost_gateway.config, "api_key", "")

    with pytest.raises(SecretNotFoundError):
        _options()
