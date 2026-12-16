"""`RFC8693TokenExchanger`: the `rfc8693` token exchanger, OAuth 2.0 Token Exchange as the run's agent (#603, spec 10.7).

The exchanger runs over `TokenEndpoint`, a token endpoint served through an `httpx.MockTransport`. It reads a
request the way RFC 8693 (section 2.1) and RFC 6749 (sections 2.3.1 and 5.2) say one is read: a form, a client
that authenticates by HTTP Basic or in the form and never both, the client's id and secret form-encoded before
they are Base64-encoded, and a refusal as a JSON `error`. Where the RFCs leave a choice it does what Keycloak
does, the token endpoint of the Phase I example: an audience is a client it knows, and an exchange it will not
make is a 400 with `invalid_request` and a description.

Nothing here reaches the network. What the broker and a tool do with an exchanger, whichever it is, is in
`test_identity_credentials.py`.
"""

import asyncio
import base64
import binascii
import json
import logging
import threading
import time
from urllib.parse import parse_qs, quote_plus, unquote_plus

import httpx
import pytest
import pytest_asyncio

from agentkernel.core.config import _CredentialsConfig, _ExchangerConfig
from agentkernel.core.model import AgentIdentitySpec, Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity.credential.exchange import IssuedToken, TokenExchanger, TokenExchangerFactory
from agentkernel.identity.credential.rfc8693 import RFC8693TokenExchanger
from agentkernel.identity.credential.testing import TokenExchangerContract
from agentkernel.identity.errors import CredentialError

AUDIENCE = "orders-api"
ENDPOINT = "https://idp.test/realms/corp/protocol/openid-connect/token"
GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"
ID_TOKEN = "urn:ietf:params:oauth:token-type:id_token"
LOGGER = "ak.identity.credential.rfc8693"

# The client the exchanger's entry names, for an agent that declares none; and an agent's own.
DEFAULT_CLIENT, DEFAULT_SECRET_KEY, DEFAULT_SECRET = "oak-agents", "OAK_AGENTS_SECRET", "default-s3cret"
BILLING_CLIENT, BILLING_SECRET_KEY, BILLING_SECRET = "billing-agent", "BILLING_AGENT_SECRET", "billing-s3cret"

# An agent that declares no client of its own, and one that does.
PLAIN = AgentIdentitySpec(subject="support")
BILLING = AgentIdentitySpec(subject="billing", client_id=BILLING_CLIENT, client_secret_key=BILLING_SECRET_KEY)


def _jwt(**claims) -> str:
    """A token shaped like a JWT. Nothing here checks its signature."""

    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(claims)}.c2lnbmF0dXJl"


def _claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


ALICE_TOKEN = _jwt(sub="alice", aud=[DEFAULT_CLIENT, BILLING_CLIENT], exp=int(time.time()) + 600)


class _Refused(Exception):
    """An exchange the token endpoint will not make: an OAuth error response."""

    def __init__(self, error: str, description: str, status: int = 400, headers: dict | None = None):
        super().__init__(description)
        self.status = status
        self.body = {"error": error, "error_description": description}
        self.headers = headers or {}


