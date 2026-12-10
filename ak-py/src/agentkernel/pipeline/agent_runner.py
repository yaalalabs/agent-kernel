import json
import logging
from typing import Any

from ..core.chat_service import ChatService
from ..core.config import AKConfig
from ..core.event import PausedInterruption
from ..core.logger import TRACE, TraceStage
from ..core.model import AgentPausedReplyAny, BaseRunRequest, ExecutionMode, Principal, StreamChunk
from ..core.util.factory import AKConfigError
from .consumer import ConsumerLoop
from .envelope import (
    ATTR_AGUI,
    ATTR_ENDPOINT_URL,
    ATTR_PROTOCOL,
    ATTR_REQUEST_ID,
    ATTR_STATUS_CODE,
    ATTR_THREAD,
    ATTR_USER_ID,
    QueueMessage,
    QueueName,
)
from .integration_delivery import IntegrationDelivery
from .thread_runner import ThreadRunner
from .transport.base import QueueTransport, QueueTransportFactory

# Attributes forwarded from an input message to its output message(s). ENDPOINT_URL is part of
# the SQS/ECS wire format only (the pipeline neither stamps nor reads it, spec #495 §2): it is
# forwarded so ECS-entered messages keep their return address through a pipeline runner.
# PROTOCOL is forwarded so the Response Handler stores an A2A/MCP reply whatever the mode (#780).
# The integration return address (``integration`` plus every ``reply_*``) is the rule shared with
# the serverless runner, so it comes from IntegrationDelivery. AGUI is listed here because the
# Response Handler branches on it off the *output* message.
_FORWARDED_ATTRIBUTES = (ATTR_REQUEST_ID, ATTR_USER_ID, ATTR_ENDPOINT_URL, ATTR_PROTOCOL, ATTR_AGUI)


def _is_forwarded(key: str) -> bool:
    """Whether an input attribute travels on to the output message."""
    return key in _FORWARDED_ATTRIBUTES or IntegrationDelivery.is_routing_attribute(key)


