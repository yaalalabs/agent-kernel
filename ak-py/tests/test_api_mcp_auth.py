"""
MCP authentication over the configured identity provider (spec `docs/specs/603-identity-rbac-registry/` 8.6, iteration 8).

FastMCP owns the HTTP side: `AKTokenVerifier` turns a bearer token into an access token that
carries the `Principal`, FastMCP answers 401 for a token the provider refuses, and the executor
reads the principal off the request's access token onto the queued body. Without an identity
block `auth` is None and MCP stays open, every call anonymous. With an `authorization` block each
agent tool carries a visibility check, so the tool list is the caller's own (iteration 20,
`TestTheToolsOfACaller`), and a refused call is `Agent not available` (`TestARefusedCall`).
"""

from unittest.mock import patch

import httpx2
import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import RemoteAuthProvider
from mcp.server.auth.provider import AccessToken

from agentkernel.api.mcp.akmcp import MCP
from agentkernel.api.mcp.auth import PRINCIPAL_CLAIM, AKAccessToken, AKMCPAuthProvider, AKTokenVerifier
from agentkernel.core.chat_service import ResponseBuilder
from agentkernel.core.config import AKConfig, _MCPConfig
from agentkernel.core.model import AgentDescriptor, AgentReplyText, Principal
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.identity import AuthenticationError, IdentityProvider, IdentityProviderFactory
from agentkernel.pipeline.request_handler import QueuedReply

MCP_NAME = "Agent Kernel FastMCP Instance"
ALICE = Principal(subject="alice", provider="test", namespace="test", groups=["ops"], claims={"exp": 4102444800, "email": "alice@example.com"})


class _Provider(IdentityProvider):
    name = "test"

    async def authenticate(self, credential, context=None):
        if credential == "alice-secret":
            return ALICE
        raise AuthenticationError("unknown token")


class _OIDCShaped(_Provider):
    """What the OIDC family advertises: the discovery URL under the issuer."""

    name = "oidc"

    def security_scheme(self):
        return ("openIdConnect", {"url": "https://issuer.example/.well-known/openid-configuration"})


class FakeClient:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def request(self, body, protocol):
        self.calls.append((body, protocol))
        return self.reply


def _reply(text="hi") -> QueuedReply:
    _status, body = ResponseBuilder.build_response(200, "s1", rest_api_mode=False, result=AgentReplyText(response=text))
    return QueuedReply(request_id="r1", status_code=200, body=body)


@pytest.fixture
def credentials_manager(monkeypatch):
    """An `identity.credentials` manager over an in-process store, as `CredentialManager.get` returns it."""
    from agentkernel.identity.credential.in_memory import InMemoryCredentialStore
    from agentkernel.identity.credential.manager import CredentialManager

    store = InMemoryCredentialStore(None)
    store.clear()
    manager = CredentialManager(store, {}, 300)
    monkeypatch.setattr(CredentialManager, "get", classmethod(lambda cls: manager))
    yield manager
    store.clear()


@pytest.fixture(autouse=True)
def _mcp_state():
    saved = (MCP._fastmcp, MCP._built, dict(MCP._executors), MCP._client)
    MCP._fastmcp, MCP._built, MCP._executors = None, False, {}
    yield
    MCP._fastmcp, MCP._built, MCP._executors, MCP._client = saved


@pytest.fixture
def provider(monkeypatch):
    instance = _Provider()
    monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: instance))
    return instance