class TokenEndpoint:
    """An OAuth 2.0 token endpoint that serves the token exchange grant, through an `httpx.MockTransport`.

    It knows clients by their secrets, subject tokens by being handed them, and audiences by name. A token it
    issues is a JWT naming who it is for (`sub`), the client that asked (`azp`), the audience and the scopes,
    so a test reads what was exchanged from the token itself.
    """

    def __init__(
        self, clients: dict[str, str] | None = None, *, audiences=(AUDIENCE,), subject_tokens: dict[str, str] | None = None, lifetime: int = 300
    ):
        """
        :param clients: Each client by its id, with its secret. Omitted, the default client and the billing agent's.
        :param audiences: The audiences a token can be had for.
        :param subject_tokens: The tokens it takes as a subject token, each with the user it was issued for. Omitted, alice's.
        :param lifetime: The `expires_in` of what it issues.
        """
        self.clients = clients if clients is not None else {DEFAULT_CLIENT: DEFAULT_SECRET, BILLING_CLIENT: BILLING_SECRET}
        self.audiences = set(audiences)
        self.subject_tokens = dict(subject_tokens) if subject_tokens is not None else {ALICE_TOKEN: "alice"}
        self.lifetime = lifetime
        # Fields added to a successful answer, or taken out of it when None.
        self.answer: dict = {}
        self.requests: list[httpx.Request] = []
        self.forms: list[dict[str, str]] = []
        self.authenticated: list[tuple[str, str]] = []
        self.threads: list[int] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.threads.append(threading.get_ident())
        try:
            return httpx.Response(200, json=self._exchange(request))
        except _Refused as refusal:
            return httpx.Response(refusal.status, json=refusal.body, headers=refusal.headers)

    def _exchange(self, request: httpx.Request) -> dict:
        if request.method != "POST" or str(request.url) != ENDPOINT:
            raise _Refused("not_found", "no such endpoint", status=404)
        if request.headers.get("Content-Type") != "application/x-www-form-urlencoded":
            raise _Refused("invalid_request", "the body is not a form")
        try:
            fields = parse_qs(request.content.decode("utf-8"), keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise _Refused("invalid_request", "the body is not a form") from None
        if any(len(values) > 1 for values in fields.values()):
            raise _Refused("invalid_request", "a parameter is repeated")
        form = {name: values[0] for name, values in fields.items()}
        self.forms.append(form)
        client = self._client(request, form)
        if form.get("grant_type") != GRANT:
            raise _Refused("unsupported_grant_type", "only token exchange is served here")
        if form.get("subject_token") not in self.subject_tokens:
            raise _Refused("invalid_request", "Invalid token")
        if form.get("subject_token_type") != ACCESS_TOKEN:
            raise _Refused("invalid_request", "Invalid subject token type")
        if form.get("requested_token_type", ACCESS_TOKEN) not in (ACCESS_TOKEN, ID_TOKEN):
            raise _Refused("invalid_request", "requested_token_type unsupported")
        audience = form.get("audience")
        if audience is not None and audience not in self.audiences:
            raise _Refused("invalid_request", f"Requested audience not available: {audience}")
        issued = _jwt(
            sub=self.subject_tokens[form["subject_token"]],
            azp=client,
            aud=audience,
            scope=form.get("scope", ""),
            exp=int(time.time()) + self.lifetime,
        )
        answer = {
            "access_token": issued,
            "issued_token_type": form.get("requested_token_type", ACCESS_TOKEN),
            "token_type": "Bearer",
            "expires_in": self.lifetime,
            "scope": form.get("scope", ""),
            "session_state": "4f1b",
            **self.answer,
        }
        return {name: value for name, value in answer.items() if value is not None}

    def _client(self, request: httpx.Request, form: dict[str, str]) -> str:
        """Authenticate the client: by HTTP Basic or in the form, and never by both."""
        header = request.headers.get("Authorization")
        in_form = "client_id" in form or "client_secret" in form
        if header is not None and in_form:
            raise _Refused("invalid_request", "more than one mechanism for authenticating the client")
        challenge = {"WWW-Authenticate": 'Basic realm="corp"'} if header is not None else {}
        if header is not None:
            scheme, _, encoded = header.partition(" ")
            try:
                # RFC 6749 section 2.3.1, and what Keycloak does: the id and the secret are form-decoded after Base64.
                client_id, _, secret = base64.b64decode(encoded, validate=True).decode("utf-8").partition(":")
                client_id, secret = unquote_plus(client_id), unquote_plus(secret)
            except (binascii.Error, ValueError):
                scheme = ""
            if scheme != "Basic":
                raise _Refused("invalid_client", "Invalid client or Invalid client credentials", status=401, headers=challenge)
        elif in_form:
            client_id, secret = form.get("client_id", ""), form.get("client_secret", "")
        else:
            raise _Refused("invalid_client", "Invalid client or Invalid client credentials", status=401)
        if self.clients.get(client_id) != secret:
            raise _Refused("invalid_client", "Invalid client or Invalid client credentials", status=401, headers=challenge)
        self.authenticated.append((client_id, "basic" if header is not None else "post"))
        return client_id


@pytest.fixture(autouse=True)
def _client_secrets(monkeypatch):
    """The two client secrets, where the secret manager of the tests (the environment) finds them."""
    monkeypatch.setenv(DEFAULT_SECRET_KEY, DEFAULT_SECRET)
    monkeypatch.setenv(BILLING_SECRET_KEY, BILLING_SECRET)


def _entry(audience: str = AUDIENCE, scopes=(), **settings) -> _ExchangerConfig:
    """An `exchangers[]` entry of type rfc8693; with no settings, one that names the default client."""
    block = {"token_endpoint": ENDPOINT, "client_id": DEFAULT_CLIENT, "client_secret_key": DEFAULT_SECRET_KEY, **settings}
    block = {name: value for name, value in block.items() if value is not None}
    return _ExchangerConfig.model_validate({"audience": audience, "type": "rfc8693", "scopes": list(scopes), "rfc8693": block})


def _exchanger(endpoint: TokenEndpoint | None = None, audience: str = AUDIENCE, scopes=(), **settings) -> RFC8693TokenExchanger:
    """An exchanger asking ``endpoint`` in place of the network."""
    transport = settings.pop("transport", None) or (endpoint if endpoint is not None else TokenEndpoint()).transport
    secrets = settings.pop("secrets", None)
    return RFC8693TokenExchanger(_entry(audience, scopes, **settings), secrets=secrets, transport=transport)


def _answering(handler, **settings) -> RFC8693TokenExchanger:
    """An exchanger whose every request is answered by ``handler``."""
    return _exchanger(transport=httpx.MockTransport(handler), **settings)


class TestRFC8693Exchanger(TokenExchangerContract):
    AUDIENCE = AUDIENCE

    @pytest.fixture
    def exchanger(self):
        return _exchanger()

    @pytest.fixture
    def inbound(self):
        return ALICE_TOKEN


class TestRFC8693ExchangerAsTheAgentsOwnClient(TokenExchangerContract):
    """The same contract with no default client: the agent brings its own."""

    AUDIENCE = AUDIENCE

    @pytest.fixture
    def exchanger(self):
        return _exchanger(client_id=None, client_secret_key=None)

    @pytest.fixture
    def inbound(self):
        return ALICE_TOKEN

    @pytest.fixture
    def agent(self):
        return BILLING


class TestTheRequest:
    """What goes to the token endpoint: RFC 8693 section 2.1, as a form."""

    @pytest.mark.asyncio
    async def test_an_exchange_is_a_form_posted_to_the_token_endpoint(self):
        endpoint = TokenEndpoint()

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, ["orders.read", "orders.write"], None, PLAIN)

        request = endpoint.requests[0]
        assert (request.method, str(request.url)) == ("POST", ENDPOINT)
        assert (request.headers["Content-Type"], request.headers["Accept"]) == ("application/x-www-form-urlencoded", "application/json")
        assert endpoint.forms == [
            {
                "grant_type": GRANT,
                "subject_token": ALICE_TOKEN,
                "subject_token_type": ACCESS_TOKEN,
                "audience": AUDIENCE,
                "scope": "orders.read orders.write",
            }
        ]

    @pytest.mark.asyncio
    async def test_no_scope_is_sent_when_none_is_asked_for(self):
        endpoint = TokenEndpoint()

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert "scope" not in endpoint.forms[0]

    @pytest.mark.asyncio
    async def test_the_audience_and_the_scopes_are_the_ones_asked_for_not_the_entrys(self):
        # The broker hands over what the tool asked for; the entry's own are what the broker falls back to.
        endpoint = TokenEndpoint(audiences=["orders-api", "ledger-api"])
        exchanger = _exchanger(endpoint, audience="orders-api", scopes=["orders.read"])

        issued = await exchanger.exchange(ALICE_TOKEN, "ledger-api", ["ledger.read"], None, PLAIN)

        assert (endpoint.forms[0]["audience"], endpoint.forms[0]["scope"]) == ("ledger-api", "ledger.read")
        assert _claims(issued.access_token)["aud"] == "ledger-api"

    @pytest.mark.asyncio
    async def test_the_subject_token_is_the_inbound_credential_under_the_type_the_entry_names(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"access_token": "issued", "token_type": "Bearer", "expires_in": 60})

        await _answering(handler, subject_token_type=ID_TOKEN).exchange("an-id-token", AUDIENCE, [], None, PLAIN)

        assert (seen[0]["subject_token"], seen[0]["subject_token_type"]) == (["an-id-token"], [ID_TOKEN])

    @pytest.mark.asyncio
    async def test_a_requested_token_type_is_sent_only_when_the_entry_names_one(self):
        plain, typed = TokenEndpoint(), TokenEndpoint()

        await _exchanger(plain).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)
        await _exchanger(typed, requested_token_type=ID_TOKEN).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert "requested_token_type" not in plain.forms[0]
        assert typed.forms[0]["requested_token_type"] == ID_TOKEN

    @pytest.mark.asyncio
    async def test_no_actor_token_and_no_resource_are_sent(self):
        # The agent acts through its client; and Keycloak, for one, takes no `resource`.
        endpoint = TokenEndpoint()
        actor = Principal(kind="agent", subject="billing", provider="agentkernel")

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, ["orders.read"], actor, BILLING)

        assert set(endpoint.forms[0]) == {"grant_type", "subject_token", "subject_token_type", "audience", "scope"}

    @pytest.mark.asyncio
    async def test_a_value_is_form_encoded(self):
        endpoint = TokenEndpoint(audiences=["https://api.example/orders?v=1&x=a b"], subject_tokens={"a+token/with=signs&more": "alice"})

        await _exchanger(endpoint).exchange("a+token/with=signs&more", "https://api.example/orders?v=1&x=a b", ["a.b"], None, PLAIN)

        assert endpoint.forms[0]["subject_token"] == "a+token/with=signs&more"
        assert endpoint.forms[0]["audience"] == "https://api.example/orders?v=1&x=a b"

    @pytest.mark.asyncio
    async def test_an_exchange_runs_off_the_event_loop(self):
        endpoint = TokenEndpoint()

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert endpoint.threads != [threading.get_ident()]

    def test_one_exchanger_serves_more_than_one_event_loop(self):
        endpoint = TokenEndpoint()
        exchanger = _exchanger(endpoint)
        issued = []

        def ask():
            issued.append(asyncio.run(exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)))

        workers = [threading.Thread(target=ask) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        assert len(issued) == 4 and all(_claims(token.access_token)["sub"] == "alice" for token in issued)


class TestTheClientAnExchangeIsMadeAs:
    """The agent's own client when it declares one, else the entry's default. Never one in place of a broken other."""

    @pytest.mark.asyncio
    async def test_an_agent_that_declares_a_client_exchanges_as_it(self):
        endpoint = TokenEndpoint()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert endpoint.authenticated == [(BILLING_CLIENT, "basic")]
        assert _claims(issued.access_token)["azp"] == BILLING_CLIENT

    @pytest.mark.asyncio
    async def test_an_agent_that_declares_none_exchanges_as_the_entrys_default(self):
        endpoint = TokenEndpoint()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert endpoint.authenticated == [(DEFAULT_CLIENT, "basic")]
        assert _claims(issued.access_token)["azp"] == DEFAULT_CLIENT

    @pytest.mark.asyncio
    async def test_with_neither_the_exchange_is_refused_here_naming_the_agent(self):
        endpoint = TokenEndpoint()

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint, client_id=None, client_secret_key=None).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == (
            "the token exchange for audience 'orders-api' has no client to ask as: agent 'support' declares none in its identity, "
            "and the exchanger names no default"
        )
        assert endpoint.requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("declared", "said"),
        [
            ({"client_id": BILLING_CLIENT}, "a client_id and no client_secret_key"),
            ({"client_secret_key": BILLING_SECRET_KEY}, "a client_secret_key and no client_id"),
        ],
        ids=["no-secret", "no-id"],
    )
    async def test_an_agent_that_declares_half_a_client_is_refused_and_not_given_the_default(self, declared, said):
        # The default client is another identity than the one the operator meant this agent to act as.
        endpoint = TokenEndpoint()

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, AgentIdentitySpec(subject="billing", **declared))

        assert str(refused.value) == f"agent 'billing' declares {said}: its identity needs both to exchange a token"
        assert endpoint.requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "declared",
        [{"client_id": ""}, {"client_secret_key": ""}, {"client_id": "", "client_secret_key": ""}],
        ids=["an-empty-id", "an-empty-secret-key", "both-empty"],
    )
    async def test_an_agent_that_declares_an_empty_client_is_refused_and_not_given_the_default(self, declared):
        # Empty is not absent: the default is for an agent that declares neither field.
        endpoint = TokenEndpoint()

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, AgentIdentitySpec(subject="billing", **declared))

        assert str(refused.value) == (
            "agent 'billing' declares a client with an empty client_id or client_secret_key: its identity needs both to exchange a token"
        )
        assert endpoint.requests == []

    @pytest.mark.asyncio
    async def test_an_empty_id_beside_a_secret_key_is_refused_as_half_a_client(self):
        odd = AgentIdentitySpec(subject="billing", client_id="", client_secret_key=BILLING_SECRET_KEY)

        with pytest.raises(CredentialError, match=r"^agent 'billing' declares a client_secret_key and no client_id: "):
            await _exchanger().exchange(ALICE_TOKEN, AUDIENCE, [], None, odd)

    def test_a_token_is_issued_by_the_endpoint_and_the_types_the_entry_names(self):
        # What the broker keeps a cached token apart by, beside the client: another endpoint, or another type of
        # token asked for or given, is another token.
        same = _exchanger().issued_by()
        assert _exchanger().issued_by() == same
        assert _exchanger(token_endpoint="https://idp-b.internal/token").issued_by() != same
        assert _exchanger(requested_token_type=ID_TOKEN).issued_by() != same
        assert _exchanger(subject_token_type=ID_TOKEN).issued_by() != same

    def test_a_token_is_issued_to_the_client_the_exchange_is_made_as(self):
        # What the broker keeps tokens apart by: the agent's own client, else the entry's default, else nobody.
        assert _exchanger().issued_to(BILLING) == BILLING_CLIENT
        assert _exchanger().issued_to(PLAIN) == DEFAULT_CLIENT
        assert _exchanger(client_id=None, client_secret_key=None).issued_to(PLAIN) == ""
        # Half a client is never the default's: the exchange itself will refuse it.
        assert _exchanger().issued_to(AgentIdentitySpec(subject="billing", client_id="")) == ""
        assert _exchanger().issued_to(AgentIdentitySpec(subject="billing", client_secret_key=BILLING_SECRET_KEY)) == ""

    @pytest.mark.asyncio
    async def test_an_agents_secret_that_is_not_set_is_refused_here_naming_the_secret_and_not_its_value(self, monkeypatch):
        monkeypatch.delenv(BILLING_SECRET_KEY)
        endpoint = TokenEndpoint()

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert str(refused.value) == (
            f"the token exchange for audience 'orders-api' has no client secret for agent 'billing': secret '{BILLING_SECRET_KEY}' not found"
        )
        assert endpoint.requests == []

    @pytest.mark.asyncio
    async def test_an_agents_secret_key_that_is_not_the_name_of_a_secret_is_refused_the_same_way(self):
        odd = AgentIdentitySpec(subject="billing", client_id=BILLING_CLIENT, client_secret_key="the secret itself")

        with pytest.raises(CredentialError) as refused:
            await _exchanger().exchange(ALICE_TOKEN, AUDIENCE, [], None, odd)

        # Not repeated: a key that is no name may be the secret itself, written where its name belongs.
        assert str(refused.value) == (
            "the token exchange for audience 'orders-api' has no client secret for agent 'billing': its client_secret_key is not the name of a secret"
        )

    @pytest.mark.asyncio
    async def test_a_default_client_whose_secret_is_gone_by_the_time_of_an_exchange_is_refused_here(self, monkeypatch):
        endpoint = TokenEndpoint()
        exchanger = _exchanger(endpoint)
        monkeypatch.delenv(DEFAULT_SECRET_KEY)

        with pytest.raises(CredentialError) as refused:
            await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == (
            f"the token exchange for audience 'orders-api' has no client secret for the exchanger's default client: secret '{DEFAULT_SECRET_KEY}' not found"
        )
        assert endpoint.requests == []

    @pytest.mark.asyncio
    async def test_a_secret_store_that_fails_is_reported_by_the_kind_of_failure(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Down(SecretProvider):
            def get_secret(self, key):
                raise ConnectionError(f"vault unreachable while reading {key} with token hvs.s3cret")

        monkeypatch.delenv(BILLING_SECRET_KEY)
        exchanger = _exchanger(client_id=None, client_secret_key=None, secrets=SecretManager(provider=_Down(), cache_ttl=0))

        with pytest.raises(CredentialError) as refused:
            await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert str(refused.value).startswith("the token exchange for audience 'orders-api' has no client secret for agent 'billing': ")
        assert "hvs.s3cret" not in str(refused.value)
        assert refused.value.__cause__ is None and refused.value.__context__ is None

    @pytest.mark.asyncio
    async def test_an_agents_secret_that_is_empty_is_refused_here(self):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return ""

        exchanger = _exchanger(client_id=None, client_secret_key=None, secrets=SecretManager(provider=_Vault(), cache_ttl=0))

        with pytest.raises(CredentialError) as refused:
            await exchanger.exchange(
                ALICE_TOKEN, AUDIENCE, [], None, AgentIdentitySpec(subject="billing", client_id="b", client_secret_key="UNSET_KEY")
            )

        assert (
            str(refused.value) == "the token exchange for audience 'orders-api' has no client secret for agent 'billing': secret 'UNSET_KEY' is empty"
        )

    @pytest.mark.asyncio
    async def test_a_secret_is_read_for_each_exchange_so_a_rotated_one_is_picked_up(self, monkeypatch):
        endpoint = TokenEndpoint()
        exchanger = _exchanger(endpoint)
        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        endpoint.clients[BILLING_CLIENT] = "rotated"
        monkeypatch.setenv(BILLING_SECRET_KEY, "rotated")
        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert endpoint.authenticated == [(BILLING_CLIENT, "basic"), (BILLING_CLIENT, "basic")]

    @pytest.mark.asyncio
    async def test_secrets_are_read_through_the_secret_manager_handed_over(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return {DEFAULT_SECRET_KEY: "vault-default", BILLING_SECRET_KEY: "vault-billing"}.get(key)

        monkeypatch.delenv(DEFAULT_SECRET_KEY)
        monkeypatch.delenv(BILLING_SECRET_KEY)
        endpoint = TokenEndpoint({DEFAULT_CLIENT: "vault-default", BILLING_CLIENT: "vault-billing"})
        exchanger = _exchanger(endpoint, secrets=SecretManager(provider=_Vault(), cache_ttl=0))

        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)
        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert endpoint.authenticated == [(DEFAULT_CLIENT, "basic"), (BILLING_CLIENT, "basic")]


class TestHowTheClientAuthenticates:
    @pytest.mark.asyncio
    async def test_basic_is_the_default_and_puts_nothing_of_the_client_in_the_form(self):
        endpoint = TokenEndpoint()

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        expected = base64.b64encode(f"{DEFAULT_CLIENT}:{DEFAULT_SECRET}".encode()).decode()
        assert endpoint.requests[0].headers["Authorization"] == f"Basic {expected}"
        assert not {"client_id", "client_secret"} & set(endpoint.forms[0])

    @pytest.mark.asyncio
    async def test_basic_form_encodes_the_id_and_the_secret_before_it_encodes_them(self, monkeypatch):
        # RFC 6749 section 2.3.1. A token endpoint that follows it (Keycloak does) decodes them again, so a
        # secret sent as it is would arrive as another one wherever it holds a `+` or a `%`.
        client_id, secret = "billing agent+1", "p@ss:w%rd+ é/="
        monkeypatch.setenv(BILLING_SECRET_KEY, secret)
        endpoint = TokenEndpoint({client_id: secret})
        agent = AgentIdentitySpec(subject="billing", client_id=client_id, client_secret_key=BILLING_SECRET_KEY)

        await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, agent)

        expected = base64.b64encode(f"{quote_plus(client_id)}:{quote_plus(secret)}".encode()).decode()
        assert endpoint.requests[0].headers["Authorization"] == f"Basic {expected}"
        assert endpoint.authenticated == [(client_id, "basic")]

    @pytest.mark.asyncio
    async def test_post_sends_the_client_in_the_form_and_no_authorization_header(self):
        endpoint = TokenEndpoint()

        await _exchanger(endpoint, client_auth="post").exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert "Authorization" not in endpoint.requests[0].headers
        assert (endpoint.forms[0]["client_id"], endpoint.forms[0]["client_secret"]) == (BILLING_CLIENT, BILLING_SECRET)
        assert endpoint.authenticated == [(BILLING_CLIENT, "post")]


