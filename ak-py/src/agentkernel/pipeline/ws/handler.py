"""The gateway's native WebSocket route (spec #495 §9).

``/ws`` is a plain FastAPI WebSocket endpoint: no API Gateway in front, so this handler owns the
whole lifecycle itself: accept, authenticate the ``token`` query parameter through the configured
identity provider, register the connection under the principal's subject (the socket in the
pod-local registry, the mapping with this pod's push endpoint in the shared connection store),
and dispatch each frame: the chat route parses a
:class:`BaseRequest` and enqueues it directly to the transport (the queue is the interface: no
REST hop, no return address on the message), custom routes run user functions registered with
the same decorator surface as ``AWSWebsocketAPI.register``.

Frames sent back to the client carry a ``type`` field: ``CHAT_QUEUED`` acks an accepted chat
request (the reply itself arrives later as ``CHAT_RESPONSE``/``STREAM_CHUNK`` frames pushed by
the Response Handler), ``SYSTEM_RESPONSE`` carries custom-route results and errors.
"""

import asyncio
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any, ClassVar

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ...api.handler import RESTRequestHandler
from ...core.config import AKConfig
from ...core.logger import TRACE, TraceStage
from ...core.model import BaseRequest, Principal
from ...core.session.base import WSConnectionStore
from ...core.util.factory import AKConfigError
from ...identity.errors import AuthenticationError
from ...identity.provider.base import RequestContext
from ...identity.provider.request import RequestAuthenticator
from ..envelope import ATTR_REQUEST_ID, ATTR_USER_ID, QueueMessage, QueueName
from ..transport.base import QueueTransport, QueueTransportFactory
from .base import WebSocketHandlerABC
from .push import default_connection_store, pod_endpoint_url
from .registry import LocalConnectionRegistry

# WebSocket close code for policy violations (failed authentication).
_WS_POLICY_VIOLATION = 1008