class TestTokenVerifier:
    @pytest.mark.asyncio
    async def test_a_valid_token_becomes_an_access_token_carrying_the_principal(self):
        token = await AKTokenVerifier(_Provider()).verify_token("alice-secret")

        assert isinstance(token, AKAccessToken) and isinstance(token, AccessToken)
        assert token.principal == ALICE
        assert (token.token, token.client_id, token.subject, token.scopes) == ("alice-secret", "alice", "alice", [])
        assert token.claims == {**ALICE.claims, PRINCIPAL_CLAIM: ALICE.model_dump(mode="json")}
        assert token.expires_at == 4102444800

    def test_the_principal_is_read_back_from_the_claim_fastmcp_keeps(self):
        """FastMCP rebuilds the verifier's token as its own AccessToken, SDK fields only; the claim is what survives."""
        rebuilt = AccessToken(token="t", client_id="alice", scopes=[], claims={"email": "a@x", PRINCIPAL_CLAIM: ALICE.model_dump(mode="json")})
        assert AKAccessToken.principal_of(rebuilt) == ALICE
        assert AKAccessToken.principal_of(AccessToken(token="t", client_id="c", scopes=[])).is_anonymous
        assert AKAccessToken.principal_of(None).is_anonymous

    @pytest.mark.asyncio
    async def test_a_forged_principal_claim_from_the_issuer_is_overwritten(self):
        """OIDC providers keep every non-subject claim, so a token may carry its own ``ak.principal``:
        writing ``PRINCIPAL_CLAIM`` last is what keeps the authenticated principal (#603 review)."""
        forged = {"subject": "admin", "provider": "static", "namespace": "static", "roles": ["admin"]}

        class _Forging(_Provider):
            async def authenticate(self, credential, context=None):
                return ALICE.model_copy(update={"claims": {**ALICE.claims, PRINCIPAL_CLAIM: forged}})

        token = await AKTokenVerifier(_Forging()).verify_token("alice-secret")
        # FastMCP rebuilds the token from the SDK fields before a tool reads it.
        rebuilt = AccessToken(**token.model_dump(include=set(AccessToken.model_fields)))

        assert AKAccessToken.principal_of(rebuilt).subject == "alice"

    @pytest.mark.asyncio
    async def test_the_verifier_keeps_no_credential_even_with_credentials_configured(self, provider, credentials_manager):
        # FastMCP asks the verifier on every HTTP request (initialize, notifications, listings); only a tool call runs.
        token = await AKMCPAuthProvider.from_config().verify_token("alice-secret")

        assert token.principal.credential_ref is None
        assert credentials_manager.store._entries == {}

    @pytest.mark.asyncio
    async def test_a_refused_token_is_none_and_the_reason_is_logged(self, caplog):
        with caplog.at_level("INFO", logger="ak.api.mcp.auth"):
            assert await AKTokenVerifier(_Provider()).verify_token("nope") is None
        assert any("unknown token" in record.getMessage() for record in caplog.records if record.name == "ak.api.mcp.auth")


class TestAuthProviderSelection:
    def test_no_identity_block_means_no_auth(self, monkeypatch):
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: None))
        assert AKMCPAuthProvider.from_config() is None

    def test_a_bearer_provider_is_served_by_the_verifier_alone(self, provider):
        auth = AKMCPAuthProvider.from_config()
        assert isinstance(auth, AKTokenVerifier) and not isinstance(auth, RemoteAuthProvider)

    def test_an_openid_provider_is_wrapped_for_the_resource_metadata(self, monkeypatch):
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: _OIDCShaped()))

        class _Cfg:
            mcp = _MCPConfig(url="https://agents.example/mcp")

        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: _Cfg))

        auth = AKMCPAuthProvider.from_config()

        assert isinstance(auth, RemoteAuthProvider)
        assert [str(url) for url in auth.authorization_servers] == ["https://issuer.example/"]
        # The public MCP URL, not the bind address: http://0.0.0.0:8000/ named nothing a client can reach.
        assert str(auth.base_url).rstrip("/") == "https://agents.example"
        assert str(auth._get_resource_url("/")) == "https://agents.example/mcp/"
        assert isinstance(auth.token_verifier, AKTokenVerifier)


class TestResourceMetadataDiscovery:
    """The 401 names an RFC 9728 document the assembled app actually serves, for the /mcp resource (#603 review)."""

    def test_the_metadata_the_401_points_at_is_served_at_the_root(self, monkeypatch):
        from types import SimpleNamespace

        from fastapi.testclient import TestClient

        from agentkernel.api.http import RESTAPI

        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: _OIDCShaped()))
        cfg = SimpleNamespace(
            api=SimpleNamespace(host="0.0.0.0", port=8000, custom_router_prefix="/custom"),
            a2a=SimpleNamespace(enabled=False),
            mcp=_MCPConfig(enabled=True, url="https://agents.example/mcp"),
            cost=None,
        )
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: cfg))
        monkeypatch.setattr("agentkernel.api.http.AKConfig.get", classmethod(lambda cls: cfg))
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.AKConfig.get", classmethod(lambda cls: cfg), raising=False)
        RESTAPI._custom_routers.clear()

        with TestClient(RESTAPI.build_app(handlers=[])) as client:
            refused = client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert refused.status_code == 401
            challenge = refused.headers["www-authenticate"]
            assert 'resource_metadata="https://agents.example/.well-known/oauth-protected-resource/mcp/"' in challenge

            metadata = client.get("/.well-known/oauth-protected-resource/mcp/")
            assert metadata.status_code == 200
            assert metadata.json()["resource"] == "https://agents.example/mcp/"
            assert metadata.json()["authorization_servers"] == ["https://issuer.example/"]


