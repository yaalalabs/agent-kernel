import asyncio
import base64
import json
import uuid
from collections.abc import AsyncGenerator
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from ..api.handler import RESTRequestHandler
from ..core.chat_service import ChatService, RequestBuilder
from ..core.logger import TRACE, TraceStage
from ..core.model import USER_ID_NOT_A_FIELD, BaseRunRequest, ChatRunRequest, ExecutionMode, FileData, ImageData, Principal
from ..core.multimodal.storage import AttachmentStorageManager
from ..core.registry import AgentDescriptorPage
from ..core.runtime import Runtime
from ..core.util.factory import AKConfigError
from ..core.util.pagination import decode_cursor
from .client import PipelineClient
from .transport.base import QueueTransportFactory


class RequestHandler(PipelineClient, RESTRequestHandler):
    """The REST chat surface (spec #495 §8): enqueues each chat request to the configured transport
    and serves the reply, the poll route and SSE. The transport decides the topology.

    Endpoints:
    - GET /api/v1/agents: the agent catalog
    - POST /api/v1/chat: enqueue a chat request (SSE when execution.message_type is delta, otherwise JSON)
    - GET /api/v1/chat: poll for a reply (REST_ASYNC)
    - POST /api/v1/chat-multipart: the same chat request as multipart form data with file/image uploads

    A queue producer: ``RESTGateway.run`` mounts it and starts the agent runner behind it on the
    ``in_memory`` transport.
    """

    # Endpoint paths, shared with subclasses so route paths stay consistent.
    AGENTS_PATH = "/api/v1/agents"
    CHAT_PATH = "/api/v1/chat"
    CHAT_MULTIPART_PATH = "/api/v1/chat-multipart"
    # Poll route reuses the chat path (GET vs the enqueue POST).
    CHAT_POLL_PATH = CHAT_PATH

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

    def _effective_mode(self) -> ExecutionMode:
        # Unset mode runs as REST_SYNC through the pipeline (spec §12 change 5).
        return self._config.execution.mode or ExecutionMode.REST_SYNC

    async def _reject_unavailable(self, body: BaseRunRequest) -> None:
        """Refuse a request for an agent its caller cannot have, in the shape the runner's refusal arrives in.

        :param body: The chat request, with the principal and surface its entry point assigned.
        :raises HTTPException: 404 or 403 with ``{"error": ..., "session_id": ...}``, the detail a
            queued refusal carries (``_build_sync_response``).
        """
        refusal = await self._availability_refusal(body)
        if refusal is not None:
            status_code, error = refusal
            self._log.warning(f"Refused before the queue: {error}")
            raise HTTPException(status_code=status_code, detail={"error": error, "session_id": body.session_id})

    def _build_sync_response(self, record: Any) -> Any:
        """Map a stored response record to the HTTP response, honoring its stored status.

        An error status raises instead of returning HTTP 200 with an error body, and a
        2xx-non-200 status (the 202 of a deferred chat) is preserved rather than collapsing
        to 200. A record without a status_code defaults to 200, so records
        written before the status was forwarded keep their behavior.

        The 2xx-non-200 body is written with ``json.dumps`` into a plain ``Response`` rather than
        handed to ``JSONResponse``, whose encoder rejects values FastAPI's own return path accepts.
        Without that a payload FastAPI's return path accepts would fail here on a 202. The
        ``json.dumps`` is safe because the record came off the wire as text; see
        ``ResponseBuilder.build_response``.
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

    # -- routes ----------------------------------------------------------------------------

    def list_agents(
        self, request: Request, cursor: str | None = None, limit: int | None = None, tags: Annotated[list[str] | None, Query()] = None
    ) -> dict[str, Any]:
        """
        The agent catalog: one page of the descriptors of the agents exposed on the REST surface, ordered by id.
        Served from the registry, so it lists agents this process does not host. An entry is the agent's
        descriptor without its `identity`, which is the agent's own and not a caller's to read.

        With an `authorization` block the catalog is the caller's own: the agents its principal holds a level
        on or whose visibility admits it, each entry's `tools` the ones it is offered and its `skills`
        narrowed with them. An agent the caller may not see is left out before the page is cut, so a page is
        never short because of it. Without the block every agent on the surface is listed whole.
        :param request: The incoming request; the identity dependency put the caller's principal on it.
        :param cursor: The `next_cursor` of the page before; omitted for the first page.
        :param limit: The page size, clamped to the shared maximum.
        :param tags: Keep only the agents carrying every one of these tags (repeat the parameter for several).
        :return: `{"agents": [<catalog entry>, ...], "next_cursor": <cursor or null>}`.
        :raises HTTPException: 400 for a malformed cursor.
        """
        try:
            # Before the registry is read: a malformed cursor is the caller's 400 whatever the store answers.
            decode_cursor(cursor)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        gate = Runtime.access_gate()
        # A router mounted on a bare app has no principal on the request: the caller is nobody.
        principal = getattr(request.state, "principal", None) or Principal.anonymous()
        known = Runtime.current().registry.descriptors() if gate is None else gate.visible_agents(principal)
        page = AgentDescriptorPage.of([descriptor for descriptor in known if descriptor.exposed_on("rest")], cursor=cursor, limit=limit, tags=tags)
        if gate is not None:
            # Only what the page shows: narrowing asks the authorizer about each agent's tools.
            page = page.model_copy(update={"agents": gate.narrow(principal, page.agents)})
        return page.catalog()

    @staticmethod
    async def _reject_user_id_form(request: Request) -> None:
        """Refuse a multipart form carrying ``user_id``, as a JSON body carrying it is refused.

        FastAPI drops a form field the route does not declare, so without reading the raw form a
        client sending the old field would get a 200 and silently act as nobody. The form is
        already parsed and cached on the request, so this costs no second read.

        :param request: The incoming request.
        :raises ValueError: If the form carries ``user_id``.
        """
        if "user_id" in await request.form():
            raise ValueError(USER_ID_NOT_A_FIELD)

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
        # The surface decides who is calling: a principal the client put in the body is overwritten with the one the
        # identity dependency put on the request (the anonymous principal without an identity block).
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
        """Run the service's first guard at the edge, in the service's error shape.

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
            files=file_data or None,
            images=image_data or None,
        )
        return await self.run_chat(body, request)

    async def _read_upload(self, upload: UploadFile) -> str:
        content = await upload.read()
        if len(content) > self._config.api.max_file_size:
            raise ValueError(f"File {upload.filename} exceeds maximum size ({len(content) / (1024 * 1024):.2f} MB)")
        return base64.b64encode(content).decode("utf-8")
