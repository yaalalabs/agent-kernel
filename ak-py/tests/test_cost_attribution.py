"""Who an LLM call is charged to (#954, spec.md "Attribution"): `issuer|subject`, one anonymous user, fail closed."""

import pytest

from agentkernel.core.base import Agent, Session
from agentkernel.core.model import Principal
from agentkernel.cost import AttributionResolver, GatewayAttributionError

ALICE = Principal(subject="alice", provider="oidc", namespace="https://issuer.example")


@pytest.fixture
def in_run():
    """A session published as Runtime does for a run, made current, with an agent running."""
    session = Session("s1")
    session._publish_run(ALICE, None, "req-1")
    agent = type("FakeAgent", (), {"name": "assistant"})()
    session_token = Session.current_session.set(session)
    agent_token = Agent.current_agent.set(agent)
    yield session
    Agent.current_agent.reset(agent_token)
    Session.current_session.reset(session_token)


class TestUserIdOf:
    def test_a_signed_in_principal_is_issuer_and_subject(self):
        assert AttributionResolver.user_id_of(ALICE) == "https://issuer.example|alice"

    @pytest.mark.parametrize("principal", [None, Principal.anonymous()])
    def test_every_anonymous_caller_is_one_user(self, principal):
        assert AttributionResolver.user_id_of(principal) == "anonymous"


class TestCurrent:
    def test_everything_is_read_from_the_run(self, in_run):
        attribution = AttributionResolver.current()
        assert (attribution.user_id, attribution.session_id, attribution.agent_id, attribution.request_id) == (
            "https://issuer.example|alice",
            "s1",
            "assistant",
            "req-1",
        )

    def test_an_explicit_user_and_session_win(self, in_run):
        attribution = AttributionResolver.current(user_id="iss|bob", session_id="s9")
        assert (attribution.user_id, attribution.session_id, attribution.request_id) == ("iss|bob", "s9", "req-1")

    def test_outside_a_run_an_explicit_user_is_enough(self):
        attribution = AttributionResolver.current(user_id="iss|bob")
        assert (attribution.user_id, attribution.session_id, attribution.agent_id, attribution.request_id) == ("iss|bob", None, None, None)

    def test_outside_a_run_without_a_user_nothing_is_sent(self):
        with pytest.raises(GatewayAttributionError, match="explicit user_id"):
            AttributionResolver.current()

    @pytest.mark.parametrize("published", [None, Principal.anonymous()])
    def test_a_current_session_counts_only_once_a_run_has_published(self, published):
        """A session made current outside a run (`async with session`) publishes no principal: that fails closed,
        while a real anonymous run publishes Principal.anonymous() and is charged as `anonymous`."""
        session = Session("s1")
        if published is not None:
            session._publish_run(published, None)
        token = Session.current_session.set(session)
        try:
            if published is None:
                with pytest.raises(GatewayAttributionError, match="explicit user_id"):
                    AttributionResolver.current()
            else:
                assert AttributionResolver.current().user_id == "anonymous"
        finally:
            Session.current_session.reset(token)