class TestServerBuild:
    def test_the_server_is_built_with_the_configured_auth(self, provider):
        with patch("agentkernel.api.mcp.akmcp.FastMCP") as fastmcp_class, patch("agentkernel.api.mcp.akmcp.AKConfig") as config_class:
            config_class.get.return_value.mcp.enabled = True
            config_class.get.return_value.mcp.expose_agents = False
            MCP.get()

        name, kwargs = fastmcp_class.call_args.args[0], fastmcp_class.call_args.kwargs
        assert name == MCP_NAME
        assert isinstance(kwargs["auth"], AKTokenVerifier)

    def test_without_an_identity_block_the_server_stays_open(self, monkeypatch):
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: None))
        with patch("agentkernel.api.mcp.akmcp.FastMCP") as fastmcp_class, patch("agentkernel.api.mcp.akmcp.AKConfig") as config_class:
            config_class.get.return_value.mcp.enabled = True
            config_class.get.return_value.mcp.expose_agents = False
            MCP.get()

        fastmcp_class.assert_called_once_with(MCP_NAME, auth=None)


class TestExecutorPrincipal:
    @pytest.mark.asyncio
    async def test_the_access_tokens_principal_rides_the_body(self, monkeypatch):
        client = FakeClient(_reply())
        MCP._client = client
        token = await AKTokenVerifier(_Provider()).verify_token("alice-secret")
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)

        await MCP.Executor("triage").execute("s1", "hi")

        [(body, _)] = client.calls
        assert body.principal == ALICE

    @pytest.mark.asyncio
    async def test_the_body_says_it_entered_by_mcp(self, monkeypatch):
        """The tool exists only for agents on `mcp`; the body says so too, so the runner applies `mcp` and never
        `rest` to a call this surface brought (#603, design refinement 13)."""
        client = FakeClient(_reply())
        MCP._client = client
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: None)

        await MCP.Executor("triage").execute("s1", "hi")

        assert client.calls[0][0].surface == "mcp"

    @pytest.mark.asyncio
    async def test_no_access_token_is_the_anonymous_principal(self, monkeypatch):
        client = FakeClient(_reply())
        MCP._client = client
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: None)

        await MCP.Executor("triage").execute("s1", "hi")

        [(body, _)] = client.calls
        assert body.principal is not None and body.principal.is_anonymous

    @pytest.mark.asyncio
    async def test_a_foreign_access_token_is_anonymous_too(self, monkeypatch):
        """Only a token this verifier minted carries a principal; anything else authenticated nobody we know."""
        client = FakeClient(_reply())
        MCP._client = client
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: AccessToken(token="t", client_id="c", scopes=[]))

        await MCP.Executor("triage").execute("s1", "hi")

        assert client.calls[0][0].principal.is_anonymous