class TestTheAnswer:
    """RFC 8693 section 2.2.1: the token, how it is presented, and how long it lasts."""

    @pytest.mark.asyncio
    async def test_the_issued_token_is_the_answers_and_expires_when_it_says(self):
        endpoint = TokenEndpoint(lifetime=120)
        before = time.time()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, ["orders.read"], None, BILLING)

        assert isinstance(issued, IssuedToken)
        claims = _claims(issued.access_token)
        assert (claims["sub"], claims["azp"], claims["aud"], claims["scope"]) == ("alice", BILLING_CLIENT, AUDIENCE, "orders.read")
        assert issued.token_type == "Bearer"
        assert before + 120 <= issued.expires_at <= time.time() + 120

    @pytest.mark.asyncio
    async def test_without_expires_in_the_expiry_is_the_tokens_own(self):
        # `expires_in` is only recommended. A JWT says when it expires; nothing here trusts the claim beyond that.
        endpoint = TokenEndpoint(lifetime=240)
        endpoint.answer = {"expires_in": None}

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert issued.expires_at == _claims(issued.access_token)["exp"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("expires_in", [None, "300", True, [300], {"seconds": 300}], ids=["none", "a-string", "a-boolean", "a-list", "an-object"])
    async def test_a_token_whose_lifetime_cannot_be_read_expires_now_so_nothing_keeps_it(self, expires_in):
        endpoint = TokenEndpoint()
        endpoint.answer = {"access_token": "an-opaque-token", "expires_in": expires_in}
        before = time.time()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert issued.access_token == "an-opaque-token"
        assert before <= issued.expires_at <= time.time()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "lifetime", ["Infinity", "NaN", "-Infinity", "1e999", "1" + "0" * 400], ids=["inf", "nan", "-inf", "1e999", "a-huge-integer"]
    )
    async def test_a_lifetime_that_is_not_a_finite_number_is_not_read(self, lifetime):
        # Python reads these from JSON. A token that never expires would never leave the store.
        answer = f'{{"access_token": "an-opaque-token", "token_type": "Bearer", "expires_in": {lifetime}}}'
        before = time.time()

        issued = await _answering(lambda request: httpx.Response(200, text=answer)).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert before <= issued.expires_at <= time.time()

    @pytest.mark.asyncio
    async def test_a_token_whose_own_expiry_is_not_finite_expires_now(self):
        endpoint = TokenEndpoint()
        endpoint.answer = {"access_token": _jwt(sub="alice", exp=float("inf")), "expires_in": None}
        before = time.time()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert before <= issued.expires_at <= time.time()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("expires_in", "lasts"), [(90, 90), (0.5, 0.5), (0, 0), (-5, -5)])
    async def test_expires_in_is_a_number_of_seconds_from_now(self, expires_in, lasts):
        endpoint = TokenEndpoint()
        endpoint.answer = {"expires_in": expires_in}
        before = time.time()

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert before + lasts <= issued.expires_at <= time.time() + lasts

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("answered", "kept"), [("Bearer", "Bearer"), ("bearer", "bearer"), (None, "Bearer"), (7, "Bearer"), ("", "Bearer")])
    async def test_the_token_type_is_the_answers_and_bearer_when_it_gives_none(self, answered, kept):
        endpoint = TokenEndpoint()
        endpoint.answer = {"token_type": answered}

        assert (await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)).token_type == kept

    @pytest.mark.asyncio
    @pytest.mark.parametrize("token_type", ["N_A", "DPoP", "mac", "Bearer "])
    async def test_an_access_token_that_is_not_a_bearer_token_is_refused(self, token_type):
        # A tool sends what it is handed as `Authorization: Bearer`. `N_A` says it is no access token at all, and
        # a DPoP-bound one needs a proof nobody here makes.
        endpoint = TokenEndpoint()
        endpoint.answer = {"token_type": token_type}

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == "the token exchange for audience 'orders-api' failed: an answer whose token is not a bearer token"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("issued", [ID_TOKEN, "urn:ietf:params:oauth:token-type:refresh_token", "urn:ietf:params:oauth:token-type:jwt"])
    async def test_a_token_of_another_type_than_the_one_asked_for_is_refused(self, issued):
        # Nothing was asked for by name, so an access token was: an ID token handed back in its place is not one.
        endpoint = TokenEndpoint()
        endpoint.answer = {"issued_token_type": issued}

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == "the token exchange for audience 'orders-api' failed: an answer whose token is not of the type asked for"

    @pytest.mark.asyncio
    async def test_a_requested_type_is_what_the_answer_is_held_to(self):
        endpoint = TokenEndpoint()
        asking_for_an_id_token = _exchanger(endpoint, requested_token_type=ID_TOKEN)

        # An ID token is no access token, so `N_A` is what RFC 8693 has the endpoint say of it.
        endpoint.answer = {"token_type": "N_A"}
        assert (await asking_for_an_id_token.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)).token_type == "N_A"

        endpoint.answer = {"issued_token_type": ACCESS_TOKEN}
        with pytest.raises(CredentialError, match=r"failed: an answer whose token is not of the type asked for$"):
            await asking_for_an_id_token.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("token_type", ["DPoP", "mac", "dpop"])
    async def test_a_token_of_a_type_asked_for_by_name_is_still_refused_when_it_needs_a_proof(self, token_type):
        # Whatever was asked for, a tool sends what it gets as it is: a token bound to a proof is of no use to it.
        endpoint = TokenEndpoint()
        endpoint.answer = {"token_type": token_type}

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint, requested_token_type=ID_TOKEN).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == "the token exchange for audience 'orders-api' failed: an answer whose token is not a bearer token"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("token_type", ["Bearer", "N_A", "n_a"])
    async def test_a_token_of_a_type_asked_for_by_name_may_be_a_bearer_token_or_no_access_token(self, token_type):
        endpoint = TokenEndpoint()
        endpoint.answer = {"token_type": token_type}

        assert (await _exchanger(endpoint, requested_token_type=ID_TOKEN).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)).token_type == token_type

    @pytest.mark.asyncio
    @pytest.mark.parametrize("issued", [None, "", 7])
    async def test_an_answer_that_names_no_issued_type_is_taken_as_the_one_asked_for(self, issued):
        # RFC 8693 requires the field; an endpoint that leaves it out is not refused for that alone.
        endpoint = TokenEndpoint()
        endpoint.answer = {"issued_token_type": issued}

        assert (await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)).access_token

    @pytest.mark.asyncio
    async def test_what_else_the_answer_holds_is_not_read(self):
        endpoint = TokenEndpoint()
        endpoint.answer = {"refresh_token": "a-refresh-token", "not-before-policy": 0}

        issued = await _exchanger(endpoint).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert "a-refresh-token" not in repr(issued.model_dump())


