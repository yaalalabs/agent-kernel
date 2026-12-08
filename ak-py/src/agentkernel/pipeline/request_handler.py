import asyncio
import base64
import json
import logging
import uuid
from collections.abc import AsyncGenerator
from typing import Any, NoReturn

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..api.handler import AgentRESTRequestHandler
from ..core.chat_service import ChatService, RequestBuilder
from ..core.config import AKConfig
from ..core.logger import TRACE, TraceStage
from ..core.model import BaseRunRequest, ChatRunRequest, ExecutionMode, FileData, ImageData
from ..core.multimodal.storage import AttachmentStorageManager
from ..core.registry import AgentNotFoundError
from ..core.runtime import Runtime
from ..core.service import AgentService
from ..core.util.factory import AKConfigError
from .envelope import ATTR_PROTOCOL
from .producer import RequestProducer
from .response_store.base import ResponseStore
from .response_store.factory import ResponseStoreFactory
from .transport.base import QueueTransport, QueueTransportFactory

_DEFAULT_RESPONSE_RETRY = (60, 1.0)


class QueuedReply(BaseModel):
    """One whole reply read back from the response store, as ``RestHandler.request`` returns it.

    ``body`` is kept exactly as the Agent Runner produced it (``ResponseBuilder.build_response``),
    so a caller reads the same keys a REST client does; the properties only save each surface
    from repeating the dict checks.
    """

    request_id: str
    status_code: int = 200
    body: Any = None

    @property
    def is_error(self) -> bool:
        """Whether the run failed: a status of 400 or above."""
        return self.status_code >= 400

    @property
    def result(self) -> Any:
        """The reply's ``result`` when the body is a dict, else None."""
        return self.body.get("result") if isinstance(self.body, dict) else None

    @property
    def media_type(self) -> str | None:
        """The structured reply's ``media_type`` when the body is a dict and carries one, else None."""
        return self.body.get("media_type") if isinstance(self.body, dict) else None

    @property
    def error(self) -> str | None:
        """The failed run's ``error`` when the body is a dict and carries one, else None."""
        return self.body.get("error") if isinstance(self.body, dict) else None

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "QueuedReply":
        """Build a reply from a response-store record (``{session_id, request_id, status_code, body}``).

        A missing status counts as 200, the rule REST applies to records written before the
        status was forwarded.

        :param record: The record the Response Handler stored.
        :return: The reply.
        """
        return cls(
            request_id=str(record.get("request_id") or ""),
            status_code=int(record.get("status_code") or 200),
            body=record.get("body"),
        )


class ReplyTimeoutError(TimeoutError):
    """The wait budget ran out before the reply was stored."""

    def __init__(self, request_id: str, retry_count: int, delay: float):
        """
        :param request_id: The request that got no reply.
        :param retry_count: The number of store reads the budget allowed.
        :param delay: The seconds between those reads.
        """
        super().__init__(f"No reply stored for request_id {request_id} after {retry_count} reads {delay}s apart")
        self.request_id = request_id
        self.retry_count = retry_count
        self.delay = delay