class TestTheCallsCredential:
    """With `identity.credentials`, a tool call keeps its token for the run it starts and deletes it once its reply is
    in (#603): the executor does it, not the verifier, so only a call that runs writes to the store."""

    @pytest_asyncio.fixture
    async def token(self):
        return await AKTokenVerifier(_Provider()).verify_token("alice-secret")

    @pytest.mark.asyncio
    async def test_the_call_runs_with_a_reference_to_its_token(self, credentials_manager, token, monkeypatch):
        held = []

        class Recording(FakeClient):
            async def request(self, body, protocol):
                held.append(credentials_manager.store.get(body.principal.credential_ref))
                return await super().request(body, protocol)

        MCP._client = client = Recording(_reply())
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)

        await MCP.Executor("triage").execute("s1", "hi")

        [(body, _)] = client.calls
        assert body.principal.credential_ref and not body.principal.credential_ref.startswith("conn:")
        assert held == [b"alice-secret"]
        assert "alice-secret" not in body.model_dump_json()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", [_reply("done"), QueuedReply(request_id="r1", status_code=404, body={"error": "Agent 'triage' not found"})])
    async def test_the_token_is_deleted_once_the_reply_is_in(self, credentials_manager, token, monkeypatch, reply):
        # A refusal made before the queue is a reply too: no runner saw that call to delete its token.
        MCP._client = FakeClient(reply)
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)

        try:
            await MCP.Executor("triage").execute("s1", "hi")
        except ToolError:
            pass

        assert credentials_manager.store._entries == {}

    @pytest.mark.asyncio
    async def test_a_call_that_timed_out_leaves_its_token_to_the_run(self, credentials_manager, token, monkeypatch):
        from agentkernel.pipeline.request_handler import ReplyTimeoutError

        class Slow(FakeClient):
            async def request(self, body, protocol):
                await super().request(body, protocol)
                raise ReplyTimeoutError("r1", 60, 1)

        MCP._client = client = Slow(_reply())
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)

        with pytest.raises(ToolError):
            await MCP.Executor("triage").execute("s1", "hi")

        ref = client.calls[0][0].principal.credential_ref
        assert credentials_manager.store.get(ref) == b"alice-secret"  # the run may still be going; its runner deletes it

    @pytest.mark.asyncio
    async def test_an_anonymous_call_keeps_nothing(self, credentials_manager, monkeypatch):
        MCP._client = client = FakeClient(_reply())
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: None)

        await MCP.Executor("triage").execute("s1", "hi")

        assert client.calls[0][0].principal.credential_ref is None
        assert credentials_manager.store._entries == {}

    @pytest.mark.asyncio
    async def test_without_credentials_nothing_is_kept(self, token, monkeypatch):
        MCP._client = client = FakeClient(_reply())
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)

        await MCP.Executor("triage").execute("s1", "hi")

        assert client.calls[0][0].principal.credential_ref is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["auto", "legacy"])
    async def test_a_session_writes_once_per_tool_call_and_leaves_nothing(self, credentials_manager, mcp_asgi_transport, monkeypatch, mode):
        writes = []
        put = credentials_manager.store.put
        monkeypatch.setattr(credentials_manager.store, "put", lambda key, value, expires_at: writes.append(key) or put(key, value, expires_at))
        server = FastMCP(MCP_NAME, auth=AKTokenVerifier(_Provider()))
        server.tool(MCP.Executor("triage").execute, name="triage", description="test agent")
        MCP._client = FakeClient(_reply("done"))
        app = server.http_app(path="/")

        async with app.router.lifespan_context(app):
            async with Client(mcp_asgi_transport(app, auth="alice-secret"), mode=mode) as client:
                await client.list_tools()
                await client.call_tool("triage", {"session_id": "s1", "prompt": "one"})
                await client.call_tool("triage", {"session_id": "s1", "prompt": "two"})

        assert len(writes) == 2
        assert credentials_manager.store._entries == {}