class AgentRunner:
    """Pipeline Agent Runner (spec #495 §8): consumes the input queue, executes via the
    ChatService execution layer, and forwards the reply to the output queue.

    Transport-agnostic and instance-based. The
    ``run()`` classmethod is the two-process container entry point; ``start()`` runs the
    blocking consumer loop on an already-constructed instance.
    """

    _log = logging.getLogger("ak.pipeline.agent_runner")

    def __init__(self, transport: QueueTransport | None = None, chat_service: ChatService | None = None):
        self._transport = transport or QueueTransportFactory.create()
        self._chat_service = chat_service or ChatService()

    def process(self, message: QueueMessage) -> None:
        """Dispatch one input message on its markers. **Not an override point.**

        Marker dispatch belongs above the runner class, not inside one: ``IOHandler`` picks
        ``AgentRunner`` or ``StreamAgentRunner`` from the configured execution mode, and an AG-UI
        message must take the AG-UI branch either way. A subclass that needs different run
        behaviour overrides :meth:`_process_run`; overriding this method would silently drop
        every marker branch for that mode.

        When the runner is done with the message, however it went, the inbound credential its
        principal carries is deleted (#603): the queued path's counterpart of ``Runtime``'s release,
        covering a request refused before any run starts. A redelivered message therefore finds no
        credential, which a tool reports as ``CredentialError``.
        """
        try:
            if message.attributes.get(ATTR_AGUI):
                return self._process_agui(message)
            return self._process_run(message)
        finally:
            self._release_credential(message)

    @classmethod
    def _release_credential(cls, message: QueueMessage) -> None:
        """
        Deletes the run's inbound credential, named by the body principal's ``credential_ref``. A connection's
        reference is left alone. Never raises; the identity package is reached only when the body carries a reference.

        :param message: The input message.
        """
        if '"credential_ref"' not in message.body:
            return
        try:
            principal = BaseRunRequest.model_validate(json.loads(message.body)).principal
        except Exception:
            return
        from ..identity.credential.manager import CredentialManager

        CredentialManager.release_for(principal)

    @staticmethod
    def _validate_credential_store(transport_type: str, config: Any) -> None:
        """
        Refuses an ``identity.credentials`` store that lives in one process's memory on a broker transport: the
        process that keeps a request's credential (the one that accepts requests, or a WebSocket gateway) is not
        the one that runs the agent and reads it.

        :param transport_type: The resolved transport.
        :param config: The configuration.
        :raises AKConfigError: If the store is in-memory and the transport is a broker.
        """
        if transport_type == "in_memory" or getattr(getattr(config, "identity", None), "credentials", None) is None:
            return
        from ..identity.credential.manager import CredentialManager

        CredentialManager.require_shared_store(config, f"on the {transport_type} transport")

    @staticmethod
    def _build_credentials() -> None:
        """
        Builds the credentials capability before the runner takes a message, when ``identity.credentials`` is configured.

        A process that accepts requests builds it while it starts, with the identity dependency. A queue worker
        authenticates nobody, so nothing else builds it until a run first asks for a token, and the broker turns a
        block that cannot be built into "credentials are unavailable" for that run. Built here, an encryption key
        that is not set or the secret of an ``rfc8693`` default client stops the worker instead.

        :raises AKConfigError: If the block cannot be built into a store and its exchangers.
        """
        from ..identity.credential.manager import CredentialManager

        CredentialManager.get()

    @staticmethod
    def _build_cost() -> None:
        """
        Builds cost management before the runner takes a message, when a ``cost`` block is configured.

        The runner makes the model calls, so a gateway or key store that cannot be built stops the worker rather than
        failing every run.

        :raises AKConfigError: If the ``cost`` block cannot be built.
        """
        if getattr(AKConfig.get(), "cost", None) is None:
            return
        from ..cost.manager import CostManager

        CostManager.get()

    def _process_run(self, message: QueueMessage) -> None:
        """Run one unmarked request and forward the reply to the output queue with its status."""
        body = BaseRunRequest.model_validate(json.loads(message.body))
        request_id = self._resolve_request_metadata(message, body)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_RECEIVED, request_id)

        self._log.info(f"Agent start: request_id={request_id}, session_id={body.session_id}, agent={body.agent}")

        # ChatService(rest_api_mode=False) returns (status_code, response_dict); unlike ECS,
        # the status travels to the output message as the STATUS_CODE attribute (spec §12.6).
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_START, request_id)
        status_code, agent_response = self._chat_service.process_chat_request(req=body, requests=body.requests)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_DONE, request_id)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.OUTPUT_ENQUEUED, request_id)
        self._send_to_output(message, agent_response, status_code)

        media_type = agent_response.get("media_type") if isinstance(agent_response, dict) else None
        self._record_thread_reply(message, body, status_code, self._reply_to_record(agent_response, body.session_id), media_type)

        self._log.info(f"Agent done: request_id={request_id}, status_code={status_code}")

    def _process_agui(self, message: QueueMessage) -> None:
        """Run one AG-UI request, fanning each event out as its own output message.

        Streams because of the marker, not because of ``execution.mode``: IOHandler picks the
        runner class once from the configured mode, so an app on the default ``rest`` would
        otherwise produce a single non-streamed reply for a surface that is always a stream.

        The ``user_id`` guard ``StreamAgentRunner._process_run`` applies does not belong here — that is
        the WebSocket-entered marker, and AG-UI chunks go to the response store, never to a socket
        the gateway owns. Thread recording is likewise absent: ``ATTR_AGUI`` is not ``ATTR_THREAD``.

        The run goes through the handler prepared here rather than a ``ChatService`` wrapper, which
        would resolve its own and leave the applied envelope on a session the run never sees. The
        state comparison is the runner's for the reason the edge cannot make it: a cached session
        store returns the caller's own copy, so an edge-side before/after finds no change.

        Output order is content chunks, then the state snapshot, then the terminator — ``stream()``
        returns at the first chunk carrying ``done``, so anything sent after it is never read.
        """
        from ..integration.agui.run_input import AGUIRunEnvelope, AGUIRunRequest
        from ..integration.agui.state import AGUIState

        body = AGUIRunRequest.model_validate(json.loads(message.body))
        request_id = self._resolve_request_metadata(message, body)
        self._log.info(f"AG-UI agent start: request_id={request_id}, session_id={body.session_id} (receive_count={message.receive_count})")

        handler = self._chat_service.prepare_agent_handler(body.session_id, body.agent, surface=body.surface, principal=body.principal)
        session = handler.service.session if handler.service is not None else None
        if session is None:
            # The edge already resolved this agent, so the two resolution paths disagree.
            self._log.error(f"Agent '{body.agent}' could not be selected in the runner for request_id={request_id}")
            self._send_to_output(message, {"error": f"Agent '{body.agent}' could not be selected for this run", "done": True}, status_code=None)
            return

        AGUIRunEnvelope.apply(session, body.agui)
        state_before = AGUIState.snapshot_state(session)

        chunk_count = 0
        terminal: dict | None = None
        for chunk in handler.run_stream_sync(body.requests or [], principal=body.principal):
            payload = json.loads(chunk.model_dump_json())
            if payload.get("done"):
                terminal = payload  # withheld until after the snapshot; see the ordering note above
                continue
            # Retry attempts get distinct chunk dedup ids so a redelivery's chunks never collide.
            self._send_to_output(message, payload, status_code=None, dedup_suffix=f"{message.receive_count}-{chunk_count}")
            chunk_count += 1

        state_after = AGUIState.read_state(session)
        if state_after != state_before:
            # The edge maps this chunk to StateSnapshotEvent.
            self._send_to_output(message, {"agui_state": state_after}, status_code=None, dedup_suffix=f"{message.receive_count}-{chunk_count}")
            chunk_count += 1

        if terminal is not None:
            self._send_to_output(message, terminal, status_code=None, dedup_suffix=f"{message.receive_count}-{chunk_count}")
            chunk_count += 1

        self._log.info(f"AG-UI agent done: request_id={request_id}, chunks={chunk_count}")

    def on_permanent_failure(self, message: QueueMessage) -> None:
        """Surface an input message that exhausted its retries as an error reply. Catches own exceptions.

        An AG-UI message gets a terminal stream chunk instead of a plain error body: a reader stops
        at the first chunk carrying ``done``, so an error without it leaves the edge waiting out its
        whole budget and then reporting a generic timeout, and the real reason never arrives.
        """
        self._log.error(f"Permanent failure for message {message.message_id}")
        try:
            max_receive_count = AKConfig.get().execution.queues.input.max_receive_count
            reason = f"Failed to process message after {max_receive_count} retries"
            if message.attributes.get(ATTR_AGUI):
                error_chunk = StreamChunk(error=reason, done=True).model_dump(exclude_none=True)
                self._send_to_output(message, error_chunk, status_code=None, dedup_suffix=f"{message.receive_count}-error")
                return
            self._send_to_output(message, {"error": reason}, 500)
        except Exception:
            self._log.exception("Failed to send permanent-failure error to output queue")

    def start(self, exit_on_shutdown: bool = True) -> None:
        """Run the blocking input-queue consumer loop (the container main loop).

        :param exit_on_shutdown: True for a standalone container main (drain then exit the
            process); IOHandler passes False so its outer runner coordinates the exit after
            every pipeline loop has finished its in-flight work.
        """
        queues = AKConfig.get().execution.queues
        self._transport.check_consumer_capacity(QueueName.INPUT, queues.input.no_of_consumers)
        ConsumerLoop(
            process=self.process,
            on_permanent_failure=self.on_permanent_failure,
            max_receive_count=queues.input.max_receive_count,
            num_consumers=queues.input.no_of_consumers,
            batch_size=queues.batch_size or 1,
            consumer_factory=lambda: self._transport.create_consumer(QueueName.INPUT),
            thread_name_prefix="agent-runner",
            queue=QueueName.INPUT,
            logger=self._log,
            exit_on_shutdown=exit_on_shutdown,
            extra_tasks=self._get_extra_tasks(),
        ).run()

    def _get_extra_tasks(self) -> list[ThreadRunner.Task]:
        """Override in subclasses to run additional background tasks alongside the consumer loop."""
        return []

    @classmethod
    def run(cls) -> None:
        """Two-process container entry point. Dispatches to StreamAgentRunner for the streaming modes."""
        transport_type = QueueTransportFactory.resolve_type()
        if transport_type == "in_memory":
            raise AKConfigError("the in_memory transport runs in-process: start IOHandler (single-process topology) instead of AgentRunner")
        cls._validate_credential_store(transport_type, AKConfig.get())
        cls._build_credentials()
        cls._build_cost()
        # cls check avoids redirect loops when StreamAgentRunner.run() is reached via inheritance.
        if cls is AgentRunner:
            execution = AKConfig.get().execution
            if execution.mode == ExecutionMode.REALTIME:
                return RealtimeAgentRunner.run()
            if execution.is_delta:
                return StreamAgentRunner.run()
        # A standalone runner container is usually PID 1: without these handlers SIGTERM never
        # arrives and pod/task stop hangs until SIGKILL instead of draining in-flight runs.
        ThreadRunner.install_shutdown_signal_handlers(cls._log)

        cls().start()

    # -- shared plumbing --------------------------------------------------------------------

    @classmethod
    def _reply_to_record(cls, agent_response: Any, session_id: str) -> Any:
        """
        Pick what the thread recorder should store for one response.

        A paused run is the exception: `result` holds the serialised pause, not something the agent
        said. `ResponseBuilder` promotes the pause keys beside it so a client can branch without
        parsing `result`, and this is such a client.

        :param agent_response: The response body the chat service built, or a non-dict reply.
        :param session_id: The request's session, for a body that carries none of its own.
        :return: The paused reply, the body's `result`, or the response itself.
        """
        if not isinstance(agent_response, dict):
            return agent_response
        if agent_response.get("status") == "PAUSED":
            return cls._paused_reply(agent_response, session_id)
        return agent_response.get("result")

    @staticmethod
    def _paused_reply(source: dict, session_id: str) -> AgentPausedReplyAny:
        """Rebuild the reply a paused run produced from the pause keys its source carries.

        Neither runner holds the reply itself — one has a response body, the other a streamed event
        — but both carry the keys it was built from. Rebuilding the model rather than assembling a
        dict keeps the content coming from `AgentPausedReplyAny`'s own validator, so every surface
        stores the same bytes for the same pause.

        :param source: The response body or the streamed event, holding the pause keys.
        :param session_id: The request's session, used when the source carries none of its own.
        :return: The paused reply the thread recorder stores.
        """
        return AgentPausedReplyAny(
            run_id=source["run_id"],
            session_id=source.get("session_id") or session_id,
            agent=source["agent"],
            interruptions=[PausedInterruption(**interruption) for interruption in source["interruptions"]],
        )

    @classmethod
    def _record_thread_reply(cls, message: QueueMessage, body: BaseRunRequest, status_code: int, result, media_type: str | None = None) -> None:
        """Append the assistant message to the conversation thread this request belongs to.

        The other half of the split: ``ThreadRecorder.pre_run`` ran at the edge (the thread
        handler, before the request was enqueued), so only the reply is left, and only this
        process has it. The ``thread`` attribute is what says the edge recorded a user message
        for this request — without it a plain queue request would grow a thread nothing asked
        for.

        Called **after** ``_send_to_output`` deliberately. Recording first would duplicate the
        assistant message whenever the send then failed and the message was redelivered; this
        order trades that for losing a recording if the process dies in between, which is the
        safer direction (the caller still got its answer).

        Imported lazily and locally for the same reason as
        ``IntegrationDelivery._outbound_adapter``: threads are an ``integration`` capability, and a
        module-scope import would make every runner process — including ones with no thread
        block configured — pay for the thread stores.

        :param message: The input message, carrying the ``thread`` marker.
        :param body: The validated request body; supplies the session the thread is keyed by.
        :param status_code: The status the run produced; a failure records nothing.
        :param result: The agent's reply — the response body's ``result``, an object for a labelled
            reply and text for every other.
        :param media_type: The reply's label, which the response body carries beside ``result``
            rather than on it. Dropping it here is what left replayed history unlabelled (#763).
        """
        if not message.attributes.get(ATTR_THREAD) or status_code >= 400 or result in (None, ""):
            return
        try:
            from ..integration.thread.manager import ConversationThreadManager
            from ..integration.thread.recorder import ThreadRecorder

            manager = ConversationThreadManager.get()
            if manager is None:
                cls._log.warning(
                    "Input message is marked for thread recording but this process has no 'thread' "
                    "config block: the user message was recorded at the edge and the reply is lost. "
                    "Give the agent-runner process the same thread configuration as the API process."
                )
                return
            ThreadRecorder(manager).post_run(body, result, media_type)
        except Exception:
            cls._log.exception(f"Failed to record the assistant message for session_id={body.session_id}")

    @staticmethod
    def _resolve_request_metadata(message: QueueMessage, body: BaseRunRequest) -> str:
        """Resolve the message's request_id, preferring the attribute over the body.

        Scheduled triggers carry their metadata in the body instead of message attributes (the
        one delivery contract every schedule provider can honor), so the body is the fallback.
        A body-resolved id is injected back into the attributes because the output side forwards
        request_id/user_id from there (``_send_to_output``, ``ResponseHandler._store_response``).
        An attribute-resolved id is set on a body that carries none, so the run publishes the id
        the queue carries (``Session.get_request_id``) instead of minting its own.

        :param message: The input message; its attributes are updated on the body-fallback path.
        :param body: The already-validated request body (``extra="allow"``, so a trigger's
            request_id arrives as an extra attribute); given the attribute's id when it has none.
        :return: The resolved request id.
        :raises ValueError: If neither the attributes nor the body carry a request_id.
        """
        request_id = message.attributes.get(ATTR_REQUEST_ID)
        if request_id:
            if not getattr(body, "request_id", None):
                body.request_id = request_id
            return request_id

        request_id = getattr(body, "request_id", None)
        if not request_id:
            raise ValueError("request_id is required in queue message attributes or body")

        message.attributes[ATTR_REQUEST_ID] = request_id
        subject = Principal.subject_of(body.principal)
        if subject:
            message.attributes.setdefault(ATTR_USER_ID, subject)
        return request_id

    def _send_to_output(self, source: QueueMessage, response_body, status_code: int | None = None, dedup_suffix: str | None = None) -> None:
        attributes = {key: value for key, value in source.attributes.items() if _is_forwarded(key)}
        if status_code is not None:
            attributes[ATTR_STATUS_CODE] = str(status_code)

        dedup_id = source.dedup_id
        if dedup_id and dedup_suffix:
            dedup_id = f"{dedup_id}-{dedup_suffix}"

        group_id = source.group_id
        if group_id is None and isinstance(response_body, dict):
            group_id = response_body.get("session_id")

        self._transport.send(
            QueueName.OUTPUT,
            QueueMessage(body=response_body, attributes=attributes, group_id=group_id, dedup_id=dedup_id),
        )


