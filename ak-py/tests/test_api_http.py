from unittest.mock import Mock, patch

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from test_secret_manager import _DictSecretProvider

from agentkernel.api.handler import RESTRequestHandler
from agentkernel.api.http import RESTAPI
from agentkernel.core.config import _IdentityConfig, _IdentityProviderConfig, _StaticPrincipalConfig, _StaticProviderConfig
from agentkernel.identity import IdentityProviderFactory
from agentkernel.secret import SecretManager


class TestRESTAPI:
    """Tests for RESTAPI class."""

    @pytest.fixture
    def mock_config(self):
        """Mock AKConfig for testing."""
        config = Mock()
        config.api.host = "localhost"
        config.api.port = 8000
        config.api.custom_router_prefix = "/custom"
        config.a2a.enabled = False
        config.mcp.enabled = False
        return config

    @pytest.fixture
    def sample_router(self):
        """Create a sample FastAPI router for testing."""
        router = APIRouter()

        @router.get("/test")
        def test_endpoint():
            return {"message": "test"}

        @router.post("/test-post")
        def test_post_endpoint():
            return {"message": "post test"}

        return router

    def test_create_app_basic(self):
        """Test _create_app with basic configuration."""
        routers = []
        app = RESTAPI._create_app(routers)

        assert isinstance(app, FastAPI)
        assert app.title == "Agent Kernel REST API"
        assert app.debug is True

    def test_create_app_with_routers(self, sample_router):
        """Test _create_app with routers."""
        routers = [sample_router]
        app = RESTAPI._create_app(routers)

        # Test that the router was included
        client = TestClient(app)
        response = client.get("/test")
        assert response.status_code == 200
        assert response.json() == {"message": "test"}

    def test_create_app_with_lifespan(self):
        """Test _create_app with lifespan handler."""

        async def lifespan(app):
            pass

        routers = []
        app = RESTAPI._create_app(routers, lifespan=lifespan)

        # FastAPI doesn't expose lifespan_context directly, but we can verify the app was created
        assert isinstance(app, FastAPI)

    def test_create_app_cors_middleware(self):
        """Test that CORS middleware is properly configured."""
        routers = []
        app = RESTAPI._create_app(routers)

        # Check if CORS middleware was added
        cors_middleware = None
        for middleware in app.user_middleware:
            if middleware.cls == CORSMiddleware:
                cors_middleware = middleware
                break

        assert cors_middleware is not None
        assert cors_middleware.kwargs["allow_origins"] == ["*"]
        assert cors_middleware.kwargs["allow_credentials"] is True
        assert cors_middleware.kwargs["allow_methods"] == ["*"]
        assert cors_middleware.kwargs["allow_headers"] == ["*"]

    def test_create_app_openapi_endpoint(self):
        """Test OpenAPI endpoint generation."""
        routers = []
        app = RESTAPI._create_app(routers)

        client = TestClient(app)
        response = client.get("/openapi.json")
        assert response.status_code == 200

        openapi_data = response.json()
        assert openapi_data["info"]["title"] == "Agent Kernel REST API"
        # Version might be different, just check it exists
        assert "version" in openapi_data["info"]

    def test_add_custom_router(self, sample_router):
        """Test adding custom router to RESTAPI."""
        # Clear any existing routers
        RESTAPI._custom_routers.clear()

        RESTAPI.add(sample_router)

        assert len(RESTAPI._custom_routers) == 1
        assert RESTAPI._custom_routers[0] == sample_router

    def test_add_multiple_custom_routers(self, sample_router):
        """Test adding multiple custom routers."""
        RESTAPI._custom_routers.clear()

        router2 = APIRouter()

        @router2.get("/test2")
        def test2():
            return {"message": "test2"}

        RESTAPI.add(sample_router)
        RESTAPI.add(router2)

        assert len(RESTAPI._custom_routers) == 2