class TestWhenTheExchangeIsRefused:
    """A `CredentialError` with the audience and the endpoint's error code: never a token, a secret or what the endpoint wrote."""

    @pytest.mark.asyncio
    async def test_a_refusal_carries_the_error_code_and_nothing_else_of_the_answer(self):
        endpoint = TokenEndpoint()

        with pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, "ledger-api", [], None, PLAIN)

        assert str(refused.value) == "the token exchange for audience 'ledger-api' was refused: invalid_request"
        assert refused.value.__cause__ is None and refused.value.__context__ is None

    @pytest.mark.asyncio
    async def test_a_subject_token_the_endpoint_does_not_know_is_refused(self):
        with pytest.raises(CredentialError, match=r"^the token exchange for audience 'orders-api' was refused: invalid_request$"):
            await _exchanger().exchange("a-token-from-elsewhere", AUDIENCE, [], None, PLAIN)

    @pytest.mark.asyncio
    async def test_a_client_the_endpoint_does_not_know_is_refused(self, monkeypatch):
        monkeypatch.setenv(BILLING_SECRET_KEY, "not-the-secret")

        with pytest.raises(CredentialError) as refused:
            await _exchanger().exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert str(refused.value) == "the token exchange for audience 'orders-api' was refused: invalid_client"
        assert "not-the-secret" not in str(refused.value)

    @pytest.mark.asyncio
    async def test_what_the_endpoint_wrote_is_logged_for_whoever_turns_debug_on(self, caplog):
        endpoint = TokenEndpoint()

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError) as refused:
            await _exchanger(endpoint).exchange(ALICE_TOKEN, "ledger-api", [], None, PLAIN)

        assert "Requested audience not available" not in str(refused.value)
        assert (
            "The token endpoint refused the exchange for audience 'ledger-api' (HTTP 400, invalid_request): Requested audience not available: ledger-api"
            in caplog.text
        )

    @pytest.mark.asyncio
    async def test_a_description_that_quotes_the_token_or_the_secret_is_logged_without_them(self, caplog):
        def handler(request: httpx.Request) -> httpx.Response:
            description = f"token {ALICE_TOKEN} was presented by {BILLING_CLIENT} with {BILLING_SECRET}"
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": description})

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError) as refused:
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert str(refused.value) == "the token exchange for audience 'orders-api' was refused: invalid_grant"
        assert ALICE_TOKEN not in caplog.text and BILLING_SECRET not in caplog.text
        assert "token <subject token> was presented by billing-agent with <client secret>" in caplog.text

    @pytest.mark.asyncio
    async def test_a_token_is_struck_out_before_the_description_is_cut_so_none_of_it_is_left(self, caplog):
        handler = lambda request: httpx.Response(400, json={"error": "invalid_grant", "error_description": "x" * 490 + ALICE_TOKEN})  # noqa: E731

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert ALICE_TOKEN[:10] not in caplog.text
        assert "x" * 490 + "<subject t" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body", [{"error": "invalid_grant"}, {"error": "invalid_grant", "error_description": ""}, {"error": "invalid_grant", "error_description": 7}]
    )
    async def test_a_refusal_the_endpoint_does_not_describe_logs_nothing(self, body, caplog):
        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError, match="was refused: invalid_grant$"):
            await _answering(lambda request: httpx.Response(400, json=body)).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert [record for record in caplog.records if record.name == LOGGER] == []

    @pytest.mark.asyncio
    async def test_a_failure_with_no_oauth_error_logs_nothing_of_its_body(self, caplog):
        handler = lambda request: httpx.Response(502, text=f"<html>bad gateway while forwarding {ALICE_TOKEN}</html>")  # noqa: E731

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert [record for record in caplog.records if record.name == LOGGER] == []

    @pytest.mark.asyncio
    async def test_a_long_description_is_logged_in_part(self, caplog):
        handler = lambda request: httpx.Response(400, json={"error": "invalid_request", "error_description": "x" * 5000})  # noqa: E731

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert "x" * 500 in caplog.text and "x" * 501 not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"error": f"the token {ALICE_TOKEN} is not valid"},
            {"error": "x" * 65},
            {"error": "invalid grant"},
            {"error": ""},
            {"error": 400},
            {"error": {"code": "invalid_grant"}},
            {"message": "Bad Request"},
            ["invalid_grant"],
            "invalid_grant",
        ],
        ids=["a-sentence-with-the-token", "too-long", "with-a-space", "empty", "a-number", "an-object", "no-error", "a-list", "a-string"],
    )
    async def test_an_error_that_is_not_a_code_is_reported_by_its_status_alone(self, body):
        with pytest.raises(CredentialError) as refused:
            await _answering(lambda request: httpx.Response(400, json=body)).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(refused.value) == "the token exchange for audience 'orders-api' failed: HTTP 400"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", ["invalid_target", "access_denied", "urn.example.error-1"])
    async def test_any_error_that_is_a_code_is_reported(self, code):
        handler = lambda request: httpx.Response(403, json={"error": code})  # noqa: E731

        with pytest.raises(CredentialError, match=rf"^the token exchange for audience 'orders-api' was refused: {code}$"):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "echoed",
        [
            "opaque-token-1",
            "opaque",
            "xx-opaque-token-1-xx",
            "prefix-opaque-token",
            BILLING_SECRET,
            BILLING_SECRET[:8],
            "x." + BILLING_SECRET[2:12],
            quote_plus("s3cret+with%signs"),
        ],
        ids=[
            "the-token",
            "part-of-the-token",
            "the-token-inside-more",
            "part-of-the-token-inside-more",
            "the-secret",
            "part-of-the-secret",
            "part-of-the-secret-inside-more",
            "the-secret-as-it-was-sent",
        ],
    )
    async def test_an_error_that_repeats_what_was_sent_is_not_a_code(self, echoed, monkeypatch, caplog):
        # A short opaque token, or a secret, is shaped like a code. An endpoint that puts one in `error` must not
        # get it repeated to the tool (and from there to the model) or into the log.
        monkeypatch.setenv(BILLING_SECRET_KEY, "s3cret+with%signs" if "%" in echoed else BILLING_SECRET)
        handler = lambda request: httpx.Response(400, json={"error": echoed, "error_description": "see the error"})  # noqa: E731

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError) as refused:
            await _answering(handler, client_auth="post").exchange("opaque-token-1", AUDIENCE, [], None, BILLING)

        assert str(refused.value) == "the token exchange for audience 'orders-api' failed: HTTP 400"
        assert echoed not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("client_auth", ["basic", "post"])
    async def test_a_description_that_quotes_a_credential_as_it_was_sent_is_logged_without_it(self, client_auth, monkeypatch, caplog):
        # On the wire the secret is form-encoded, and under Basic it is Base64-encoded with the client's id.
        secret = "s3cret+with%signs and a space"
        token = "a token/with+signs"
        monkeypatch.setenv(BILLING_SECRET_KEY, secret)
        basic = base64.b64encode(f"{quote_plus(BILLING_CLIENT)}:{quote_plus(secret)}".encode()).decode()

        def handler(request: httpx.Request) -> httpx.Response:
            description = f"form secret {quote_plus(secret)}, header {basic}, token {quote_plus(token)}, raw {secret} and {token}"
            return httpx.Response(400, json={"error": "invalid_client", "error_description": description})

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(CredentialError):
            await _answering(handler, client_auth=client_auth).exchange(token, AUDIENCE, [], None, BILLING)

        for sent in (secret, quote_plus(secret), token, quote_plus(token), *([basic] if client_auth == "basic" else [])):
            assert sent not in caplog.text
        assert "form secret <client secret>, " in caplog.text and "token <subject token>, raw <client secret> and <subject token>" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 404, 500, 502, 503])
    async def test_a_failure_with_no_oauth_error_is_reported_by_its_status(self, status):
        handler = lambda request: httpx.Response(status, text=f"<html>gateway error for {ALICE_TOKEN}</html>")  # noqa: E731

        with pytest.raises(CredentialError) as failed:
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(failed.value) == f"the token exchange for audience 'orders-api' failed: HTTP {status}"
        assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_a_redirect_is_not_followed(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(307, headers={"Location": "https://elsewhere.test/token"})

        with pytest.raises(CredentialError, match=r"^the token exchange for audience 'orders-api' failed: HTTP 307$"):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        # The subject token and the client's secret went to the endpoint that was named, and nowhere else.
        assert seen == [ENDPOINT]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [201, 202, 204])
    async def test_only_a_200_is_a_token(self, status):
        handler = lambda request: httpx.Response(status, json={"access_token": "issued", "token_type": "Bearer", "expires_in": 60})  # noqa: E731

        with pytest.raises(CredentialError, match=rf"^the token exchange for audience 'orders-api' failed: HTTP {status}$"):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", ["<html>ok</html>", "", '["issued"]', '"issued"'], ids=["html", "empty", "a-list", "a-string"])
    async def test_an_answer_that_is_not_a_json_object_is_a_failure(self, answer):
        with pytest.raises(CredentialError) as failed:
            await _answering(lambda request: httpx.Response(200, text=answer)).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert str(failed.value) == "the token exchange for audience 'orders-api' failed: an answer that is not a JSON object"
        assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{}, {"access_token": ""}, {"access_token": None}, {"access_token": 7}, {"token": "issued"}])
    async def test_an_answer_with_no_token_is_a_failure(self, answer):
        with pytest.raises(CredentialError, match=r"^the token exchange for audience 'orders-api' failed: an answer with no token$"):
            await _answering(lambda request: httpx.Response(200, json=answer)).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [httpx.ConnectError("refused"), httpx.ReadTimeout("no answer in 10s")],
        ids=["an-unreachable-endpoint", "a-timeout"],
    )
    async def test_a_request_that_gets_no_answer_raises_what_the_client_raised_for_the_broker_to_report(self, failure):
        def handler(request: httpx.Request) -> httpx.Response:
            raise failure

        with pytest.raises(type(failure)):
            await _answering(handler).exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)