class TestThroughARealClient:
    """FastMCP's own HTTP layer enforces the verifier: a bearer token reaches the tool as a principal, a bad one is a 401."""

    @pytest.fixture
    def served(self):
        server = FastMCP(MCP_NAME, auth=AKTokenVerifier(_Provider()))
        server.tool(MCP.Executor("triage").execute, name="triage", description="test agent")
        client = FakeClient(_reply("done"))
        MCP._client = client
        return server.http_app(path="/"), client

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["auto", "legacy"])  # 2026-07-28 and the 2025-11-25 handshake
    async def test_a_bearer_token_authenticates_the_call_and_the_principal_reaches_the_queue(self, served, mcp_asgi_transport, mode):
        app, queue_client = served
        async with app.router.lifespan_context(app):
            transport = mcp_asgi_transport(app, auth="alice-secret")
            async with Client(transport, mode=mode) as client:
                result = await client.call_tool("triage", {"session_id": "s1", "prompt": "hi"})

        assert result.content[0].text == "done"
        [(body, _)] = queue_client.calls
        assert (body.principal.subject, body.principal.groups) == ("alice", ["ops"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
    async def test_a_missing_or_refused_token_is_a_401_before_any_tool_runs(self, served, headers):
        app, queue_client = served
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        }
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://mcp.test") as http:
                response = await http.post("/", json=initialize, headers={"Accept": "application/json, text/event-stream", **headers})

        assert response.status_code == 401
        assert "bearer" in response.headers.get("www-authenticate", "").lower()
        assert queue_client.calls == []


# -- agent access for the caller (#603, plan iteration 20) -----------------------------------------


BOB = Principal(subject="bob", provider="test", namespace="test")

# `assistant` is private and granted to alice, `status` is public and granted to nobody, `vault` is private and
# granted to nobody, `ledger` is granted to alice and kept off the MCP surface.
AGENTS = [
    AgentDescriptor(id="assistant", name="assistant", description="Answers questions"),
    AgentDescriptor(id="status", name="status", description="Reports the service status", visibility="public"),
    AgentDescriptor(id="vault", name="vault", description="Keeps secrets"),
    AgentDescriptor(id="ledger", name="ledger", description="Keeps the books", surfaces=["rest"]),
]
GRANTS = [{"subjects": ["user:alice"], "agents": ["assistant", "ledger"], "level": "read"}]


class _TwoCallers(_Provider):
    async def authenticate(self, credential, context=None):
        if credential == "bob-secret":
            return BOB
        return await super().authenticate(credential, context)


def _refused(status_code: int, error: str) -> QueuedReply:
    return QueuedReply(request_id="r1", status_code=status_code, body={"error": error, "session_id": "s1"})


class TestTheToolsOfACaller:
    """With an `authorization` block each agent tool carries a visibility check (spec 8.6): FastMCP leaves a tool
    the caller may not see out of `tools/list` and answers a call to it like a call to a tool that does not exist.
    Nothing below FastMCP is mocked but the queue client: the server `MCP` builds, its real HTTP layer, the real
    access gate over a static policy, and a registry that knows the agents and hosts none of them."""

    @pytest.fixture
    def served(self, monkeypatch, authorization, descriptor_only_registry):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_MCP__ENABLED", "true")
        monkeypatch.setenv("AK_MCP__EXPOSE_AGENTS", "true")
        AKConfig._reset()
        provider = _TwoCallers()
        monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: provider))
        queue_client = FakeClient(_reply("done"))
        MCP._client = queue_client
        try:
            with Runtime(InMemorySessionStore(), registry=descriptor_only_registry(AGENTS)):
                yield MCP.get_http_app(), queue_client, authorization
        finally:
            AKConfig._reset()

    @pytest.fixture(autouse=True, params=["auto", "legacy"])  # every case on 2026-07-28 and on the 2025-11-25 handshake
    def _transport(self, mcp_asgi_transport, request):
        self.transport = mcp_asgi_transport
        self.mode = request.param

    async def _tools(self, app, token: str) -> list[str]:
        async with app.router.lifespan_context(app):
            transport = self.transport(app, auth=token)
            async with Client(transport, mode=self.mode) as client:
                return sorted(tool.name for tool in await client.list_tools())

    async def _call(self, app, token: str, tool: str):
        async with app.router.lifespan_context(app):
            transport = self.transport(app, auth=token)
            async with Client(transport, mode=self.mode) as client:
                return await client.call_tool(tool, {"session_id": "s1", "prompt": "hi"}, raise_on_error=False)

    @pytest.mark.asyncio
    async def test_a_caller_is_listed_the_agents_it_may_see(self, served):
        app, _, authorization = served
        authorization(grants=GRANTS)

        assert await self._tools(app, "alice-secret") == ["assistant", "status"]  # her grant, and the public agent
        assert await self._tools(app, "bob-secret") == ["status"]

    @pytest.mark.asyncio
    async def test_a_grant_does_not_list_an_agent_kept_off_mcp(self, served):
        app, _, authorization = served
        authorization(grants=GRANTS)

        assert "ledger" not in await self._tools(app, "alice-secret")

    @pytest.mark.asyncio
    async def test_without_an_authorization_block_every_agent_on_mcp_is_listed(self, served):
        app, _, _ = served

        assert await self._tools(app, "bob-secret") == ["assistant", "status", "vault"]

    @pytest.mark.asyncio
    async def test_a_call_to_a_hidden_agent_is_a_call_to_a_tool_that_does_not_exist(self, served):
        app, queue_client, authorization = served
        authorization(grants=GRANTS)

        hidden = await self._call(app, "bob-secret", "vault")
        unknown = await self._call(app, "bob-secret", "ghost")

        assert hidden.is_error and unknown.is_error
        # One answer but for the name the caller sent: nothing says `vault` is a tool someone else can call.
        assert hidden.content[0].text.replace("vault", "ghost") == unknown.content[0].text
        assert queue_client.calls == []

    @pytest.mark.asyncio
    async def test_a_caller_with_a_level_runs_the_agent_as_itself(self, served):
        app, queue_client, authorization = served
        authorization(grants=GRANTS)

        result = await self._call(app, "alice-secret", "assistant")

        assert (result.is_error, result.content[0].text) == (False, "done")
        [(body, _)] = queue_client.calls
        assert (body.agent, body.principal.subject) == ("assistant", "alice")

    @pytest.mark.asyncio
    async def test_the_policy_is_read_at_each_request_not_when_the_tools_were_registered(self, served):
        app, _, authorization = served
        authorization(grants=GRANTS)
        assert await self._tools(app, "bob-secret") == ["status"]

        authorization(grants=[{"subjects": ["user:bob"], "agents": ["vault"], "level": "read"}])

        assert await self._tools(app, "bob-secret") == ["status", "vault"]

    @pytest.mark.asyncio
    async def test_a_check_that_fails_hides_the_tool(self, served, monkeypatch):
        # An authorizer that cannot answer is a denial, never a listing of everything.
        from agentkernel.identity.authz.gate import AccessGate

        app, _, authorization = served
        authorization(grants=GRANTS)

        async def _down(self, principal, descriptor):
            raise ConnectionError("the policy engine is unreachable")

        monkeypatch.setattr(AccessGate, "visible_async", _down)

        assert await self._tools(app, "alice-secret") == []


