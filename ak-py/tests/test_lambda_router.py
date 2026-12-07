import json
from unittest.mock import MagicMock, patch

import pytest

from agentkernel.core.config import AKConfig, _ExecutionConfig, _ResponseStoreConfig
from agentkernel.core.util.factory import AKConfigError
from agentkernel.deployment.aws.serverless.aklambda import Lambda
from agentkernel.deployment.aws.serverless.core.protocol_paths import ProtocolPaths
from agentkernel.deployment.aws.serverless.core.router import RESTLambdaRouter

DEFAULT_METHOD = "POST"  # must be same as _default_agent_registered_method in LambdaRouter


# monkeypatch is a builtin fixture that allows to temporarily modify env vars, all env var changes are reverted after each test
def make_event_with_env_vars(monkeypatch, path, method="GET", base="api", version="v1", agent_endpoint="agent", **extra):
    """Set environment variables using monkeypatch and return event; extra keys (resource, pathParameters) are merged in"""
    monkeypatch.setenv("API_BASE_PATH", base)
    monkeypatch.setenv("API_VERSION", version)
    monkeypatch.setenv("AGENT_ENDPOINT", agent_endpoint)
    return {
        "httpMethod": method,
        "path": path,
        **extra,
    }


def make_event_without_env_vars(monkeypatch, path, method="GET"):
    """Clear environment variables using monkeypatch and return event"""
    for key in ["API_BASE_PATH", "API_VERSION", "AGENT_ENDPOINT"]:
        monkeypatch.delenv(key, raising=False)
    return {
        "httpMethod": method,
        "path": path,
    }


@pytest.fixture  # what fixture does here is it enables every test function to get a new lambda router instance if they want to by just adding router as a parameter
@patch("agentkernel.deployment.aws.serverless.core.router.rest_lambda.DefaultEndpointsHandler")
@patch("agentkernel.deployment.aws.serverless.core.router.rest_lambda.SQSHandler")
def router(mock_sqs_handler, mock_default_endpoints_handler):
    # Mock SQSHandler to return None for queue URL (no queues configured)
    mock_sqs_handler.get_input_queue_url.return_value = None

    # Mock DefaultEndpointsHandler to return simple route configuration
    mock_handler_instance = MagicMock()
    mock_handler_instance.get_default_endpoint_info.return_value = ("default_chat_path", "POST", None)
    mock_handler_instance.get_routes.return_value = {"default_chat_path": {"POST": lambda e, c: (200, {"stubbed": True})}}
    mock_default_endpoints_handler.return_value = mock_handler_instance

    return RESTLambdaRouter()


@pytest.fixture
def stub_default(router):  # 'router' here this means it depends on the router fixture, this is how the dependcies are resolved in pytest
    """
    Returns a function that can stub the default handler with a chosen status/payload.
    Usage: stub_default(status=201, payload={"via": "default"})
    """

    def _register(status=200, payload=None):  # registers a function that returns the payload for the default path and method
        if payload is None:
            payload = {"stubbed": True}
        router._routes.setdefault(router._default_chat_path, {})[router._default_chat_method] = lambda e, c: (status, payload)

    return _register


def test_register_normalizes_and_routes_with_env_vars(router, monkeypatch):
    @router.register("foo/", method="get")  # normalizes to '/foo' and 'GET'
    def foo_handler(event, context):
        return (200, {"ok": True, "path_seen": event.get("path")})

    event = make_event_with_env_vars(monkeypatch, "/api/v1/foo", method="GET")
    resp = router.dispatch(event, context=None)

    assert resp[0] == 200  # status code
    assert resp[1]["ok"] is True
    assert resp[1]["path_seen"] == "/api/v1/foo"


def test_dispatch_routes_to_default_when_event_is_agent_endpoint_with_env_vars(router, stub_default, monkeypatch):
    # Special case: path == base/agent_endpoint and method == POST => default handler
    stub_default(status=201, payload={"routed_to": "default_handler"})

    event = make_event_with_env_vars(monkeypatch, "/api/v1/agent", method="POST")
    resp = router.dispatch(event, context=None)

    assert resp[0] == 201  # status code
    assert resp[1] == {"routed_to": "default_handler"}


def test_dispatch_default_fallback_without_env_vars_uses_default_route(router, stub_default, monkeypatch):
    # No environment variables => router forces POST and uses default path
    stub_default(status=202, payload={"fallback": True})

    event = make_event_without_env_vars(monkeypatch, "/anything/here", method="GET")
    resp = router.dispatch(event, context=None)

    assert resp[0] == 202  # status code
    assert resp[1] == {"fallback": True}


def test_dispatch_raises_for_unknown_route_with_env_vars(router, monkeypatch):
    event = make_event_with_env_vars(monkeypatch, "/api/v1/unknown", method="GET")

    with pytest.raises(ValueError) as ei:
        router.dispatch(event, context=None)

    msg = str(ei.value)
    assert "/api/v1/unknown" in msg
    assert "GET" in msg


