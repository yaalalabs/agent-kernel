import asyncio
import json
import logging
import threading

from ..core.config import AKConfig
from ..core.logger import TRACE, TraceStage
from ..core.model import StreamChunk
from ..core.util.async_bridge import run_async_sync
from ..core.util.factory import AKConfigError
from .consumer import ConsumerLoop
from .envelope import ATTR_AGUI, ATTR_ENDPOINT_URL, ATTR_REALTIME, ATTR_REQUEST_ID, ATTR_STATUS_CODE, ATTR_USER_ID, QueueMessage, QueueName
from .integration_delivery import IntegrationDelivery
from .response_store.base import ResponseStore
from .response_store.factory import ResponseStoreFactory
from .transport.base import QueueTransport, QueueTransportFactory
from .ws.base import WebSocketHandlerABC


class ResponseHandler:
    """Pipeline Response Handler (spec #495 §8): consumes the output queue and delivers replies:
    response store in REST modes, chunk stream for ``rest_streaming`` (SSE), WebSocket push
    in the websocket modes (whole replies or chunks). Push targets come from the shared connection store
    (wherever the user's sockets are right now), delivered to the owning gateway pod: in-process
    on the ``in_memory`` transport, pod-to-pod HTTP otherwise.

    Response-store records additionally carry the
    ``status_code`` forwarded by the Agent Runner.

    Integration traffic goes to its platform, then ``protocol`` traffic (A2A and MCP, #780) to the
    response store, both before the mode is consulted: those callers are waiting for one whole
    reply, wherever ``execution.mode`` would send everything else.
    """

    _log = logging.getLogger("ak.pipeline.response_handler")

    def __init__(
        self,
        transport: QueueTransport | None = None,
        response_store: ResponseStore | None = None,
        ws_handler: WebSocketHandlerABC | None = None,
    ):
        self._transport = transport or QueueTransportFactory.create()
        self._response_store = response_store
        self._ws_handler = ws_handler
        self._integration_delivery = IntegrationDelivery(self._log)
        # Per-thread event loop reused for realtime chunk delivery: a turn delivers tens of
        # chunks a second, and run_async_sync would build and tear one down per chunk.
        self._delivery_local = threading.local()

    def _get_store(self) -> ResponseStore:
        if self._response_store is None:
            self._response_store = ResponseStoreFactory.create()
        return self._response_store

    def _get_ws_handler(self) -> WebSocketHandlerABC:
        if self._ws_handler is None:
            from .ws.push import PodPushWebSocketHandler

            self._ws_handler = PodPushWebSocketHandler()
        return self._ws_handler

    def _trace(self, stage: TraceStage, message: QueueMessage) -> None:
        """Write a trace line for a whole reply or a delta stream's last chunk only.

        Delta sends one output message per chunk, and only the last one carries ``done: true``, so a
        request gets one line per stage however many chunks it has (#911 L2). The body is parsed
        only at ``TRACE``.
        """
        if not self._log.isEnabledFor(TRACE):
            return
        body = json.loads(message.body) if message.body else None
        if isinstance(body, dict) and body.get("done") is False:
            return
        self._log.log(TRACE, "[%s] request_id=%s", stage, message.attributes.get(ATTR_REQUEST_ID))

    def process(self, message: QueueMessage) -> None:
        """Deliver one output message: to its messaging platform, or per the execution mode."""
        integration = IntegrationDelivery.integration_of(message.attributes)
        if integration and message.attributes.get(ATTR_REALTIME):
            self._deliver_realtime(message, integration)
            return
        self._trace(TraceStage.OUTPUT_RECEIVED, message)
        if integration:
            body = json.loads(message.body) if message.body else {}
            status_code = int(message.attributes.get(ATTR_STATUS_CODE, "200"))
            self._integration_delivery.deliver(integration, message.attributes, body, status_code, session_id=message.group_id)
            return
        if QueueMessage.protocol_of(message.attributes):
            self._store_response(message)
            return

        # AG-UI chunks always go to the response store, whatever the app's execution mode is: the
        # caller is holding an SSE socket in the edge process, which drains the store.
        if message.attributes.get(ATTR_AGUI):
            self._store_chunk(message)
            return

        execution = AKConfig.get().execution
        if execution.is_websocket:
            kind = WebSocketHandlerABC.MessageType.STREAM_CHUNK if execution.is_delta else WebSocketHandlerABC.MessageType.CHAT_RESPONSE
            self._broadcast(message, kind)
            return
        if execution.is_sse:
            # Drained by the Request Handler's SSE generator from the chunk-streaming store.
            self._store_chunk(message)
            return
        self._store_response(message)

    def on_permanent_failure(self, message: QueueMessage) -> None:
        """Deliver an error for an output message that exhausted its retries, so the waiting
        client never hangs. Catches own exceptions."""
        max_receive_count = AKConfig.get().execution.queues.output.max_receive_count
        self._log.error(f"Permanent failure for output message {message.message_id} after {max_receive_count} retries")
        try:
            integration = IntegrationDelivery.integration_of(message.attributes)
            if integration:
                if message.attributes.get(ATTR_REALTIME):
                    self._deliver_realtime_failure(message, integration)
                else:
                    self._integration_delivery.deliver_permanent_failure(integration, message.attributes, session_id=message.group_id)
                return

            request_id = message.attributes.get(ATTR_REQUEST_ID)
            error_text = f"Failed to process message after {max_receive_count} retries"
            if QueueMessage.protocol_of(message.attributes):
                self._store_failure_record(message, request_id, error_text)
                return

            if message.attributes.get(ATTR_AGUI):
                if request_id:
                    store = self._get_store()
                    if store.supports_chunk_streaming():
                        store.add_chunk(request_id, StreamChunk(error=error_text, done=True).model_dump(exclude_none=True))
                    else:
                        self._log.warning("Cannot deliver permanent-failure AG-UI chunk: response store does not support chunk streaming")
                return

            execution = AKConfig.get().execution

            if execution.is_delta:
                error_chunk = StreamChunk(error=error_text, done=True).model_dump(exclude_none=True)
                if message.group_id:
                    error_chunk["session_id"] = message.group_id
                if execution.is_websocket:
                    self._broadcast_error(message, error_chunk, WebSocketHandlerABC.MessageType.STREAM_CHUNK)
                elif request_id:
                    store = self._get_store()
                    if store.supports_chunk_streaming():
                        store.add_chunk(request_id, error_chunk)
                    else:
                        self._log.warning("Cannot deliver permanent-failure stream chunk: response store does not support chunk streaming")
                return
            if execution.is_websocket:
                error_payload = {"error": error_text, "request_id": request_id}
                if message.group_id:
                    error_payload["session_id"] = message.group_id
                self._broadcast_error(message, error_payload, WebSocketHandlerABC.MessageType.SYSTEM_RESPONSE)
                return

            self._store_failure_record(message, request_id, error_text)
        except Exception:
            self._log.exception("Failed to handle permanent-failure output message")

    def start(self, exit_on_shutdown: bool = True) -> None:
        """Run the blocking output-queue consumer loop.

        :param exit_on_shutdown: True for a standalone container main (drain then exit the
            process); IOHandler passes False so its outer runner coordinates the exit after
            every pipeline loop has finished its in-flight work.
        """
        queues = AKConfig.get().execution.queues
        self._transport.check_consumer_capacity(QueueName.OUTPUT, queues.output.no_of_consumers)
        ConsumerLoop(
            process=self.process,
            on_permanent_failure=self.on_permanent_failure,
            max_receive_count=queues.output.max_receive_count,
            num_consumers=queues.output.no_of_consumers,
            batch_size=queues.batch_size or 1,
            consumer_factory=lambda: self._transport.create_consumer(QueueName.OUTPUT),
            thread_name_prefix="response-handler",
            queue=QueueName.OUTPUT,
            logger=self._log,
            exit_on_shutdown=exit_on_shutdown,
        ).run()

    # -- delivery paths ----------------------------------------------------------------------

    @staticmethod
    def _realtime_edge(message: QueueMessage):
        """The live edge (e.g. a LiveKit room) a realtime output message belongs to, or None.

        A stateful edge registers itself in this process when its edge starts, keyed by session
        id, which is the output message's group id. Imported lazily, as ``IntegrationDelivery``
        imports the adapter factory, so a process without integrations never loads that package.
        """
        from ..integration.adapter.registry import StatefulEdgeRegistry

        return StatefulEdgeRegistry.get(message.group_id)

    def _deliver_realtime(self, message: QueueMessage, integration: str) -> None:
        """Deliver one realtime output message to the live edge that sent the request.

        Realtime traffic is integration traffic, but its outbound side is a live connection in this
        process rather than a webhook adapter, so it is resolved from the edge registry instead of
        going through ``IntegrationDelivery``. The body is the serialised ``StreamChunk`` the realtime
        pool emitted, re-parsed so the edge receives the typed chunk, and it is delivered on this
        thread's persistent loop because ``run_async_sync`` would create and destroy one per chunk
        at realtime rates. Raising when the edge is gone is deliberate, as for every delivery: the
        ConsumerLoop retries, then hands the message to ``on_permanent_failure``.
        """
        adapter = self._realtime_edge(message)
        if adapter is None:
            raise ValueError(f"No active realtime edge connection found for session {message.group_id}")

        reply_context = IntegrationDelivery.reply_context(message.attributes)
        body = json.loads(message.body) if message.body else {}
        if not isinstance(body, dict):
            body = {"result": body}
        status_code = int(message.attributes.get(ATTR_STATUS_CODE, "200"))
        if status_code >= 400:
            self._log.error(
                f"Output error: integration={integration}, session_id={message.group_id}, "
                f"request_id={message.attributes.get(ATTR_REQUEST_ID)}, status_code={status_code}, error={body.get('error')}"
            )
            run_async_sync(adapter.deliver_error(adapter.ERROR_MESSAGE, reply_context))
            return

        chunk = StreamChunk.model_validate(body)
        loop = getattr(self._delivery_local, "loop", None)
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            self._delivery_local.loop = loop
        loop.run_until_complete(adapter.deliver_chunk(chunk, reply_context))
        self._log.debug(f"Output done: delivered chunk to {integration}: session_id={message.group_id}")

    def _deliver_realtime_failure(self, message: QueueMessage, integration: str) -> None:
        """Tell the live edge that a realtime output message failed for good, if it is still connected."""
        adapter = self._realtime_edge(message)
        if adapter is None:
            self._log.warning(f"Could not find live edge connection for session_id={message.group_id}")
            return
        run_async_sync(adapter.deliver_error(adapter.ERROR_MESSAGE, IntegrationDelivery.reply_context(message.attributes)))
        self._log.info(f"Delivered permanent-failure message to {integration}: session_id={message.group_id}")

    def _store_response(self, message: QueueMessage) -> None:
        request_id = message.attributes.get(ATTR_REQUEST_ID)
        if not request_id:
            raise ValueError("request_id is required in queue message attributes")

        body = json.loads(message.body) if message.body else {}
        session_id = body.get("session_id") if isinstance(body, dict) else None
        record = {
            "session_id": session_id or message.group_id,
            "request_id": request_id,
            "status_code": int(message.attributes.get(ATTR_STATUS_CODE, "200")),
            "body": body,
        }
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.RESPONSE_DELIVERED, request_id)
        self._get_store().add_message(record)
        self._log.info(f"Output done: stored response: request_id={request_id}, status_code={record['status_code']}")

    def _store_failure_record(self, message: QueueMessage, request_id: str | None, error_text: str) -> None:
        """Store a 500 record for a caller polling the response store, so it never waits out its budget."""
        if not request_id:
            self._log.warning("Cannot store permanent-failure response: request_id missing")
            return
        error_payload = {"error": error_text, "request_id": request_id}
        if message.group_id:
            error_payload["session_id"] = message.group_id
        self._get_store().add_message({"session_id": message.group_id, "request_id": request_id, "status_code": 500, "body": error_payload})
        self._log.info(f"Stored permanent-failure error: request_id={request_id}")

    def _store_chunk(self, message: QueueMessage) -> None:
        request_id = message.attributes.get(ATTR_REQUEST_ID)
        if not request_id:
            raise ValueError("request_id is required in queue message attributes")
        store = self._get_store()
        if not store.supports_chunk_streaming():
            raise AKConfigError(
                "rest_streaming (SSE) and AG-UI delivery require a chunk-streaming response store (in_memory, redis, valkey, "
                "or a BYO store with the capability)"
            )
        self._trace(TraceStage.RESPONSE_DELIVERED, message)
        store.add_chunk(request_id, json.loads(message.body))

    def _broadcast(self, message: QueueMessage, message_type: WebSocketHandlerABC.MessageType) -> None:
        """Push an output message to the user's current WebSocket connections.

        The connection store resolves where the user's sockets are; this method knows only the
        user. Raising on a missing attribute or a failed delivery is deliberate: the
        ConsumerLoop retries the message up to ``max_receive_count`` and then hands it to
        ``on_permanent_failure``, so a briefly unreachable gateway gets its retries and a gone
        client is dropped after a bounded number of attempts.
        """
        user_id = message.attributes.get(ATTR_USER_ID)
        if not user_id:
            raise ValueError("user_id is required in queue message attributes for WebSocket delivery")

        body = json.loads(message.body) if message.body else {}
        if not isinstance(body, dict):
            body = {"response": body}

        # before the send: after it, a CPU-starved task logs it after the client already has the reply
        self._trace(TraceStage.RESPONSE_DELIVERED, message)
        # endpoint_url is the API Gateway return address on ECS; pod push ignores it.
        self._get_ws_handler().broadcast(
            endpoint_url=message.attributes.get(ATTR_ENDPOINT_URL), message=body, user_id=user_id, message_type=message_type
        )
        # Chunks are one message per token: INFO here would log the whole reply token by token.
        log = self._log.debug if message_type == WebSocketHandlerABC.MessageType.STREAM_CHUNK else self._log.info
        log(f"Output done: broadcasted {message_type.value} via WebSocket: user_id={user_id}")

    def _broadcast_error(self, message: QueueMessage, error_message: dict, message_type: WebSocketHandlerABC.MessageType) -> None:
        """Best-effort WebSocket delivery of a permanent-failure error (never hang the client silently)."""
        user_id = message.attributes.get(ATTR_USER_ID)
        if not user_id:
            self._log.warning(f"Cannot broadcast permanent-failure {message_type.value}: user_id missing")
            return
        self._get_ws_handler().broadcast(
            endpoint_url=message.attributes.get(ATTR_ENDPOINT_URL), message=error_message, user_id=user_id, message_type=message_type
        )
        self._log.info(f"Broadcasted permanent-failure {message_type.value} via WebSocket: user_id={user_id}")