class TestSettingsThatCannotBeUsed:
    """Each is refused when the exchanger is built, naming the setting. Nothing is sent."""

    def test_an_entry_without_its_block(self):
        entry = _ExchangerConfig.model_construct(audience=AUDIENCE, type="rfc8693", scopes=[], rfc8693=None)

        with pytest.raises(AKConfigError) as refused:
            RFC8693TokenExchanger(entry)

        assert (
            str(refused.value)
            == "identity.credentials.exchangers[]: the exchanger for audience 'orders-api' is of type rfc8693 and has no rfc8693 block"
        )

    @pytest.mark.parametrize("token_endpoint", ["idp.internal/token", "ftp://idp.internal/token", "https://", "", "https://idp.internal/token#frag"])
    def test_a_token_endpoint_that_is_not_an_http_address(self, token_endpoint):
        with pytest.raises(AKConfigError) as refused:
            _exchanger(token_endpoint=token_endpoint)

        assert str(refused.value) == (
            f"identity.credentials.exchangers[].rfc8693.token_endpoint ('{token_endpoint}') for audience 'orders-api' "
            "is not an http or https address with no fragment"
        )

    @pytest.mark.parametrize(
        "token_endpoint", ["https://oak:hunter2@[bad]/token", "oak:hunter2@idp.internal/token"], ids=["cannot-be-read", "no-scheme"]
    )
    def test_a_token_endpoint_that_is_no_address_and_may_hold_a_password_is_not_repeated(self, token_endpoint):
        with pytest.raises(AKConfigError) as refused:
            _exchanger(token_endpoint=token_endpoint)

        assert str(refused.value) == (
            "identity.credentials.exchangers[].rfc8693.token_endpoint for audience 'orders-api' is not an http or https address with no fragment"
        )

    def test_a_token_endpoint_that_carries_credentials_and_is_not_repeated(self):
        with pytest.raises(AKConfigError) as refused:
            _exchanger(token_endpoint="https://oak:hunter2@idp.internal/token")

        assert str(refused.value) == (
            "identity.credentials.exchangers[].rfc8693.token_endpoint for audience 'orders-api' carries credentials: "
            "name the client in client_id and its secret in client_secret_key"
        )

    @pytest.mark.asyncio
    async def test_a_token_endpoint_may_have_a_query(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json={"access_token": "issued", "token_type": "Bearer", "expires_in": 60})

        await _answering(handler, token_endpoint="https://idp.test/token?tenant=corp").exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)

        assert seen == ["https://idp.test/token?tenant=corp"]

    def test_a_default_client_whose_secret_is_not_set(self, monkeypatch):
        monkeypatch.delenv(DEFAULT_SECRET_KEY)

        with pytest.raises(AKConfigError) as refused:
            _exchanger()

        assert str(refused.value).startswith(
            f"identity.credentials.exchangers[].rfc8693.client_secret_key for audience 'orders-api': secret '{DEFAULT_SECRET_KEY}' not found"
        )

    def test_a_default_client_whose_secret_key_is_not_the_name_of_a_secret(self):
        with pytest.raises(AKConfigError) as refused:
            _exchanger(client_secret_key="the secret itself")

        # Not repeated: it may be the secret itself, written where its name belongs.
        assert (
            str(refused.value) == "identity.credentials.exchangers[].rfc8693.client_secret_key for audience 'orders-api' is not the name of a secret"
        )

    def test_a_default_client_whose_secret_is_empty(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return ""

        monkeypatch.delenv(DEFAULT_SECRET_KEY)

        with pytest.raises(AKConfigError) as refused:
            _exchanger(secrets=SecretManager(provider=_Vault(), cache_ttl=0))

        assert str(refused.value) == (
            f"identity.credentials.exchangers[].rfc8693.client_secret_key for audience 'orders-api': secret '{DEFAULT_SECRET_KEY}' is empty"
        )

    def test_an_exchanger_with_no_default_client_reads_no_secret_when_it_is_built(self, monkeypatch):
        monkeypatch.delenv(DEFAULT_SECRET_KEY)
        monkeypatch.delenv(BILLING_SECRET_KEY)

        assert isinstance(_exchanger(client_id=None, client_secret_key=None), RFC8693TokenExchanger)


class TestTheExchanger:
    def test_it_keeps_the_audience_and_the_scopes_of_its_entry_and_what_it_issues_may_be_cached(self):
        exchanger = _exchanger(scopes=["orders.read"])

        assert isinstance(exchanger, TokenExchanger)
        assert (exchanger.audience, exchanger.scopes) == (AUDIENCE, ["orders.read"])
        # A token of its own for the audience, unlike passthrough's: the broker may keep it until it nears its expiry.
        assert RFC8693TokenExchanger.cacheable is True

    def test_nothing_is_sent_when_it_is_built(self):
        endpoint = TokenEndpoint()

        _exchanger(endpoint)

        assert endpoint.requests == []

    def test_one_client_is_kept_and_does_not_follow_a_redirect(self):
        exchanger = RFC8693TokenExchanger(_entry())

        # Kept for the life of the exchanger, so a connection is reused; synchronous, so it belongs to no event loop.
        assert isinstance(exchanger._client, httpx.Client)
        assert exchanger._client.follow_redirects is False
        assert exchanger._client.timeout == httpx.Timeout(10.0)

    def test_the_timeout_is_the_entrys(self):
        assert RFC8693TokenExchanger(_entry(timeout=2.5))._client.timeout == httpx.Timeout(2.5)

    @pytest.mark.asyncio
    async def test_a_cookie_the_endpoint_sets_is_neither_kept_nor_sent_with_the_next_exchange(self):
        # The client is shared by every caller and agent: a cookie one answer set would travel with the next
        # caller's token.
        cookies: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            cookies.append(request.headers.get("Cookie"))
            answer = {"access_token": "issued", "token_type": "Bearer", "expires_in": 60}
            return httpx.Response(200, json=answer, headers={"Set-Cookie": "AUTH_SESSION=alice; Path=/"})

        exchanger = RFC8693TokenExchanger(_entry(), transport=httpx.MockTransport(handler))
        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, PLAIN)
        await exchanger.exchange(ALICE_TOKEN, AUDIENCE, [], None, BILLING)

        assert cookies == [None, None]
        assert len(exchanger._client.cookies) == 0

    @pytest.mark.parametrize("token_endpoint", ["http://idp.internal/token", "http://10.0.0.7:8080/realms/corp/token", "http://keycloak:8080/token"])
    def test_a_plain_http_endpoint_on_another_host_is_warned_about_when_it_is_built(self, token_endpoint, caplog):
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            RFC8693TokenExchanger(_entry(token_endpoint=token_endpoint))

        assert [record.levelname for record in caplog.records] == ["WARNING"]
        assert caplog.records[0].getMessage() == (
            "identity.credentials.exchangers[].rfc8693.token_endpoint for audience 'orders-api' is plain http to another host: the caller's "
            "token and the client's secret are sent unencrypted unless the network between them encrypts. Use https outside development"
        )

    @pytest.mark.parametrize(
        "token_endpoint",
        [ENDPOINT, "http://localhost:8080/realms/corp/token", "http://127.0.0.1:8080/token", "http://[::1]:8080/token", "http://idp.localhost/token"],
    )
    def test_https_and_this_machine_are_not_warned_about(self, token_endpoint, caplog):
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            RFC8693TokenExchanger(_entry(token_endpoint=token_endpoint))

        assert caplog.records == []