class PipelineWebSocketHandler(RESTRequestHandler):
    """Mounts the ``/ws`` route: authenticated chat entry plus registered custom routes."""

    # The handshake authenticates its own ``?token=``, so RESTAPI mounts the route without the
    # HTTP identity dependency when a single-process websocket mode co-hosts it (#603).
    authenticates_itself = True

    WS_PATH = "/ws"
    # Route key selecting the chat dispatch when websocket_api.chat_route is not configured.
    DEFAULT_CHAT_ROUTE = "chat"

    _custom_routes: ClassVar[dict[str, Callable]] = {}

    def __init__(
        self,
        registry: LocalConnectionRegistry | None = None,
        transport: QueueTransport | None = None,
        connection_store: WSConnectionStore | None = None,
        authenticator: RequestAuthenticator | None = None,
    ):
        """
        :param registry: The pod-local socket registry; the process-wide instance when omitted.
        :param transport: The queue transport chat frames are enqueued to; built from config when omitted.
        :param connection_store: The shared connection store; the session backend's when omitted.
        :param authenticator: The authenticator over the configured provider; built from config when
            omitted (tests inject one).
        :raises AKConfigError: If no identity provider is configured: the connection is keyed by the
            authenticated subject, so a route nobody can authenticate to cannot be served.
        """
        self._authenticator = authenticator if authenticator is not None else RequestAuthenticator.from_config()
        if self._authenticator.provider is None:
            raise AKConfigError("the WebSocket route requires an identity block: the connection is keyed by the authenticated subject")
        self._registry = registry or LocalConnectionRegistry.instance()
        self._transport = transport
        self._connection_store = connection_store
        self._config = AKConfig.get()
        self._chat_route = self._config.websocket_api.chat_route or self.DEFAULT_CHAT_ROUTE
        self._endpoint_url = pod_endpoint_url()  # recorded per connection in the store, never on messages
        self._log = logging.getLogger("ak.pipeline.ws.handler")

    # -- custom routes ------------------------------------------------------------------------

    @classmethod
    def register(cls, route: str) -> Callable[[Callable], Callable]:
        """Decorator registering a custom WebSocket route (same surface as ``AWSWebsocketAPI.register``).

        The function (sync or async) receives a dict with ``message`` (the frame's raw JSON
        body, unparsed) and ``principal`` (the connection's authenticated ``Principal``). A dict
        return is sent back to the calling connection as a ``SYSTEM_RESPONSE`` frame; ``None``
        sends nothing.
        Re-registering the same route keeps the first registration.

        :param route: Bare route name (e.g. ``"status"``), selected by the frame's ``route`` field.
        """
        cls._validate_route_name(route)

        def _decorator(func: Callable) -> Callable:
            if route in cls._custom_routes:
                logging.getLogger("ak.pipeline.ws.handler").warning(
                    f"WebSocket route '{route}' is already registered. Keeping the first registration."
                )
                return func
            cls._custom_routes[route] = func
            return func

        return _decorator

    @classmethod
    def _validate_route_name(cls, route: str) -> None:
        """Validate a custom route name, raising ValueError on any violation (see ``register``)."""
        if not isinstance(route, str) or not route:
            raise ValueError("WebSocket route name must be a non-empty string.")
        if route.startswith("/"):
            raise ValueError(f"WebSocket route '{route}' must be a bare route name, not a path: it is selected by the frame's 'route' field.")
        if route == cls.DEFAULT_CHAT_ROUTE:
            raise ValueError(f"WebSocket route name '{route}' is the built-in chat route and cannot be reused.")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", route):
            raise ValueError(f"Invalid WebSocket route name '{route}': only letters, digits, '_' and '-' are allowed.")

    # -- plumbing -------------------------------------------------------------------------------

    def get_transport(self) -> QueueTransport:
        if self._transport is None:
            self._transport = QueueTransportFactory.create()
        return self._transport

    def get_connection_store(self) -> WSConnectionStore:
        if self._connection_store is None:
            self._connection_store = default_connection_store()
        return self._connection_store

    def get_router(self) -> APIRouter:
        router = APIRouter()
        router.add_api_websocket_route(self.WS_PATH, self._serve)
        return router

    # -- connection lifecycle ---------------------------------------------------------------

    async def _serve(self, websocket: WebSocket) -> None:
        """One connection's whole life: authenticate, register, dispatch frames, deregister."""
        await websocket.accept()
        principal = await self._authenticate(websocket)
        if principal is None:
            return
        # The connection is keyed by the subject: the Response Handler routes replies by it.
        user_id = principal.subject

        connection_id = str(uuid.uuid4())
        # The socket stays here; the shared store tells Response Handlers on any pod where to
        # push for this connection. Registry first (a store mapping must never point at a pod
        # not yet holding the socket), and the try starts before the store write so a store
        # failure still tears the registry entry down in the finally: the registry has no TTL,
        # and with no store mapping no push would ever target the entry to trigger the
        # drop-on-failed-send cleanup.
        self._registry.add_connection(user_id, connection_id, websocket=websocket, loop=asyncio.get_running_loop())
        try:
            await asyncio.to_thread(self.get_connection_store().add_connection, user_id, connection_id, self._endpoint_url)
            self._log.info(f"Connected: user_id={user_id}, connection_id={connection_id}")
            while True:
                raw_frame = await websocket.receive_text()
                await self._dispatch(websocket, principal, raw_frame)
        except WebSocketDisconnect:
            pass
        finally:
            self._registry.delete_connection(user_id, connection_id)
            # Fire-and-forget on a daemon thread: this finally also runs under task cancellation
            # (server shutdown tearing the connection down), where an await would raise
            # immediately and skip the cleanup, and a synchronous call would stall the event
            # loop behind driver connect/retry backoffs when the store is unreachable, freezing
            # every other socket on the pod exactly when clients are churning.
            threading.Thread(
                target=self._end_connection,
                args=(user_id, connection_id, principal),
                daemon=True,
                name=f"ws-deregister-{connection_id[:8]}",
            ).start()
            self._log.info(f"Disconnected: user_id={user_id}, connection_id={connection_id}")

    def _end_connection(self, user_id: str, connection_id: str, principal: Principal) -> None:
        """Deregister a closed connection and forget the credential it was opened with."""
        self._delete_connection_mapping(user_id, connection_id)
        credentials = self._authenticator.credentials
        if credentials is not None:
            credentials.forget(principal)

    def _delete_connection_mapping(self, user_id: str, connection_id: str) -> None:
        try:
            self.get_connection_store().delete_connection(user_id, connection_id)
        except Exception:
            # The mapping's TTL reaps it if the store is briefly unreachable at disconnect.
            self._log.exception(f"Failed to deregister connection mapping: connection_id={connection_id}")

    async def _authenticate(self, websocket: WebSocket) -> Principal | None:
        """Authenticate the ``token`` query parameter; a failure closes the socket (policy violation).

        The provider's reason goes to the log; the client sees a generic close reason, as a
        rejected bearer token gets a generic 401 on HTTP.
        """
        token = websocket.query_params.get("token")
        if not token:
            await websocket.close(code=_WS_POLICY_VIOLATION, reason="Authentication token is required")
            return None
        try:
            principal = await self._authenticator.authenticate_token(token, RequestContext(path=self.WS_PATH))
        except AuthenticationError as exc:
            self._log.info(f"Refused WebSocket credential: {exc}")
            await websocket.close(code=_WS_POLICY_VIOLATION, reason="Authentication failed")
            return None
        if principal.is_anonymous:
            # Unreachable with the provider the constructor demanded; closed rather than keyed on "anonymous".
            await websocket.close(code=_WS_POLICY_VIOLATION, reason="Authentication failed")
            return None
        credentials = self._authenticator.credentials
        if credentials is not None:
            # Kept for the connection (a conn: reference): every frame's run reads it and leaves it, and the
            # connection forgets it when it ends (#603).
            principal = await credentials.retain(principal, token, connection=True)
        return principal

    # -- frame dispatch -----------------------------------------------------------------------

    async def _dispatch(self, websocket: WebSocket, principal: Principal, raw_frame: str) -> None:
        credentials = self._authenticator.credentials
        if credentials is not None:
            # Each frame keeps the connection's credential alive, when its token has no expiry of its own.
            await asyncio.to_thread(credentials.renew, principal)
        try:
            payload = json.loads(raw_frame)
        except json.JSONDecodeError:
            await self._send_system(websocket, "Invalid frame: not JSON")
            return

        # Route off the raw payload: only chat frames are parsed into a BaseRequest; custom
        # routes receive their body unparsed, with no schema imposed (ECS contract).
        route = payload.get("route") if isinstance(payload, dict) else None
        if route is None or route == self._chat_route:
            try:
                request = BaseRequest.from_payload(payload)
            except Exception as e:
                await self._send_system(websocket, f"Invalid request: {e}")
                return
            await self._handle_chat(websocket, principal, request)
        elif route in self._custom_routes:
            await self._handle_custom(websocket, principal, route, payload)
        else:
            await self._send_system(websocket, f"Route '{route}' not found")

    async def _handle_chat(self, websocket: WebSocket, principal: Principal, request: BaseRequest) -> None:
        """Enqueue a chat frame; the Response Handler pushes the reply back to this pod."""
        request_id = request.request_id or str(uuid.uuid4())
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.REQUEST_HANDLER_START, request_id)
        body = request.body
        if body is None:
            await self._send_system(websocket, "body is required")
            return
        if not body.session_id:
            await self._send_system(websocket, "session_id is required")
            return
        if not body.prompt and body.resume is None:
            await self._send_system(websocket, "prompt is required unless the request carries a resume block")
            return

        # The connection's principal is the run's: `from_payload` dropped anything the frame named.
        body.principal = principal
        # A chat frame is a REST-family request: the runner serves it only the agents on `rest`.
        body.surface = "rest"
        user_id = principal.subject
        # USER_ID doubles as the WS-entered marker (spec §2 invariant): the Response Handler
        # resolves delivery from the connection store, so no return address is stamped.
        message = QueueMessage(
            body=json.dumps(body.model_dump(exclude_none=True)),
            attributes={ATTR_REQUEST_ID: request_id, ATTR_USER_ID: user_id},
            group_id=body.session_id,
            dedup_id=request_id,
        )
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.INPUT_ENQUEUED, request_id)
        try:
            # Offload the sync send so a slow broker doesn't block the event loop for
            # every other connection.
            await asyncio.to_thread(self.get_transport().send, QueueName.INPUT, message)
        except Exception:
            self._log.exception(f"Failed to enqueue WebSocket chat request: request_id={request_id}")
            await self._send_system(websocket, "Request processing failed")
            return

        self._log.info(f"Enqueued: request_id={request_id}, session_id={body.session_id}, subject={user_id}")
        await websocket.send_json(
            {
                "status": "SUCCESS",
                "message": "Request queued successfully",
                "subject": user_id,
                "request_id": request_id,
                "type": WebSocketHandlerABC.MessageType.CHAT_QUEUED.value,
            }
        )

    async def _handle_custom(self, websocket: WebSocket, principal: Principal, route: str, payload: Any) -> None:
        """Run a registered route function; a dict result goes back as a SYSTEM_RESPONSE frame."""
        try:
            result = self._custom_routes[route]({"message": payload, "principal": principal})
            if asyncio.iscoroutine(result):
                result = await result
            if result is not None:
                await websocket.send_json({**result, "type": WebSocketHandlerABC.MessageType.SYSTEM_RESPONSE.value})
        except Exception:
            self._log.exception(f"WebSocket custom route '{route}' failed")
            await self._send_system(websocket, "Route handler encountered an error")

    async def _send_system(self, websocket: WebSocket, message_text: str) -> None:
        await websocket.send_json({"status": "FAILED", "message": message_text, "type": WebSocketHandlerABC.MessageType.SYSTEM_RESPONSE.value})
