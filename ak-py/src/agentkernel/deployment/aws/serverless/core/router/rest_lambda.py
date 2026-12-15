import json
import logging
import traceback
from collections.abc import Callable
from typing import Any

from ......core.chat_service import ChatService
from ......core.config import AKConfig
from ......core.logger import TRACE, TraceStage
from ......core.model import BaseRequest, ExecutionMode, Principal
from ......core.util.async_bridge import run_async_sync
from ......core.util.factory import AKConfigError
from ......identity.provider.request import RequestAuthenticator
from ....core.response_store import ResponseStoreFactory
from ....core.sqs_handler import SQSHandler
from .common import BaseLambdaRouter


class DefaultEndpointsHandler:
    """Provides default endpoint routes depending on EXECUTION_MODE."""

    # A record stored without a status predates the runner forwarding one, so it keeps its old meaning.
    _DEFAULT_STATUS_CODE = 200

    def __init__(self):
        """Initialize default REST endpoints handler."""
        self._log = logging.getLogger("ak.aws.lambda.default_endpoints")
        self._default_chat_path = "default_chat_path"
        self._default_chat_method = "POST"
        self._config = AKConfig.get()
        self._response_store = ResponseStoreFactory.create() if self._config.execution.response_store is not None else None
        self._chat_service = ChatService()

    def get_default_endpoint_info(self):
        """
        Return default endpoint configuration.
        :return: Tuple of (default_chat_path, default_chat_method, default_user_polling_method)
        """
        default_user_polling_method = "GET" if self._config.execution.mode == ExecutionMode.REST_POLLING else None
        return (
            self._default_chat_path,
            self._default_chat_method,
            default_user_polling_method,
        )

    def get_routes(self) -> dict[str, dict[str, Callable]]:
        """
        Return route mappings based on execution mode.
        :return: Dictionary mapping paths → HTTP methods → handler functions
        :raises AKConfigError: For rest_streaming (SSE), which this router does not serve
        """
        if self._config.execution.is_sse:
            raise AKConfigError(
                "execution.mode rest_streaming (SSE) is not supported on AWS Lambda: the Lambda REST router does not "
                "stream responses. Use execution.mode websocket_streaming (WebSocket chunks)"
            )

        input_queue_url = SQSHandler.get_input_queue_url()
        exec_mode = self._config.execution.mode

        if not input_queue_url:
            self._log.info("Queues not configured. Therefore, using Request Handler lambda for chat processing")
            return {self._default_chat_path: {self._default_chat_method: self._handle_agent_chat}}

        if self._config.execution.response_store is None:
            raise ValueError(
                "execution.response_store is required when using queue-based execution. " "Please configure a response store in your configuration."
            )
        # The request Lambda keeps a request's credential and the agent runner Lambda reads it.
        self._require_shared_credential_store()

        if exec_mode == ExecutionMode.REST:
            self._log.info("Initialized rest endpoint.")
            return {self._default_chat_path: {self._default_chat_method: self._handle_rest_sync}}

        if exec_mode == ExecutionMode.REST_POLLING:
            self._log.info("Initialized rest_polling endpoints.")
            default_user_polling_method = "GET" if exec_mode == ExecutionMode.REST_POLLING else None
            return {
                self._default_chat_path: {
                    self._default_chat_method: self._handle_async_submit,
                    default_user_polling_method: self._handle_async_poll,
                }
            }

        raise ValueError(f"Unsupported EXECUTION_MODE: {exec_mode}")

    def _parse_body(self, event: dict[str, Any]) -> BaseRequest:
        """
        Parse request body from API Gateway event and assign the caller's principal and the `rest` surface to it.

        The principal is the one the API Gateway authorizer serialized into the request context
        (``requestContext.authorizer.principal``); without an authorizer context the request runs
        anonymously. A ``principal`` the client put in the body was dropped by ``from_payload``.

        :param event: API Gateway event
        :return: Parsed BaseRequest object, its body carrying the principal
        """
        body = event.get("body")
        body_dict = json.loads(body) if isinstance(body, str) else (body or {})
        request = BaseRequest.from_payload(body_dict)
        if request.body is not None:
            request.body.principal = self.principal_from_event(event)
            # The request entered by the REST API: only an agent whose descriptor is on `rest` is served to it.
            request.body.surface = "rest"
        return request

    def _require_shared_credential_store(self) -> None:
        """Refuse an in-memory credential store for queued routes: another Lambda runs the agent."""
        if getattr(getattr(self._config, "identity", None), "credentials", None) is None:
            return
        from ......identity.credential.manager import CredentialManager

        CredentialManager.require_shared_store(self._config, "on AWS Lambda with queues")

    def _retain_credential(self, request: BaseRequest, event: dict[str, Any] | None) -> None:
        """
        Keeps the request's credential for the run it is about to start (#603), from the request's own
        ``Authorization`` header: never from the authorizer, whose result API Gateway caches and hands to every
        request with the same token. Nothing is kept for a request without a bearer header, without
        ``identity.credentials``, or for the anonymous principal (``retain`` keeps nothing for it).

        :param request: The parsed request, whose body's principal gets the ``credential_ref``.
        :param event: The API Gateway event the request came in.
        """
        body = request.body
        if body is None or body.principal is None or event is None:
            return
        token = self._bearer_token(event)
        if token is None:
            return
        from ......identity.credential.manager import CredentialManager

        manager = CredentialManager.get()
        if manager is not None:
            body.principal = run_async_sync(manager.retain(body.principal, token))

    @staticmethod
    def _bearer_token(event: dict[str, Any]) -> str | None:
        """
        :param event: An API Gateway event.
        :return: The token of its ``Authorization: Bearer`` header, whatever the header name's case, or None. The
            header is found and parsed by ``RequestAuthenticator``, the authorizer's rule, so the token kept is
            the one it authenticated.
        """
        headers = event.get("headers")
        if not isinstance(headers, dict):
            return None
        return RequestAuthenticator.bearer_token(RequestAuthenticator.authorization_header(headers))

    @staticmethod
    def principal_from_event(event: dict[str, Any]) -> Principal:
        """
        Rebuild the principal the authorizer established for this request.

        ``_parse_body`` assigns it to the chat body; ``Lambda.principal`` exposes it to custom routes.

        :param event: API Gateway event
        :return: The principal from ``requestContext.authorizer.principal``, or the anonymous principal when absent
        """
        authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
        raw = authorizer.get("principal")
        return Principal.model_validate_json(raw) if raw else Principal.anonymous()

    def _build_failure_body(self, request_id: str | None = None, status: str | None = None, message: str | None = None) -> dict[str, Any]:
        """
        Build standardized error response body.

        :param request_id: Optional request ID to include
        :param status: Optional status code to include
        :param message: Error message
        :return: Error response dictionary
        """
        error_body = {"error": message or "An unexpected error occurred"}
        if status is not None:
            error_body["status"] = status
        if request_id is not None:
            error_body["request_id"] = request_id
        return error_body

    def _handle_request(self, event: dict[str, Any], operation: Callable[[BaseRequest], tuple[int, dict[str, Any]]]) -> tuple[int, dict[str, Any]]:
        """
        Execute operation with standard request parsing and error handling.

        :param event: API Gateway event
        :param operation: Function executed with parsed payload, returning its own (statusCode, body)
        :return: API Gateway formatted response (statusCode, body)
        """
        request_id = None
        try:
            request = self._parse_body(event)
            request_id = request.request_id
            return operation(request)  # (statusCode, body) will be handled in aklambda.py

        # A request the parser or the operation refuses is the caller's error, answered with its reason.
        except ValueError as e:
            # The type only: a validation error's text repeats the body, prompt included.
            self._log.warning(f"Rejected request: {type(e).__name__}")
            return (400, self._build_failure_body(request_id, message=str(e)))

        # Log and hide unexpected failures behind a generic 500 response.
        except Exception as e:
            self._log.error(f"Request failed: {e}\n{traceback.format_exc()}")
            return (500, self._build_failure_body(request_id))  # (statusCode, body) will be handled in aklambda.py

    def _send_to_queue(self, payload: BaseRequest, event: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        Send request payload to SQS queue, the request's credential kept for its run first.

        :param payload: Request payload containing a request_id and nested run body
        :param event: The API Gateway event, whose ``Authorization`` header carries the credential to keep
        :return: Queue submission status
        :raises ValueError: If body, request_id, or session_id is missing
        """
        if payload.request_id:
            # Here, not in _handle_request: that also serves the async status polls, which reuse the request_id.
            self._log.log(TRACE, "[%s] request_id=%s", TraceStage.REQUEST_HANDLER_START, payload.request_id)
        request_body = payload.body
        if request_body is None:
            raise ValueError("body is required")
        if not payload.request_id:
            raise ValueError("request_id is required")

        session_id = request_body.session_id
        if not session_id:
            raise ValueError("session_id is required")

        self._retain_credential(payload, event)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.INPUT_ENQUEUED, payload.request_id)
        response = SQSHandler.send_message_to_input_queue(
            message_body=request_body.model_dump(exclude_none=True),
            attributes={"message_deduplication_id": payload.request_id},
            request_id=payload.request_id,
        )
        return response

    def _get_record(self, payload: BaseRequest) -> dict[str, Any] | None:
        """
        Fetch a response record from the response database.

        Records rather than bodies: the record is what carries the status the agent runner
        forwarded for this request.

        :param payload: Request payload containing request_id
        :return: Stored record for the request, or None when none arrived in time
        :raises ValueError: If request_id is missing
        """
        request_id = payload.request_id
        if not request_id:
            raise ValueError("request_id is required")
        return self._response_store.get_record_with_retry(request_id=request_id, get_and_delete=True)

    def _record_response(self, record: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """
        Map a stored response record to its (statusCode, body).

        Keeps queue mode's contract identical to direct mode: the status the chat service
        produced — 202 for a request deferred to a schedule, 4xx for one it rejected — reaches the
        client instead of collapsing to 200. A record stored without a status_code, or a store
        that hands back the body alone, keeps the previous 200.

        :param record: Record returned by the response store
        :return: Tuple of (status_code, body)
        """
        if "body" not in record:
            return (self._DEFAULT_STATUS_CODE, record)
        return (int(record.get("status_code") or self._DEFAULT_STATUS_CODE), record["body"])

    def _handle_rest_sync(self, event: dict[str, Any], context: Any) -> tuple[int, dict[str, Any]]:
        """
        Send request to queue and immediately fetch response.

        :param event: API Gateway event
        :param context: Lambda context
        :return: Tuple of (status_code, response_body)
        """

        def sync_operation(payload: BaseRequest) -> tuple[int, dict[str, Any]]:
            request_id = payload.request_id
            self._log.info(f"Performing rest operation for payload: '{payload}'")
            queue_result = self._send_to_queue(payload, event)
            self._log.info(f"Message sent to input queue, response from send_message function: '{queue_result}'")

            self._log.log(TRACE, "[%s] request_id=%s", TraceStage.RESPONSE_POLL_START, request_id)
            record = self._get_record(payload)
            self._log.info(f"Fetched record from database: {record}")
            if record is None:
                # A response that never arrived keeps its established 200-with-error-body shape.
                return (
                    self._DEFAULT_STATUS_CODE,
                    self._build_failure_body(
                        request_id=request_id,
                        status="NOT_FOUND",
                        message=f"No response message found for request_id: '{request_id}'. Try increasing the retry_count or delay in the response store configuration.",
                    ),
                )

            self._log.log(TRACE, "[%s] request_id=%s", TraceStage.RESPONSE_FOUND, request_id)
            status_code, body = self._record_response(record)
            self._log.info(f"Returning response for rest operation with status_code {status_code}: '{body}'")

            return (status_code, body)

        return self._handle_request(event, sync_operation)

    def _handle_async_submit(self, event: dict[str, Any], context: Any) -> tuple[int, dict[str, Any]]:
        """
        Submit message to queue (rest_polling mode).

        :param event: API Gateway event
        :param context: Lambda context
        :return: Tuple of (status_code, response_body)
        """

        def submit_operation(payload: BaseRequest) -> tuple[int, dict[str, Any]]:
            self._log.info(f"Performing rest_polling submit operation for payload: '{payload}'")
            queue_result = self._send_to_queue(payload, event)

            self._log.info(f"Message sent to input queue, response from send_message function: '{queue_result}'")
            response_body = {"status": "ACCEPTED", "request_id": payload.request_id}

            self._log.info(f"Returning response for rest_polling submit operation: '{response_body}'")
            return (self._DEFAULT_STATUS_CODE, response_body)

        return self._handle_request(event, submit_operation)

    def _handle_async_poll(self, event: dict[str, Any], context: Any) -> tuple[int, dict[str, Any]]:
        """
        Poll database for messages (rest_polling mode).

        :param event: API Gateway event
        :param context: Lambda context
        :return: Tuple of (status_code, response_body)
        """

        def poll_operation(payload: BaseRequest) -> tuple[int, dict[str, Any]]:
            self._log.info(f"Performing rest_polling poll operation for payload: '{payload}'")

            request_id = payload.request_id
            record = self._get_record(payload)
            self._log.info(f"Fetched record from database: {record}")
            if record is None:
                # A response that has not arrived yet keeps its established 200-with-error-body shape.
                return (
                    self._DEFAULT_STATUS_CODE,
                    self._build_failure_body(
                        request_id=request_id,
                        status="NOT_FOUND",
                        message=f"No response message found for request_id '{request_id}'. The message may be unavailable. Please try again.",
                    ),
                )

            status_code, response_body = self._record_response(record)
            self._log.info(f"Returning response for rest_polling poll operation with status_code {status_code}: '{response_body}'")
            return (status_code, response_body)

        return self._handle_request(event, poll_operation)

    def _handle_agent_chat(self, event: dict[str, Any], context: Any) -> dict[str, Any]:
        """
        Process chat request directly without queue.

        :param event: API Gateway event
        :param context: Lambda context
        :return: API Gateway formatted response with statusCode and body
        """

        # A body the parser refuses (a ``user_id``, unreadable JSON) is the caller's error, answered
        # with its reason as on the queued routes; only failures past parsing hide behind the 500.
        try:
            request = self._parse_body(event)
            if request.body is None:
                raise ValueError("body is required")
        except ValueError as e:
            # The type only: a validation error's text repeats the body, prompt included.
            self._log.warning(f"Rejected request: {type(e).__name__}")
            return {
                "statusCode": 400,
                "body": json.dumps({"error": str(e), "session_id": None}),
            }

        try:
            self._retain_credential(request, event)
            status_code, res_body = self._chat_service.process_chat_request(request.body)

            return {
                "statusCode": status_code,
                "body": json.dumps(res_body),
            }

        except Exception as e:
            self._log.error(f"Chat error: {e}\n{traceback.format_exc()}")

            return {
                "statusCode": 500,
                "body": json.dumps({"error": "Error processing request", "session_id": None}),
            }
        finally:
            # The run is over when the reply is in. A request refused before its run started (an unknown agent)
            # never reached the release in Runtime; for one that ran, the entry is already gone.
            from ......identity.credential.manager import CredentialManager

            CredentialManager.release_for(request.body.principal)


class RESTLambdaRouter(BaseLambdaRouter):
    """
    Router for AWS Lambda events coming from API Gateway REST API v1.
    - Register handlers per (method, route) for REST endpoints.
    - Route can be provided in multiple forms and will be normalized.
    - Routes may carry path parameters ("/threads/{session_id}"): dispatch looks the route up by the
      resource template API Gateway matched, and handlers read the values from event["pathParameters"].
    - If no handler match is found, the router raises ValueError.
    """

    def __init__(self):
        """Initialize REST Lambda router."""
        super().__init__()
        self._default_chat_path = None
        self._default_chat_method = None
        self._default_user_polling_method = None
        self._routes: dict[str, dict[str, Callable[[dict[str, Any], Any], Any]]] = {}

        self._endpoints_handler = DefaultEndpointsHandler()
        (
            self._default_chat_path,
            self._default_chat_method,
            self._default_user_polling_method,
        ) = self._endpoints_handler.get_default_endpoint_info()
        self._routes = self._endpoints_handler.get_routes()
        self._log.info(f"Registered REST Routes: {self._routes}")

    @staticmethod
    def _normalize_method(method: str | None) -> str:
        """
        Normalize HTTP method to uppercase.

        :param method: HTTP method string
        :return: Uppercase method string, defaults to GET
        """
        return (method or "GET").upper()

    def register(self, route: str, method: str | None = None) -> Callable[[Callable], Callable]:
        """
        Factory function that creates a decorator to register a handler for a given HTTP route and method.

        :param route: URL route for the handler
        :param method: HTTP method (defaults to "GET")
        :return: Decorator function that registers the handler and returns it unchanged
        :raises ValueError: If HTTP method is not provided
        """
        if method is None:
            raise ValueError("HTTP method is required for REST routes")

        norm_route = self._normalize_path(route)
        norm_method = self._normalize_method(method)

        def _decorator(func: Callable[[dict[str, Any], Any], Any]) -> Callable:
            self._log.info(f"Registering route {norm_method} {norm_route} -> {func.__name__}")

            methods = self._routes.setdefault(norm_route, {})
            if norm_method in methods:
                self._log.warning(f"Route {norm_method} {norm_route} already exists. Skipping.")
                return func
            methods[norm_method] = func
            return func

        return _decorator

    def _resolve_route_path(self, event: dict[str, Any], event_path: str, base_path: str, method: str) -> str:
        """
        Resolve the registered route key: the resource template API Gateway matched first, then the concrete path.

        :param event: API Gateway event
        :param event_path: Concrete request path
        :param base_path: The /<api_base_path>/<api_version> prefix to strip
        :param method: Normalized HTTP method
        :return: The first candidate registered for the method, else the concrete path
        """
        candidates = [p.removeprefix(base_path) for p in (event.get("resource"), event_path) if p]
        return next((p for p in candidates if method in self._routes.get(p, {})), candidates[-1])

    def dispatch(self, event: dict[str, Any], context: Any) -> dict[str, Any] | None:
        """
        Dispatch incoming API Gateway REST event to the appropriate registered handler.

        :param event: API Gateway event dictionary containing request information
        :param context: AWS Lambda context object
        :return: Formatted API Gateway response dictionary or None if no route matches
        :raises ValueError: If no registered route matches the request
        """
        self._log.info("Dispatching REST endpoint")
        method = self._normalize_method(event.get("httpMethod"))
        event_path = event.get("path") or event.get("resource") or "/"
        self._log.info(f"Event path: {event_path}, Method: {method}")

        converted_event_path = self._default_chat_path
        env_base_path, env_agent_endpoint = self._get_base_paths_from_env()
        if env_base_path and env_agent_endpoint:
            converted_event_path = (
                self._default_chat_path
                if event_path == env_agent_endpoint and method in [self._default_chat_method, self._default_user_polling_method]
                else self._resolve_route_path(event, event_path, env_base_path, method)
            )
        else:
            self._log.warning("Environment variables not provided; using default agent handler")
            method = self._default_user_polling_method if method == self._default_user_polling_method else self._default_chat_method

        self._log.info(f"Converted event path: {converted_event_path}")
        methods = self._routes.get(converted_event_path, {})
        handler = methods.get(method)
        if not methods or not handler:
            self._log.warning(f"No registered route found for API Gateway path -> '{event_path}' and method '{method}'")
            raise ValueError(f"No registered route found for API Gateway path -> '{event_path}' and method '{method}'")
        result = handler(event, context)
        self._log.debug(f"Lambda function result: {result}")
        return result