class TestTheFactory:
    @pytest.mark.parametrize("name", ["rfc8693", "RFC8693"])
    def test_the_rfc8693_type_builds_the_exchanger_from_its_entry(self, name):
        entry = _ExchangerConfig.model_validate(
            {"audience": AUDIENCE, "type": name, "scopes": ["orders.read"], "rfc8693": {"token_endpoint": ENDPOINT, "timeout": 3}}
        )

        exchanger = TokenExchangerFactory.create(entry, inbound_ttl=300)

        assert isinstance(exchanger, RFC8693TokenExchanger)
        assert (exchanger.audience, exchanger.scopes) == (AUDIENCE, ["orders.read"])
        assert exchanger._client.timeout == httpx.Timeout(3.0)

    def test_it_is_built_beside_the_other_exchangers_of_the_block(self):
        config = _CredentialsConfig.model_validate(
            {
                "exchangers": [
                    {"audience": "https://api.dev.example"},
                    {"audience": AUDIENCE, "type": "rfc8693", "rfc8693": {"token_endpoint": ENDPOINT}},
                ]
            }
        )

        exchangers = TokenExchangerFactory.create_all(config)

        assert isinstance(exchangers[AUDIENCE], RFC8693TokenExchanger)
        assert sorted(exchangers) == sorted([AUDIENCE, "https://api.dev.example"])

    def test_the_identity_package_exports_it(self):
        import agentkernel.identity as identity

        assert identity.RFC8693TokenExchanger is RFC8693TokenExchanger