class TestRESTAPIIntegration:
    """Integration tests for RESTAPI functionality."""

    @patch("agentkernel.api.http.AKConfig")
    def test_full_app_creation(self, mock_config_class):
        """Test full app creation."""
        mock_config = Mock()
        mock_config.api.host = "localhost"
        mock_config.api.port = 8000
        mock_config.api.custom_router_prefix = "/custom"
        mock_config.a2a.enabled = False
        mock_config.mcp.enabled = False
        mock_config_class.get.return_value = mock_config

        app = RESTAPI._create_app([])

        assert isinstance(app, FastAPI)
        route_paths = [route.path for route in app.routes if hasattr(route, "path")]
        assert "/health" in route_paths

    @patch("agentkernel.api.http.AKConfig")  # Mock AKConfig to avoid loading real configuration files
    def test_custom_router_integration(self, mock_config_class):
        """Test custom router integration with prefix."""
        # Setup mock configuration
        mock_config = Mock()
        mock_config.api.custom_router_prefix = "/custom"
        mock_config.a2a.enabled = False
        mock_config.mcp.enabled = False
        mock_config_class.get.return_value = mock_config

        # Create custom router
        custom_router = APIRouter()

        @custom_router.get("/test")
        def custom_test():
            return {"message": "custom test"}

        # Add custom router
        RESTAPI._custom_routers.clear()
        RESTAPI.add(custom_router)

        app = RESTAPI.build_app([])

        # Test the routes — Starlette 1.3+ uses _IncludedRouter objects for
        # routers added after app construction, so collect paths from both
        # direct routes and included routers.
        def collect_paths(routes, prefix=""):
            paths = []
            for route in routes:
                if hasattr(route, "path"):
                    paths.append(prefix + route.path)
                elif hasattr(route, "include_context") and hasattr(route, "original_router"):
                    ctx_prefix = getattr(route.include_context, "prefix", "")
                    paths.extend(collect_paths(route.original_router.routes, prefix + ctx_prefix))
            return paths

        route_paths = collect_paths(app.routes)
        assert "/health" in route_paths
        client = TestClient(app)
        response = client.get("/custom/test")
        assert response.status_code == 200
        assert response.json() == {"message": "custom test"}
        assert client.get("/test").status_code == 404

    def test_logging_configuration(self):
        """Test that logging is properly configured."""
        # This test ensures the logging setup doesn't crash
        # The actual logging configuration is done at module level
        import logging

        logger = logging.getLogger("ak.api.http")
        assert logger is not None

    @patch("agentkernel.api.http.AKConfig")
    def test_a_none_handler_is_skipped(self, mock_config_class):
        """build_app skips a None handler instead of failing."""
        mock_config = Mock()
        mock_config.api.host = "localhost"
        mock_config.api.port = 8000
        mock_config.api.custom_router_prefix = "/custom"  # Ensure proper prefix
        mock_config.a2a.enabled = False
        mock_config.mcp.enabled = False
        mock_config_class.get.return_value = mock_config

        assert isinstance(RESTAPI.build_app([None]), FastAPI)


class TestResponseBuilderStructuredResult:
    """ResponseBuilder's one gate: the object form is reached only by a reply carrying a media type.

    The unlabelled assertions below are the back-compat guarantee — they must keep passing
    byte-for-byte, because no adapter sets a media type and nothing else in the framework does.
    """

    def test_structured_result_serialized_as_json_string(self):
        import json

        from agentkernel.core.chat_service import ResponseBuilder
        from agentkernel.core.model import AgentReplyAny

        content = {"city": "Colombo", "temp_c": 31}
        response = ResponseBuilder.build_response(200, "session-1", result=AgentReplyAny(content=content))[1]

        assert response["result"] == json.dumps(content)
        assert response["session_id"] == "session-1"

    def test_text_result_unchanged(self):
        from agentkernel.core.chat_service import ResponseBuilder
        from agentkernel.core.model import AgentReplyText

        response = ResponseBuilder.build_response(200, "session-1", result=AgentReplyText(response="hello"))[1]

        assert response["result"] == "hello"

    def test_labelled_structured_result_carries_the_object(self):
        from agentkernel.core.chat_service import ResponseBuilder
        from agentkernel.core.model import AgentReplyAny

        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1"}}
        reply = AgentReplyAny(content=content, media_type="application/a2ui+json")

        response = ResponseBuilder.build_response(200, "session-1", result=reply)[1]

        assert response["result"] == content
        assert response["media_type"] == "application/a2ui+json"
        assert response["session_id"] == "session-1"

    def test_labelled_list_content_carries_the_array(self):
        from agentkernel.core.chat_service import ResponseBuilder
        from agentkernel.core.model import AgentReplyAny

        content = [{"createSurface": {"surfaceId": "s1"}}, {"updateComponents": {}}]
        reply = AgentReplyAny(content=content, media_type="application/a2ui+json")

        response = ResponseBuilder.build_response(200, "session-1", result=reply)[1]

        assert response["result"] == content

    def test_unlabelled_replies_never_carry_a_media_type(self):
        """The gate, from the other side: nothing without a media type gains the key."""
        from agentkernel.core.chat_service import ResponseBuilder
        from agentkernel.core.model import AgentReplyAny, AgentReplyImage, AgentReplyText

        unlabelled = [
            AgentReplyAny(content={"a": 1}),
            AgentReplyText(response="hello"),
            AgentReplyImage(response="here", image_data="x", name="i.png", mime_type="image/png"),
            object(),
        ]

        for result in unlabelled:
            response = ResponseBuilder.build_response(200, "session-1", result=result)[1]
            assert "media_type" not in response
            assert isinstance(response["result"], str)

    def test_non_reply_result_keeps_its_fallback(self):
        from agentkernel.core.chat_service import ResponseBuilder

        response = ResponseBuilder.build_response(200, "session-1", result=object())[1]

        assert response["result"] == "Non textual result received"