class RestHandler(AgentRESTRequestHandler):
    """Queue-aware REST handler; adds queue-based enqueue/poll chat routes when an input queue is configured."""

    # Poll route reuses the chat path (GET vs the enqueue POST).
    CHAT_POLL_PATH = AgentRESTRequestHandler.CHAT_PATH

    def __init__(self, logger_name: str = "ak.pipeline.rest_handler"):
        super().__init__()
        # Override base logger with the component-specific one.
        self._log = logging.getLogger(logger_name)
        self._config = AKConfig.get()
        self._transport: QueueTransport | None = None
        self._response_store: ResponseStore | None = None

    def get_response_store(self) -> ResponseStore:
        """The response store used to await/poll responses.

        Defaults to the configured store (``ResponseStoreFactory``, which owns the pipeline's
        resolution defaults); subclasses may override to inject a specific store.
        """
        if self._response_store is None:
            self._response_store = ResponseStoreFactory.create()
        return self._response_store

    def get_transport(self) -> QueueTransport:
        """The queue transport used to enqueue requests.

        Defaults to the configured transport (``execution.queues``): callers name the logical
        queue and configuration resolves the backend and physical queue. Subclasses may override
        to inject a specific transport.
        """
        if self._transport is None:
            self._transport = QueueTransportFactory.create()
        return self._transport

    def _enqueue_request(self, body: BaseRunRequest, request_id: str) -> dict[str, Any]:
        """Send a chat request to the input queue through the shared producer seam.

        Stays a method so ``get_transport()`` remains the transport injection point subclasses
        (and tests) rely on; the envelope itself is built by RequestProducer (spec #524 §3).
        """
        return RequestProducer(self.get_transport()).enqueue(body, request_id)

    def _is_queue_mode(self) -> bool:
        """True when an input queue is configured (enqueue mode); False for direct mode."""
        return self._config.execution.queues.input.url is not None

    def _effective_mode(self) -> ExecutionMode | None:
        """The execution mode governing the chat routes. Subclasses may map unset to a default."""
        return self._config.execution.mode

    def _response_retry_config(self) -> tuple[int, float]:
        """The (retry_count, delay) budget for awaiting a queued response."""
        response_store_config = self._config.execution.response_store
        if response_store_config is None:
            return _DEFAULT_RESPONSE_RETRY
        return response_store_config.retry_count, response_store_config.delay

    async def _await_response_record(self, request_id: str):
        """Wait for the response record for ``request_id`` and return it (or None on timeout).

        The first read happens straight away, and each read deletes the record it returns. Polls
        full records (``get_record``) rather than bodies (``get_message``) on every store, so the
        stored status_code reaches the caller on shared stores too.
        """
        store = self.get_response_store()
        retry_count, delay = self._response_retry_config()
        for attempt in range(retry_count):
            record = await asyncio.to_thread(store.get_record, request_id, True)
            if record is not None:
                return record
            if attempt < retry_count - 1:
                await asyncio.sleep(delay)
        return None

    async def request(self, body: BaseRunRequest, protocol: str) -> QueuedReply:
        """Enqueue one chat request tagged with ``protocol`` and wait for its whole reply (#780).

        The path A2A and MCP share with the REST chat route, minus everything HTTP: it raises no
        ``HTTPException`` and always waits, whatever ``execution.mode`` is. The ``protocol``
        attribute tells the runners and the Response Handler to deliver one whole reply to the
        store in every mode. A reply with an error status is returned, not raised: the caller
        checks ``is_error``.

        A request for an agent its caller cannot have is not sent (#603): the reply is the one the
        runner would have stored, with its status and body, built here (see ``_availability_refusal``).

        :param body: The chat request; ``session_id`` and ``prompt`` are required. Its ``principal`` is the
            caller's to establish (the executors authenticate their own protocol): this path never reads
            one from a client and never overwrites one, so an unset principal runs anonymous. Its
            ``surface`` is the executor's to name, and is the one the agent must be served on.
        :param protocol: The surface's name, stamped as the ``protocol`` attribute.
        :return: The stored reply, or the refusal the runner would have answered with.
        :raises ValueError: If ``session_id``, ``prompt`` or ``protocol`` is empty; nothing is sent.
        :raises ReplyTimeoutError: If the budget runs out before the reply is stored.
        """
        from ..identity.credential.manager import CredentialManager

        # Until the message is on the queue no runner owns the request's credential, so a refusal releases it (#603).
        async with CredentialManager.released_on_error(body.principal):
            self._validate_protocol_request(body, protocol)
            request_id = str(uuid.uuid4())
            refusal = await self._availability_refusal(body)
            if refusal is not None:
                status_code, error = refusal
                self._log.warning(
                    f"Request refused: protocol={protocol}, session_id={body.session_id}, request_id={request_id}, agent={body.agent}: {error}"
                )
                await CredentialManager.release_unclaimed(body.principal)
                return QueuedReply(request_id=request_id, status_code=status_code, body={"error": error, "session_id": body.session_id})
            self._log.info(f"Request enqueued: protocol={protocol}, session_id={body.session_id}, request_id={request_id}, agent={body.agent}")
            # Offload the sync send so it doesn't block the event loop.
            await asyncio.to_thread(RequestProducer(self.get_transport()).enqueue, body, request_id, {ATTR_PROTOCOL: protocol})

        record = await self._await_response_record(request_id)
        if record is None:
            raise ReplyTimeoutError(request_id, *self._response_retry_config())
        reply = QueuedReply.from_record(record)
        self._log.info(f"Reply received: protocol={protocol}, request_id={request_id}, status_code={reply.status_code}")
        return reply

    @staticmethod
    def _validate_protocol_request(body: BaseRunRequest, protocol: str) -> None:
        """Refuse a request the runner could only reject, before anything is sent.

        The session and prompt messages match ``ChatService._validate`` word for word.

        :raises ValueError: If ``session_id``, ``prompt`` or ``protocol`` is empty.
        """
        if not body.session_id:
            raise ValueError("No session_id is provided in the request")
        if not body.prompt:
            raise ValueError("No prompt provided in the request")
        if not protocol:
            raise ValueError("protocol is required")

    async def _availability_refusal(self, body: BaseRunRequest) -> tuple[int, str] | None:
        """Decide, before anything is enqueued, whether the request names an agent its caller cannot have.

        The question the process that runs the agent asks on arrival (``AgentService.ensure_agent_available``),
        asked here of the registry this process reads, with the request's principal and surface: an
        agent the registry does not know, one kept off the surface, and with an ``authorization``
        block one the caller may not see are the unknown agent's 404, and one it may see and holds
        no level on is a 403. The answer is the status and message the runner would have sent back,
        so a refusal costs no queue trip, and what this process's own registry says about
        ``surfaces`` (a ``registry.agents`` overlay set only here) holds for a queued request. The
        runner asks again when the request runs.

        Two requests are left to the runner. One naming no agent: the default is the runner's to
        pick, and listing the registry here to second-guess it would cost a store read per request.
        And one naming an agent while this process's registry knows no agent at all: a process that
        neither loads the agent modules nor shares a registry has nothing to judge a name by.

        :param body: The chat request, with the principal and surface its entry point assigned.
        :return: The status and message of the refusal, or None when the request may be enqueued.
        """
        if not body.agent:
            return None
        try:
            # Off the event loop: for an agent another process hosts this reads the registry's store.
            await asyncio.to_thread(AgentService.ensure_agent_available, body.agent, body.principal, surface=body.surface)
        except PermissionError as e:
            return 403, str(e)
        except AgentNotFoundError as e:
            if await asyncio.to_thread(Runtime.current().registry.is_empty):
                return None
            return 404, str(e)
        return None

    async def _reject_unavailable(self, body: BaseRunRequest) -> None:
        """Refuse a request for an agent its caller cannot have, in the shape the runner's refusal arrives in.

        :param body: The chat request, with the principal and surface its entry point assigned.
        :raises HTTPException: 404 or 403 with ``{"error": ..., "session_id": ...}``, the detail a
            queued refusal carries (``_build_sync_response``) and the direct chat route answers with.
        """
        refusal = await self._availability_refusal(body)
        if refusal is not None:
            status_code, error = refusal
            self._log.warning(f"Refused before the queue: {error}")
            raise HTTPException(status_code=status_code, detail={"error": error, "session_id": body.session_id})

    def _build_sync_response(self, record: Any) -> Any:
        """Map a stored response record to the HTTP response, honoring its stored status.

        Keeps the direct-mode contract on every queue-backed REST surface: an error status
        raises (as ``ResponseBuilder`` does in rest_api_mode) instead of returning HTTP 200 with
        an error body, and a 2xx-non-200 status (the 202 of a deferred chat) is preserved rather
        than collapsing to 200. A record without a status_code defaults to 200, so records
        written before the status was forwarded keep their behavior.

        The 2xx-non-200 body is written with ``json.dumps`` into a plain ``Response`` rather than
        handed to ``JSONResponse``, whose encoder rejects values FastAPI's own return path accepts.
        Without that the same payload would succeed on direct REST and fail here, which is the
        per-surface divergence this work exists to remove. The ``json.dumps`` is safe because the
        record came off the wire as text; see ``ResponseBuilder.build_response``.
        """
        if not isinstance(record, dict) or "body" not in record:
            return record

        status_code = int(record.get("status_code") or 200)
        body = record["body"]
        if status_code >= 400:
            raise HTTPException(status_code=status_code, detail=body)
        if 200 < status_code < 400:
            return Response(content=json.dumps(body), media_type="application/json", status_code=status_code)
        return body

    async def enqueue_and_wait(self, body: ChatRunRequest, request: Request):
        """Enqueue request; REST_SYNC waits for the response, REST_ASYNC returns request_id immediately."""
        # The surface decides who is calling: a principal the client put in the body is overwritten
        # with the one the identity dependency RESTAPI installs put on the request (the anonymous
        # principal without an identity block). The default covers a router mounted on a bare app.
        body.principal = getattr(request.state, "principal", None)
        # The surface rides the queued body, so the process that runs the agent serves only the agents on `rest`.
        body.surface = "rest"
        return await self._enqueue_and_wait(body, self._receive_request())

    def _receive_request(self) -> str:
        """Give a new chat request its id and trace that its handler started, before any validation or I/O runs for it.

        Not traced: the identity dependency (auth) and FastAPI's body parsing run before the route method does.

        :return: The request id, unique and distinct from the session id.
        """
        request_id = str(uuid.uuid4())
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.REQUEST_HANDLER_START, request_id)
        return request_id

    async def _enqueue_and_wait(self, body: BaseRunRequest, request_id: str, admitted: bool = False) -> Any:
        """Validate, enqueue and answer one chat request whose principal and surface are assigned.

        :param body: The chat request.
        :param request_id: The id ``_receive_request`` gave the request.
        :param admitted: True when the caller has already asked whether the agent is available to the
            request's principal (``RequestHandler.run_chat`` asks before it saves any file), so the
            registry is read once for a request.
        :return: The reply (REST_SYNC) or the acknowledgement carrying the request id (REST_ASYNC).
        :raises HTTPException: For a request this route refuses, a wait that timed out, or a failed run.
        """
        from ..identity.credential.manager import CredentialManager

        try:
            # Until the message is on the queue no runner owns the request's credential, so a refusal or a failed
            # send releases it; after that the runner does, even when the wait below times out (#603).
            async with CredentialManager.released_on_error(body.principal):
                if not body.session_id:
                    raise HTTPException(status_code=400, detail="session_id is required")
                if not body.prompt and body.resume is None:
                    raise HTTPException(status_code=400, detail="prompt is required")
                try:
                    # What the runner's ChatService would refuse on arrival is refused here, before the queue.
                    ChatService.reject_unprocessable(body)
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
                if not admitted:
                    await self._reject_unavailable(body)

                self._log.info(
                    f"Request start: session_id={body.session_id}, request_id={request_id}, agent={body.agent}, prompt={(body.prompt or '')[:50]}"
                )

                self._log.log(TRACE, "[%s] request_id=%s", TraceStage.INPUT_ENQUEUED, request_id)
                # Offload the sync send so it doesn't block the event loop.
                queue_result = await asyncio.to_thread(self._enqueue_request, body, request_id)

            self._log.info(f"Enqueued: MessageId={queue_result.get('MessageId')}, request_id={request_id}")

            mode = self._effective_mode()
            if mode == ExecutionMode.REST_SYNC:
                # Wait for the response in the response store.
                self._log.log(TRACE, "[%s] request_id=%s", TraceStage.RESPONSE_POLL_START, request_id)
                self._log.info(f"Waiting: polling response store for request_id={request_id}")

                response = await self._await_response_record(request_id)

                if not response:
                    raise HTTPException(
                        status_code=504,
                        detail={
                            "error": f"No response received for request_id: {request_id}",
                            "session_id": body.session_id,
                            "request_id": request_id,
                        },
                    )

                self._log.log(TRACE, "[%s] request_id=%s", TraceStage.RESPONSE_FOUND, request_id)
                self._log.info(f"Response found: request_id={request_id}, response_keys={list(response.keys())}")

                return self._build_sync_response(response)

            elif mode == ExecutionMode.REST_ASYNC:
                # Return request_id for later polling.
                return {"status": "ACCEPTED", "request_id": request_id, "session_id": body.session_id}

            else:
                raise HTTPException(status_code=500, detail=f"Unsupported execution mode: {mode}")

        except HTTPException:
            raise
        except Exception as e:
            self._log.error(f"Error processing request: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail={"error": str(e), "session_id": body.session_id if body else None})

    async def poll_response(self, request_id: str | None = None, session_id: str | None = None):
        """
        Poll for response (REST_ASYNC mode only).

        :param request_id: Specific request to poll for (query parameter)
        :param session_id: Optional session identifier (query parameter, used for logging/errors)
        """
        try:
            if self._effective_mode() != ExecutionMode.REST_ASYNC:
                raise HTTPException(status_code=404, detail="GET endpoint only available in REST_ASYNC mode")

            if not request_id:
                raise HTTPException(status_code=400, detail={"error": "request_id is required", "session_id": session_id})

            self._log.info(f"Polling for response: request_id={request_id}, session_id={session_id}")

            response = await self._await_response_record(request_id)

            if not response:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "error": "NOT_FOUND",
                        "message": f"No response message found for request_id '{request_id}'. The message may be unavailable. Please try again.",
                        "request_id": request_id,
                        "session_id": session_id,
                    },
                )

            return self._build_sync_response(response)

        except HTTPException:
            raise
        except Exception as e:
            self._log.error(f"Error polling response: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail={"error": str(e), "session_id": session_id})

    def get_router(self) -> APIRouter:
        """Return the APIRouter: inherited direct-mode routes, or agents plus queue-based chat routes in queue mode."""
        if not self._is_queue_mode():
            return super().get_router()

        self._validate_access()
        router = APIRouter()
        router.add_api_route(self.AGENTS_PATH, self.list_agents, methods=["GET"])
        router.add_api_route(self.CHAT_PATH, self.enqueue_and_wait, methods=["POST"])
        router.add_api_route(self.CHAT_POLL_PATH, self.poll_response, methods=["GET"])
        return router


class RequestHandler(RestHandler):
    """Pipeline REST surface (spec #495 §8): enqueues to the configured transport and serves
    the poll/SSE routes. Always queue mode; the transport decides the topology.

    ``requires_pipeline``, for the same reason the messaging webhook host declares it: this is a
    queue producer, so on a bare ``RESTAPI.run([...])`` app it would enqueue into a queue no
    runner drains while the caller still waits out its response-store budget. Mount it (and its
    subclasses) through ``IOHandler.run``, which starts the runner behind it.
    """

    requires_pipeline = True

    # Attachment values that carry no bytes of their own: the adapter fetches them, so they cross any broker.
    _LINK_PREFIXES = ("http://", "https://", "s3://")
    _MULTIMODAL_OFF_ERROR = (
        "This request carries file bytes, but multimodal support is disabled. On a queue transport files are saved to "
        "the attachment store first: set multimodal.enabled: true with storage_type redis or dynamodb."
    )

    def __init__(self):
        super().__init__(logger_name="ak.pipeline.request_handler")
        self._transport_type = QueueTransportFactory.resolve_type()
        self._warn_if_store_is_unshared()

    def _unshared_store_message(self) -> str:
        return (
            f"multimodal.storage_type '{self._config.multimodal.storage_type}' keeps files in the process that saved them, "
            f"but on the '{self._transport_type}' transport the agent runs in another one. Use redis or dynamodb to send files."
        )

    def _warn_if_store_is_unshared(self) -> None:
        """Warn at startup, rather than fail, when file uploads on this broker would be refused.

        Text-only chats work with any store, and deployments serve them today, so a store the
        runner cannot read refuses only file-bearing requests (``_reject_unqueueable_attachments``).
        """
        if self._transport_type == "in_memory" or not self._config.multimodal.enabled:
            return
        try:
            if AttachmentStorageManager.store_is_shared():
                return
            message = self._unshared_store_message()
        except (AKConfigError, ImportError) as e:  # ImportError: the store's driver extra is missing
            message = str(e)
        self._log.warning(f"File uploads will be refused: {message}")

    def _is_queue_mode(self) -> bool:
        return True

    def _effective_mode(self) -> ExecutionMode:
        # Unset mode runs as REST_SYNC through the pipeline (spec §12 change 5).
        return self._config.execution.mode or ExecutionMode.REST_SYNC

    # -- routes ----------------------------------------------------------------------------

    def get_router(self) -> APIRouter:
        self._validate_access()
        router = APIRouter()
        router.add_api_route(self.AGENTS_PATH, self.list_agents, methods=["GET"])
        router.add_api_route(self.CHAT_PATH, self.run_chat, methods=["POST"])
        router.add_api_route(self.CHAT_POLL_PATH, self.poll_response, methods=["GET"])
        # Served on every transport: on a broker, run_chat saves the uploads and queues only their ids (#871).
        router.add_api_route(self.CHAT_MULTIPART_PATH, self.run_multipart_chat, methods=["POST"])
        return router

    async def run_chat(self, body: ChatRunRequest, request: Request):
        """POST /api/v1/chat: enqueue; SSE stream for rest_sync + delta, JSON otherwise."""
        # The surface assigns the principal and names itself; a client value is overwritten (see enqueue_and_wait).
        body.principal = getattr(request.state, "principal", None)
        request_id = self._receive_request()
        body.surface = "rest"
        from ..identity.credential.manager import CredentialManager

        # A refusal here answers a request no runner will see, so it releases the credential (#603).
        async with CredentialManager.released_on_error(body.principal):
            # Direct-mode parity: same validation messages and error shape as ChatService._validate
            # (ValueError -> HTTPException(400, detail={"error": ...})).
            if not body.session_id:
                raise HTTPException(status_code=400, detail={"error": "No session_id is provided in the request"})
            if not body.prompt and body.resume is None:
                raise HTTPException(status_code=400, detail={"error": "No prompt provided in the request", "session_id": body.session_id})
            self._reject_unprocessable(body)
            self._reject_unroutable(body)
            self._reject_unqueueable_attachments(body)
            # The last refusal, and the first that may read a store: after it files are saved and the request is enqueued.
            await self._reject_unavailable(body)
            await self._offload_attachments(body)
        if self._config.execution.is_sse:
            return await self._run_chat_stream(body, request_id)
        return await self._enqueue_and_wait(body, request_id, admitted=True)

    def _reject_unqueueable_attachments(self, body: BaseRunRequest) -> None:
        """Refuse files that cannot cross a broker, before anything is saved, recorded or enqueued.

        On a broker transport file bytes are saved to the attachment store at the edge and only
        their ids ride the queue (spec #871), so a request whose bytes cannot be saved where the
        runner reads them is refused here. Links and plain-text ``data:`` URIs carry no stored
        bytes and pass. The ``in_memory``
        transport keeps bytes in-process and is never checked. No I/O.

        :param body: The chat request.
        :raises HTTPException: 400 naming the problem, with the session id.
        """
        if self._transport_type == "in_memory":
            return
        attachments = [(f.name, f.file_data) for f in body.files or []] + [(i.name, i.image_data) for i in body.images or []]
        payloads: list[tuple[str, str]] = []
        for name, data in attachments:
            scheme = data[:8].lower()
            if not data or scheme.startswith(self._LINK_PREFIXES):
                continue
            if scheme.startswith("data:"):
                header, _, data = data.partition(",")
                if not header.lower().endswith(";base64"):
                    continue  # plain-text data: URI: small text that travels inline like a link (offload records it as a url)
            payloads.append((name, data))
        if not payloads:
            return
        if not self._config.multimodal.enabled:
            self._reject_attachment(body, self._MULTIMODAL_OFF_ERROR)
        try:
            shared = AttachmentStorageManager.store_is_shared()
        except (AKConfigError, ImportError) as e:  # the refusal the startup warning promised
            self._reject_attachment(body, str(e))
        if not shared:
            self._reject_attachment(body, self._unshared_store_message())
        max_size = self._config.api.max_file_size
        for name, payload in payloads:
            # Decoded size without decoding: 3 bytes per 4 base64 characters, minus the padding.
            size = len(payload) * 3 // 4 - payload[-2:].count("=")
            if size > max_size:
                self._reject_attachment(body, f"File {name} exceeds maximum size ({size / (1024 * 1024):.2f} MB)")

    async def _offload_attachments(self, body: BaseRunRequest) -> None:
        """Save file bytes to the attachment store and rewrite the body to carry only their ids.

        Runs after ``_reject_unqueueable_attachments``, so on a broker every file left here is a link
        or base64 a shared store can hold. ``MultimodalPreHook`` resolves the ids in the runner. The
        rewrite is the one ``ThreadRequestHandler`` does, so a body it already rewrote has nothing
        left to save. A deferred request's task keeps only the prompt, so its files are dropped
        rather than saved or queued.

        :param body: The chat request, mutated in place into its queue-ready form.
        :raises HTTPException: 400 when building the requests or saving a file is refused
            (a missing mime type, a file over the store's item limit).
        """
        if self._transport_type == "in_memory" or not self._config.multimodal.enabled:
            return
        if not (body.files or body.images):
            return
        if body.schedule is not None:
            body.files = None
            body.images = None
            return
        try:
            requests = await RequestBuilder.from_base_request_async(body)
            # Saving waits on the store, so it runs off the event loop as the enqueue does.
            requests, _ = await asyncio.to_thread(
                AttachmentStorageManager.offload,
                body.session_id,
                requests,
                attachments_disabled_error=self._MULTIMODAL_OFF_ERROR,
                session_cache_error=self._unshared_store_message(),
                # Unlike a thread, nothing here needs old files kept; the headroom keeps this request's own.
                max_attachments=self._config.multimodal.max_attachments + len(requests),
            )
        except ValueError as e:
            self._reject_attachment(body, str(e))
        body.requests = requests
        body.files = None
        body.images = None

    @staticmethod
    def _reject_attachment(body: BaseRunRequest, message: str) -> NoReturn:
        raise HTTPException(status_code=400, detail={"error": message, "session_id": body.session_id})

    @staticmethod
    def _reject_unprocessable(body: BaseRunRequest) -> None:
        """Run the service's first guard at the edge, in the direct-mode error shape.

        A request the runner's ChatService would refuse on arrival (a ``user_id`` extra, a schedule
        beside a resume) is refused before it is recorded or enqueued, so the refusal costs no
        queue trip and leaves no thread write behind.

        :param body: The chat request.
        :raises HTTPException: 400 with the service's message.
        """
        try:
            ChatService.reject_unprocessable(body)
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"error": str(e), "session_id": body.session_id})

    def _reject_unroutable(self, body: BaseRunRequest) -> None:
        """Reject a request this topology cannot answer on this route, before anything is written.

        Both rejections are about where the reply comes out, not about the request, so they run
        ahead of every side effect: ``ThreadPipelineRequestHandler`` opens the thread and appends
        the user message in its own ``run_chat``, and a 400 raised after that would leave a
        phantom turn no reply ever answers. Subclasses that write before delegating call this
        first.

        :param body: The chat request; only its session_id reaches the error detail.
        :raises HTTPException: 400 when the mode cannot serve this route.
        """
        mode = self._effective_mode()
        if mode == ExecutionMode.REALTIME:
            # Realtime replies are delivered to the stateful edge (e.g. the LiveKit edge) that
            # sent the request; a REST caller has no edge, so its reply could never reach it.
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "REALTIME mode delivers responses through the realtime edge: this route is not available",
                    "session_id": body.session_id,
                },
            )
        if self._config.execution.is_websocket:
            raise HTTPException(
                status_code=400,
                detail={"error": "ASYNC mode delivers responses over the WebSocket route: connect to /ws instead", "session_id": body.session_id},
            )
        if self._config.execution.is_sse and not self._store_can_serve_sse():
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "SSE (execution.mode rest_sync with message_type delta) needs a response store that can stream "
                    "chunks and is shared with the response handler; this topology's store cannot",
                    "session_id": body.session_id,
                },
            )

    def _store_can_serve_sse(self) -> bool:
        """Whether the configured response store can carry this route's chunks back to the caller.

        Two predicates, because chunk streaming and cross-process visibility are different facts
        and SSE on a broker needs both: ``InMemoryResponseStore`` streams chunks but holds them in
        class-level state, so the edge and the Response Handler would hold separate copies.

        :return: True when the store can stream chunks and the runner's writes are readable here.
        """
        store = self.get_response_store()
        if not store.supports_chunk_streaming():
            return False
        return store.shared or QueueTransportFactory.resolve_type() == "in_memory"

    async def _run_chat_stream(self, body: BaseRunRequest, request_id: str) -> StreamingResponse:
        """Enqueue and serve the chunks over SSE; _reject_unroutable has vouched for the store."""
        from ..identity.credential.manager import CredentialManager

        self._log.info(f"Stream request: session_id={body.session_id}, request_id={request_id}")
        self._log.log(TRACE, "[%s] request_id=%s", TraceStage.INPUT_ENQUEUED, request_id)
        async with CredentialManager.released_on_error(body.principal):
            await asyncio.to_thread(self._enqueue_request, body, request_id)
        return StreamingResponse(self._sse_stream(request_id, body.session_id), media_type="text/event-stream")

    async def _sse_stream(self, request_id: str, session_id: str | None) -> AsyncGenerator[str, None]:
        store = self.get_response_store()  # chunk-streaming capable: checked by _reject_unroutable
        chunk_iterator = store.stream(request_id)
        try:
            while True:
                chunk = await asyncio.to_thread(next, chunk_iterator, None)
                if chunk is None:
                    return
                yield f"data: {json.dumps(chunk)}\n\n"
        except TimeoutError:
            # Fixed text rather than str(e) (CodeQL py/stack-trace-exposure): the in-memory store's
            # timeout names only the request_id and the wait budget, but a shared store's driver can
            # raise TimeoutError carrying internal detail (endpoint, driver state). The exception
            # itself only goes to the log.
            self._log.warning(f"SSE stream timed out for request_id={request_id}", exc_info=True)
            error_chunk = {"error": "Stream timed out", "done": True, "session_id": session_id}
            yield f"data: {json.dumps(error_chunk)}\n\n"
        except Exception:
            # Never surface internal exception details to the client; the traceback goes to the log.
            self._log.exception(f"SSE stream delivery failed for request_id={request_id}")
            error_chunk = {"error": "Stream delivery failed", "done": True, "session_id": session_id}
            yield f"data: {json.dumps(error_chunk)}\n\n"
        finally:
            # Deterministically release the per-request chunk state, including when the client
            # disconnects mid-stream. Offloaded because close_stream blocks on a redis-like store
            # (two to four round trips, seconds on a reconnect) and this runs on the event loop;
            # the await still completes under task cancellation. A plain chunk_iterator.close()
            # would raise "generator already executing" whenever the generator is mid-fetch in the
            # worker thread (its sentinel unblocks that fetch and the generator returns on its own).
            if store.supports_chunk_streaming():
                await asyncio.to_thread(store.close_stream, request_id)

    async def run_multipart_chat(
        self,
        request: Request,
        prompt: str = Form(...),
        agent: str | None = Form(None),
        session_id: str | None = Form(None),
        group_id: str | None = Form(None),
        thread_name: str | None = Form(None),
        request_id: str | None = Form(None),
        files: list[UploadFile] | None = File(None),
        images: list[UploadFile] | None = File(None),
    ):
        """POST /api/v1/chat-multipart: uploads become base64 FileData/ImageData and flow as JSON."""
        try:
            await self._reject_user_id_form(request)
            file_data = [
                FileData(file_data=await self._read_upload(upload), name=upload.filename or "unknown", mime_type=upload.content_type)
                for upload in files or []
            ]
            image_data = []
            for upload in images or []:
                if upload.content_type and not upload.content_type.startswith("image/"):
                    raise ValueError(f"Invalid image type: {upload.content_type}")
                image_data.append(
                    ImageData(image_data=await self._read_upload(upload), name=upload.filename or "unknown", mime_type=upload.content_type)
                )
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"error": str(e), "session_id": session_id})

        body = BaseRunRequest(
            prompt=prompt,
            agent=agent,
            session_id=session_id,
            group_id=group_id,
            thread_name=thread_name,
            request_id=request_id,
            files=file_data or None,
            images=image_data or None,
        )
        return await self.run_chat(body, request)

    async def _read_upload(self, upload: UploadFile) -> str:
        content = await upload.read()
        if len(content) > self._config.api.max_file_size:
            raise ValueError(f"File {upload.filename} exceeds maximum size ({len(content) / (1024 * 1024):.2f} MB)")
        return base64.b64encode(content).decode("utf-8")