class TestThroughTheBroker:
    """The exchanger behind the real broker: what a tool's ``token_for`` gets from it."""

    @pytest.fixture
    def endpoint(self):
        return TokenEndpoint()

    @pytest.fixture
    def manager(self, credentials, endpoint):
        block = {"token_endpoint": ENDPOINT, "client_id": DEFAULT_CLIENT, "client_secret_key": DEFAULT_SECRET_KEY}
        manager = credentials(exchangers=[{"audience": AUDIENCE, "type": "rfc8693", "scopes": ["orders.read"], "rfc8693": block}])
        # Asked through a stand-in from here on: the client it built reaches the network.
        manager.exchangers[AUDIENCE]._client = httpx.Client(transport=endpoint.transport)
        return manager

    @pytest_asyncio.fixture
    async def principal(self, manager) -> Principal:
        return await manager.retain(Principal(subject="alice", provider="oidc", namespace="https://idp.test/realms/corp"), ALICE_TOKEN)

    @pytest.mark.asyncio
    async def test_a_tool_gets_a_token_for_the_audience_issued_to_its_agents_client(self, manager, principal):
        token = await manager.broker(principal, "billing", BILLING).token_for(AUDIENCE)

        claims = _claims(token)
        # For the user, to the agent's client, for the audience, with the scopes the entry asks for by default.
        assert (claims["sub"], claims["azp"], claims["aud"], claims["scope"]) == ("alice", BILLING_CLIENT, AUDIENCE, "orders.read")
        assert token != ALICE_TOKEN

    @pytest.mark.asyncio
    async def test_the_token_is_kept_so_the_endpoint_is_asked_once(self, manager, principal, endpoint):
        broker = manager.broker(principal, "billing", BILLING)

        assert await broker.token_for(AUDIENCE) == await broker.token_for(AUDIENCE)
        assert len(endpoint.requests) == 1

    @pytest.mark.asyncio
    async def test_each_agent_exchanges_as_itself_and_is_kept_its_own_token(self, manager, principal, endpoint):
        billing = await manager.broker(principal, "billing", BILLING).token_for(AUDIENCE)
        support = await manager.broker(principal, "support", PLAIN).token_for(AUDIENCE)

        assert (_claims(billing)["azp"], _claims(support)["azp"]) == (BILLING_CLIENT, DEFAULT_CLIENT)
        assert endpoint.authenticated == [(BILLING_CLIENT, "basic"), (DEFAULT_CLIENT, "basic")]

    @pytest.mark.asyncio
    async def test_a_kept_token_is_not_served_once_the_agent_exchanges_as_another_client(self, manager, principal, endpoint, monkeypatch):
        # The same caller, agent id, audience and inbound credential, as during a deployment that gives the agent
        # a client of its own: the token issued to the default client is not the new client's to use.
        monkeypatch.setenv("BILLING_V2_SECRET", "v2-s3cret")
        endpoint.clients["billing-agent-v2"] = "v2-s3cret"
        moved = AgentIdentitySpec(subject="billing", client_id="billing-agent-v2", client_secret_key="BILLING_V2_SECRET")

        before = await manager.broker(principal, "billing", AgentIdentitySpec(subject="billing")).token_for(AUDIENCE)
        after = await manager.broker(principal, "billing", moved).token_for(AUDIENCE)

        assert (_claims(before)["azp"], _claims(after)["azp"]) == (DEFAULT_CLIENT, "billing-agent-v2")

    @pytest.mark.asyncio
    async def test_a_token_whose_lifetime_cannot_be_read_is_handed_over_and_not_kept(self, manager, principal, endpoint):
        endpoint.answer = {"access_token": "an-opaque-token", "expires_in": None}
        broker = manager.broker(principal, "billing", BILLING)

        assert (await broker.token_for(AUDIENCE), await broker.token_for(AUDIENCE)) == ("an-opaque-token", "an-opaque-token")
        assert len(endpoint.requests) == 2

    @pytest.mark.asyncio
    async def test_a_refusal_reaches_the_tool_with_the_endpoints_error_code(self, manager, principal, endpoint):
        endpoint.audiences.clear()

        with pytest.raises(CredentialError, match=r"^the token exchange for audience 'orders-api' was refused: invalid_request$"):
            await manager.broker(principal, "billing", BILLING).token_for(AUDIENCE)

    @pytest.mark.asyncio
    async def test_an_endpoint_that_cannot_be_reached_is_reported_by_the_kind_of_failure(self, manager, principal):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"refused while sending {ALICE_TOKEN}")

        manager.exchangers[AUDIENCE]._client = httpx.Client(transport=httpx.MockTransport(handler))

        with pytest.raises(CredentialError) as failed:
            await manager.broker(principal, "billing", BILLING).token_for(AUDIENCE)

        assert str(failed.value) == "the token exchange for audience 'orders-api' failed: ConnectError"