def test_dispatch_routes_path_parameter_route_by_resource_template(router, monkeypatch):
    @router.register("/threads/{session_id}", method="GET")
    def get_thread(event, context):
        return (200, {"session_id": event["pathParameters"]["session_id"]})

    event = make_event_with_env_vars(
        monkeypatch,
        "/api/v1/threads/abc123",
        resource="/api/v1/threads/{session_id}",
        pathParameters={"session_id": "abc123"},
    )

    assert router.dispatch(event, context=None) == (200, {"session_id": "abc123"})


def test_dispatch_follows_the_resource_api_gateway_selected_over_a_matching_concrete_path(router, monkeypatch):
    # The concrete path is also registered, but the gateway matched the template: its choice wins.
    router.register("/thread/something1/something2", method="GET")(lambda e, c: (200, {"via": "static"}))
    router.register("/thread/something1/{param2}", method="GET")(lambda e, c: (200, {"via": "template"}))

    event = make_event_with_env_vars(
        monkeypatch,
        "/api/v1/thread/something1/something2",
        resource="/api/v1/thread/something1/{param2}",
        pathParameters={"param2": "something2"},
    )

    assert router.dispatch(event, context=None) == (200, {"via": "template"})


def test_dispatch_routes_a_template_deeper_than_three_segments(router, monkeypatch):
    # A route of any depth reaches its handler: nothing in the router limits the segment count.
    router.register("/a/b/c/{d}/e", method="GET")(lambda e, c: (200, {"d": e["pathParameters"]["d"]}))

    event = make_event_with_env_vars(
        monkeypatch,
        "/api/v1/a/b/c/x1/e",
        resource="/api/v1/a/b/c/{d}/e",
        pathParameters={"d": "x1"},
    )

    assert router.dispatch(event, context=None) == (200, {"d": "x1"})


def test_dispatch_routes_static_route_when_resource_equals_path(router, monkeypatch):
    router.register("/threads/search", method="GET")(lambda e, c: (200, {"via": "static"}))
    router.register("/threads/{session_id}", method="GET")(lambda e, c: (200, {"via": "template"}))

    event = make_event_with_env_vars(monkeypatch, "/api/v1/threads/search", resource="/api/v1/threads/search")

    assert router.dispatch(event, context=None) == (200, {"via": "static"})


def test_dispatch_falls_back_to_concrete_path_when_resource_is_not_registered(router, monkeypatch):
    # A {proxy+} resource in front of the Lambda: its template is not a registered route.
    router.register("/foo", method="GET")(lambda e, c: (200, {"via": "path"}))

    event = make_event_with_env_vars(monkeypatch, "/api/v1/foo", resource="/api/v1/{proxy+}", pathParameters={"proxy": "foo"})

    assert router.dispatch(event, context=None) == (200, {"via": "path"})


def test_dispatch_raises_when_template_route_lacks_the_method(router, monkeypatch):
    router.register("/threads/{session_id}", method="GET")(lambda e, c: (200, {}))

    event = make_event_with_env_vars(monkeypatch, "/api/v1/threads/abc123", method="DELETE", resource="/api/v1/threads/{session_id}")

    with pytest.raises(ValueError, match="/api/v1/threads/abc123"):
        router.dispatch(event, context=None)


def test_dispatch_routes_agent_endpoint_to_default_when_resource_is_present(router, stub_default, monkeypatch):
    stub_default(status=201, payload={"routed_to": "default_handler"})

    event = make_event_with_env_vars(monkeypatch, "/api/v1/agent", method="POST", resource="/api/v1/agent")

    assert router.dispatch(event, context=None) == (201, {"routed_to": "default_handler"})


def _router_with_execution(monkeypatch, input_queue_url, **execution):
    """Build a real RESTLambdaRouter (no DefaultEndpointsHandler stub) over the given execution config."""
    module = "agentkernel.deployment.aws.serverless.core.router.rest_lambda"
    config = MagicMock()
    config.execution = _ExecutionConfig(response_store=_ResponseStoreConfig(type="dynamodb"), **execution)
    config.identity = None  # no identity block, so no credentials block for the router to check
    monkeypatch.setattr(f"{module}.AKConfig.get", lambda: config)
    monkeypatch.setattr(f"{module}.ResponseStoreFactory.create", lambda: MagicMock())
    monkeypatch.setattr(f"{module}.ChatService", MagicMock())
    monkeypatch.setattr(f"{module}.SQSHandler.get_input_queue_url", lambda: input_queue_url)
    return RESTLambdaRouter()


@pytest.mark.parametrize("input_queue_url", [None, "https://sqs.us-east-1.amazonaws.com/123/input"])
def test_rest_sync_delta_is_refused_at_router_init(monkeypatch, input_queue_url):
    """The Lambda REST router does not stream responses, so SSE fails at cold start, direct or queued."""
    with pytest.raises(AKConfigError, match="rest_sync with message_type delta"):
        _router_with_execution(monkeypatch, input_queue_url, mode="rest_sync", message_type="delta")


@pytest.mark.parametrize("input_queue_url", [None, "https://sqs.us-east-1.amazonaws.com/123/input"])
def test_rest_sync_complete_builds_the_router(monkeypatch, input_queue_url):
    _router_with_execution(monkeypatch, input_queue_url, mode="rest_sync", message_type="complete")