class StreamAgentRunner(AgentRunner):
    """Delta-reply sibling: fans out each streamed chunk as its own output message (spec #495 §8).

    Under ``websocket_streaming`` on a broker transport the chunks are pushed over WebSocket, so the
    USER_ID attribute (the WS-entered marker, spec #495 §2) is required. Under ``rest_streaming``
    the chunks go to the response store and are served over SSE, where no user is needed.

    Integration and ``protocol`` traffic takes the single-reply path instead: a messaging platform
    has no streaming consumer, and an A2A or MCP caller waits for one whole reply in the response
    store (#780).
    """

    _log = logging.getLogger("ak.pipeline.stream_agent_runner")

    def _process_run(self, message: QueueMessage) -> None:
        if self._wants_single_reply(message):
            return super()._process_run(message)

        body = BaseRunRequest.model_validate(json.loads(message.body))

        request_id = self._resolve_request_metadata(message, body)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_RECEIVED, request_id)
        if not message.attributes.get(ATTR_USER_ID) and AKConfig.get().execution.is_websocket and QueueTransportFactory.resolve_type() != "in_memory":
            raise ValueError("user_id is required in queue message attributes for websocket_streaming over a broker transport")

        self._log.info(f"Stream agent start: request_id={request_id} (receive_count={message.receive_count})")
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_START, request_id)

        chunk_count = 0
        deltas: list[str] = []
        error_seen = False
        paused: AgentPausedReplyAny | None = None
        for raw_chunk in self._chat_service.process_stream_chat_sync(req=body, requests=body.requests):
            if chunk_count == 0:
                self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_FIRST_CHUNK, request_id)
            chunk = json.loads(raw_chunk)
            if chunk.get("error"):
                error_seen = True
            if chunk.get("delta"):
                deltas.append(chunk["delta"])
            event = chunk.get("event") or {}
            if event.get("type") == "run_paused":
                paused = self._paused_reply(event, body.session_id)
            # Retry attempts get distinct chunk dedup ids so a redelivery's chunks never collide.
            self._send_to_output(message, chunk, status_code=None, dedup_suffix=f"{message.receive_count}-{chunk_count}")
            chunk_count += 1
        # Each chunk is sent inside the loop, so the last send is already done here (#911 Q2).
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_DONE, request_id)
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.OUTPUT_ENQUEUED, request_id)

        if not error_seen:
            if paused is not None:
                # 202, not the 200 the ordinary branch records under: a paused run has not completed.
                self._record_thread_reply(message, body, 202, paused)
            elif deltas:
                self._record_thread_reply(message, body, 200, "".join(deltas))

        self._log.info(f"Stream agent done: request_id={request_id}, chunks={chunk_count}")

    def on_permanent_failure(self, message: QueueMessage) -> None:
        if self._wants_single_reply(message) or message.attributes.get(ATTR_AGUI):
            return super().on_permanent_failure(message)

        self._log.error(f"Permanent failure for message {message.message_id}")
        try:
            max_receive_count = AKConfig.get().execution.queues.input.max_receive_count
            error_chunk = StreamChunk(error=f"Failed to process message after {max_receive_count} retries", done=True).model_dump(exclude_none=True)
            if message.group_id:
                error_chunk["session_id"] = message.group_id
            self._send_to_output(message, error_chunk, status_code=None, dedup_suffix=f"{message.receive_count}-error")
        except Exception:
            self._log.exception("Failed to send permanent-failure stream chunk to output queue")

    @staticmethod
    def _wants_single_reply(message: QueueMessage) -> bool:
        """Whether this message's consumer takes one whole reply rather than chunks."""
        is_integration = IntegrationDelivery.integration_of(message.attributes) is not None  # Slack, WhatsApp, ...
        is_protocol = QueueMessage.protocol_of(message.attributes) is not None  # A2A, MCP
        return is_integration or is_protocol