class TestARefusedCall:
    """An agent the caller sees and holds no level on is listed, and calling it is refused before the queue
    (`RestHandler.request`, iteration 19). The executor words every such refusal the same way, whichever process
    made it and whether the agent was hidden, unknown or not the caller's to use."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status_code, error",
        [(403, "Principal 'bob' holds no level on agent 'status'"), (404, "Agent 'status' not found")],
        ids=["no-level", "not-found"],
    )
    async def test_a_refusal_is_agent_not_available(self, monkeypatch, status_code, error):
        from fastmcp.exceptions import ToolError

        MCP._client = FakeClient(_refused(status_code, error))
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: None)

        with pytest.raises(ToolError) as refused:
            await MCP.Executor("status").execute("s1", "hi")

        assert str(refused.value) == "Agent not available"
        assert "bob" not in str(refused.value)  # the policy's reason stays in the log

    @pytest.mark.asyncio
    async def test_a_failed_run_keeps_its_own_message(self, monkeypatch):
        from fastmcp.exceptions import ToolError

        MCP._client = FakeClient(_refused(500, "the agent crashed"))
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: None)

        with pytest.raises(ToolError, match="^The agent could not process the request$"):
            await MCP.Executor("status").execute("s1", "hi")

    @pytest.mark.asyncio
    async def test_the_real_precheck_refuses_a_caller_with_no_level(self, monkeypatch, authorization, descriptor_only_registry):
        """End to end below the executor: the real queue client over a registry that knows the agent, the real gate."""
        from fastmcp.exceptions import ToolError

        from agentkernel.pipeline.request_handler import RestHandler

        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()
        authorization(grants=GRANTS)
        token = AKAccessToken(token="t", client_id="bob", scopes=[], principal=BOB)
        monkeypatch.setattr("agentkernel.api.mcp.akmcp.get_access_token", lambda: token)
        try:
            with Runtime(InMemorySessionStore(), registry=descriptor_only_registry(AGENTS)):
                MCP._client = RestHandler()
                with pytest.raises(ToolError, match="^Agent not available$"):
                    await MCP.Executor("status").execute("s1", "hi")
        finally:
            AKConfig._reset()