class TestProtocolProxyRoutes:
    """A2A and MCP events reach routes registered with ``Lambda.register`` (#932, spec Deviation 10).

    API Gateway sends every ``/a2a/...`` call to one ``{proxy+}`` resource, so the router has to look a route up by the
    resource template (``/api/v1/a2a/{proxy+}``) and not by the concrete path. The events are the shapes API Gateway
    really sent in the Iteration 1 spike, on a stage and base path ``/api/v1``.
    """

    METHODS = ("GET", "POST", "DELETE")

    @pytest.fixture(autouse=True)
    def _lambda(self, monkeypatch):
        """A REST deployment on sqs with the base-path variables, and a stubbed chat route so the router builds."""
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", "rest_async")
        monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", "sqs")
        for name, value in (("API_BASE_PATH", "api"), ("API_VERSION", "v1"), ("AGENT_ENDPOINT", "agent")):
            monkeypatch.setenv(name, value)
        AKConfig._reset()
        Lambda._router = None
        Lambda._config = None
        self.chat = MagicMock(return_value=(200, {"via": "chat"}))
        endpoints = MagicMock()
        endpoints.get_default_endpoint_info.return_value = ("default_chat_path", "POST", "GET")
        endpoints.get_routes.return_value = {"default_chat_path": {"POST": self.chat}}
        with patch("agentkernel.deployment.aws.serverless.core.router.rest_lambda.DefaultEndpointsHandler", return_value=endpoints):
            yield
        Lambda._router = None
        Lambda._config = None
        AKConfig._reset()

    @staticmethod
    def _register():
        """Register one recording handler for every route in ``ProtocolPaths.ROUTES``, as the application does."""
        seen: list[dict] = []

        def handler(event, context):
            seen.append(event)
            return {"statusCode": 200, "body": json.dumps({"via": "protocol"})}

        for path, method in ProtocolPaths.ROUTES:
            Lambda.register(path, method=method)(handler)
        return seen

    @staticmethod
    def _event(method, path, resource, **path_parameters):
        return {
            "httpMethod": method,
            "path": f"/api/v1{path}",
            "resource": f"/api/v1{resource}",
            "pathParameters": path_parameters or None,
        }

    @pytest.mark.parametrize("method", METHODS)
    @pytest.mark.parametrize(
        "path, resource, path_parameters",
        [
            ("/a2a/catalog", "/a2a/{proxy+}", {"proxy": "catalog"}),
            ("/a2a/triage/message:send", "/a2a/{proxy+}", {"proxy": "triage/message:send"}),
            ("/a2a/triage/tasks/123:cancel", "/a2a/{proxy+}", {"proxy": "triage/tasks/123:cancel"}),
            ("/a2a/triage/.well-known/agent-card.json", "/a2a/{proxy+}", {"proxy": "triage/.well-known/agent-card.json"}),
            ("/a2a", "/a2a", {}),
            ("/mcp", "/mcp", {}),
            ("/mcp/", "/mcp", {}),
            ("/mcp/session/1", "/mcp/{proxy+}", {"proxy": "session/1"}),
        ],
    )
    def test_an_a2a_or_mcp_event_dispatches_to_the_registered_handler(self, method, path, resource, path_parameters):
        seen = self._register()

        response = Lambda.handler(self._event(method, path, resource, **path_parameters), None)

        assert response == {"statusCode": 200, "body": json.dumps({"via": "protocol"})}
        assert len(seen) == 1
        assert seen[0]["path"] == f"/api/v1{path}"
        assert seen[0]["pathParameters"] == (path_parameters or None)

    def test_the_handler_receives_the_whole_event_so_the_host_can_read_the_real_path(self):
        seen = self._register()

        Lambda.handler(self._event("POST", "/a2a/triage/message:send", "/a2a/{proxy+}", proxy="triage/message:send"), None)

        assert seen[0]["resource"] == "/api/v1/a2a/{proxy+}"
        assert seen[0]["httpMethod"] == "POST"

    def test_the_chat_route_still_dispatches_to_the_chat_handler(self):
        seen = self._register()

        response = Lambda.handler({"httpMethod": "POST", "path": "/api/v1/agent", "resource": "/api/v1/agent"}, None)

        assert json.loads(response["body"]) == {"via": "chat"}
        assert seen == []

    def test_a_method_nobody_registered_is_refused(self):
        self._register()

        response = Lambda.handler(self._event("PUT", "/a2a/triage/message:send", "/a2a/{proxy+}", proxy="triage/message:send"), None)

        assert response["statusCode"] == 500
        assert "No registered route found" in response["body"]

    def test_without_the_routes_registered_an_a2a_event_fails_as_it_does_today(self):
        """Break 2: the router knows only the chat route until the application registers the protocol routes."""
        response = Lambda.handler(self._event("POST", "/a2a/triage/message:send", "/a2a/{proxy+}", proxy="triage/message:send"), None)

        assert response["statusCode"] == 500
        assert "No registered route found" in response["body"]