class RealtimeAgentRunner(AgentRunner):
    """REALTIME-mode sibling (spec #405, #810): dedicated consumer for WebRTC/audio streaming.

    ``protocol`` traffic is not realtime: an A2A or MCP caller waits for one whole reply in the
    response store, so it takes the base single-reply path instead of the connection pool (#780).
    """

    _log = logging.getLogger("ak.pipeline.realtime_agent_runner")

    def _get_extra_tasks(self) -> list[ThreadRunner.Task]:
        # Imported here, as ``ResponseHandler`` imports ``StatefulEdgeRegistry``: ``pipeline`` does not load ``realtime`` at module level.
        from ..realtime.pool import RealtimeConnectionPool

        pool = RealtimeConnectionPool.initialize()
        return [pool.get_task()]

    def _process_run(self, message: QueueMessage) -> None:
        if QueueMessage.protocol_of(message.attributes):
            return super()._process_run(message)

        from ..realtime.pool import RealtimeConnectionPool  # lazy: see ``_get_extra_tasks``

        body = BaseRunRequest.model_validate(json.loads(message.body))
        request_id = self._resolve_request_metadata(message, body)
        RealtimeConnectionPool.initialize().dispatch(body, request_id, message.attributes.get(ATTR_USER_ID), message.attributes, self._chat_service)
        self._log.debug(f"Realtime chunk: request_id={request_id} (receive_count={message.receive_count})")

    def on_permanent_failure(self, message: QueueMessage) -> None:
        """Tell the room its input failed, as a marked error chunk its edge can deliver. Catches own exceptions.

        An AG-UI or ``protocol`` message is not a room's input: it goes back to the base handler,
        which terminates an AG-UI stream with a ``done`` chunk and gives an A2A/MCP caller its
        error reply (#780).
        """
        if message.attributes.get(ATTR_AGUI) or QueueMessage.protocol_of(message.attributes):
            return super().on_permanent_failure(message)

        self._log.error(f"Permanent failure for message {message.message_id}")
        try:
            from ..realtime.pool import RealtimeConnectionPool  # lazy: see ``_get_extra_tasks``

            max_receive_count = AKConfig.get().execution.queues.input.max_receive_count
            dedup_id = f"{message.dedup_id}-{message.receive_count}-error" if message.dedup_id else None
            RealtimeConnectionPool.send_permanent_failure(
                self._transport, message.attributes, message.group_id, dedup_id, f"Failed to process message after {max_receive_count} retries"
            )
        except Exception:
            self._log.exception("Failed to send permanent-failure error chunk to output queue")