class TestAgentProtocolSurfaces:
    """A2A, and MCP when it exposes agents, run agents on the pipeline's runner (#780); RESTGateway reads the list."""

    @staticmethod
    def _config(a2a=False, mcp=False, expose_agents=False) -> Mock:
        config = Mock()
        config.api.host = "localhost"
        config.api.port = 8000
        config.a2a.enabled = a2a
        config.mcp.enabled = mcp
        config.mcp.expose_agents = expose_agents
        return config

    @pytest.mark.parametrize(
        "flags, surfaces",
        [
            ({}, []),
            ({"a2a": True}, ["A2A"]),
            ({"mcp": True}, []),
            ({"mcp": True, "expose_agents": True}, ["MCP"]),
            ({"expose_agents": True}, []),
            ({"a2a": True, "mcp": True, "expose_agents": True}, ["A2A", "MCP"]),
        ],
    )
    def test_agent_protocol_surfaces(self, flags, surfaces):
        assert RESTAPI.agent_protocol_surfaces(self._config(**flags)) == surfaces


class _WhoAmIHandler(RESTRequestHandler):
    """A handler whose one route reports the principal the identity dependency put on the request."""

    def get_router(self) -> APIRouter:
        router = APIRouter()

        async def whoami(request: Request):
            principal = request.state.principal
            return {"subject": principal.subject, "provider": principal.provider}

        router.add_api_route("/api/v1/whoami", whoami, methods=["GET"])
        return router


class TestIdentityDependency:
    """RESTAPI installs the identity dependency on every router it includes (#603): with no identity
    block it sets the anonymous principal, with one it authenticates the bearer token."""

    @pytest.fixture
    def config(self):
        class _Cfg:
            class api:
                host = "localhost"
                port = 8000
                custom_router_prefix = "/custom"

            class a2a:
                enabled = False

            class mcp:
                enabled = False

            identity = None

        return _Cfg

    @pytest.fixture
    def mounted(self, monkeypatch, config):
        """Patch both config references and build the app around the probe handler."""
        monkeypatch.setattr("agentkernel.api.http.AKConfig.get", classmethod(lambda cls: config))
        monkeypatch.setattr("agentkernel.core.config.AKConfig.get", classmethod(lambda cls: config))
        IdentityProviderFactory.reset()
        yield lambda: TestClient(RESTAPI.build_app([_WhoAmIHandler()]))
        IdentityProviderFactory.reset()

    @pytest.fixture
    def static_identity(self, monkeypatch, config):
        monkeypatch.delenv("ALICE_TOKEN", raising=False)
        secrets = _DictSecretProvider()
        secrets.seed("ALICE_TOKEN", "alice-secret")
        monkeypatch.setattr(SecretManager, "current", classmethod(lambda cls: SecretManager(provider=secrets, cache_ttl=0)))
        principals = {"ALICE_TOKEN": _StaticPrincipalConfig(subject="alice", groups=["ops"])}
        config.identity = _IdentityConfig(provider=_IdentityProviderConfig(type="static", static=_StaticProviderConfig(principals=principals)))

    def test_the_dependency_is_installed_even_without_an_identity_block(self, mounted):
        client = mounted()
        assert client.get("/api/v1/whoami").json() == {"subject": "anonymous", "provider": "anonymous"}
        assert client.get("/api/v1/whoami", headers={"Authorization": "Bearer anything"}).json()["provider"] == "anonymous"

    def test_a_bearer_token_authenticates_through_the_configured_provider(self, mounted, static_identity):
        client = mounted()
        assert client.get("/api/v1/whoami", headers={"Authorization": "Bearer alice-secret"}).json() == {"subject": "alice", "provider": "static"}
        assert client.get("/api/v1/whoami").json()["provider"] == "anonymous"
        assert client.get("/api/v1/whoami", headers={"Authorization": "Bearer mallory"}).status_code == 401

    def test_custom_routers_get_the_dependency_too(self, mounted, static_identity):
        router = APIRouter()

        async def mine(request: Request):
            return {"subject": request.state.principal.subject}

        router.add_api_route("/mine", mine, methods=["GET"])
        RESTAPI._custom_routers.clear()
        RESTAPI.add(router)
        try:
            client = mounted()
            assert client.get("/custom/mine", headers={"Authorization": "Bearer alice-secret"}).json() == {"subject": "alice"}
        finally:
            RESTAPI._custom_routers.clear()

    def test_health_stays_outside(self, mounted, static_identity):
        assert mounted().get("/health", headers={"Authorization": "Bearer mallory"}).status_code == 200

    def test_the_router_dependency_list_is_the_identity_dependency_alone(self, mounted, static_identity):
        """Nothing runs ahead of the identity dependency since ``agentkernel.auth`` went (plan iteration 11)."""
        dependencies = RESTAPI._get_router_dependencies()

        assert len(dependencies) == 1
        assert dependencies[0].dependency.__name__ == "identity_dependency"
