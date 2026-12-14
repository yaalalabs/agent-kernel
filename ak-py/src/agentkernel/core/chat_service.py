import base64
import contextlib
import json
import logging
from collections.abc import AsyncGenerator, Generator, Iterator
from typing import Any, ClassVar

from .config import AKConfig
from .model import (
    USER_ID_NOT_A_FIELD,
    AgentPausedReplyAny,
    AgentReply,
    AgentReplyAny,
    AgentReplyImage,
    AgentReplyText,
    AgentRequest,
    AgentRequestAny,
    AgentRequestFile,
    AgentRequestImage,
    AgentRequestText,
    AgentResumeRequestAny,
    AgentSurface,
    BaseChatRequest,
    BaseRunRequest,
    Principal,
    StreamChunk,
)
from .registry import AgentNotFoundError
from .service import AgentService
from .util.async_bridge import iterate_async_sync, run_async_sync
from .util.error_util import ErrorUtil, GatewayError
from .util.payload import PayloadCodec


class RequestBuilder:
    """Constructs AgentRequest object lists from various input sources."""

    _log = logging.getLogger("ak.chatservice.requestbuilder")

    @staticmethod
    def _max_file_size() -> int:
        # Read on demand: importing agentkernel must not load AKConfig
        return AKConfig.get().api.max_file_size

    @staticmethod
    def from_base_request_sync(req: BaseRunRequest) -> list[Any]:
        """Build agent request list from BaseRunRequest synchronously.

        :param req: Base run request containing prompt, images, files, and additional context
        :return: List of AgentRequest objects for processing
        """
        requests = [AgentRequestText(prompt=req.prompt)] if req.prompt else []
        RequestBuilder._add_images(requests, req.images)
        RequestBuilder._add_files(requests, req.files)
        RequestBuilder._add_resume(requests, req)
        RequestBuilder._attach_additional_context(req, requests)
        return requests

    @staticmethod
    async def from_base_request_async(req: BaseChatRequest) -> list[Any]:
        """Build agent request list from a BaseChatRequest asynchronously.

        :param req: Base chat request (may be a BaseRunRequest with FileData/ImageData
                    or a multipart/upload-style request defined elsewhere)
        :return: List of AgentRequest objects for processing
        """
        requests = [AgentRequestText(prompt=req.prompt)] if req.prompt else []

        # If this is a BaseRunRequest, it contains FileData/ImageData objects
        # (base64 or URLs) — handle them synchronously. Otherwise, assume
        # multipart/upload-style objects and attempt to process them
        # via the async multipart handlers.
        if isinstance(req, BaseRunRequest):
            RequestBuilder._add_images(requests, req.images)
            RequestBuilder._add_files(requests, req.files)
            RequestBuilder._add_resume(requests, req)
            RequestBuilder._attach_additional_context(req, requests)
        else:
            # For other subclasses (e.g., upload objects) try async multipart
            await RequestBuilder._add_multipart_files(requests, getattr(req, "files", None))
            await RequestBuilder._add_multipart_images(requests, getattr(req, "images", None))
            RequestBuilder._add_resume(requests, req)

        return requests

    @staticmethod
    def _add_images(requests: list[Any], images):
        """Add image requests to the request list.

        :param requests: List to append image requests to
        :param images: List of image objects with image_data, name, and mime_type
        :return: None
        """
        if not images:
            return
        for image in images:
            RequestBuilder._log.debug(f"Adding image: {image.name}")
            if not image.image_data.startswith(("http://", "https://", "data:", "s3://")) and not image.mime_type:
                raise ValueError("mime_type is missing for image input, either in the base64 or explicitly")
            requests.append(
                AgentRequestImage(
                    image_data=image.image_data,
                    name=image.name,
                    mime_type=image.mime_type,
                )
            )

    @staticmethod
    def _add_files(requests: list[Any], files):
        """Add file requests to the request list.

        :param requests: List to append file requests to
        :param files: List of file objects with file_data, name, and mime_type
        :return: None
        """
        if not files:
            return
        for file in files:
            RequestBuilder._log.debug(f"Adding file attachment: {file.name}")
            if not file.file_data.startswith(("http://", "https://", "data:", "s3://")) and not file.mime_type:
                raise ValueError("mime_type is missing for file input, either in the base64 or explicitly")
            requests.append(
                AgentRequestFile(
                    file_data=file.file_data,
                    name=file.name,
                    mime_type=file.mime_type,
                )
            )

    @staticmethod
    def _add_resume(requests: list[Any], req: BaseChatRequest) -> None:
        """Add the human's decisions when the request carries a resume block.

        Appended after any text and attachments, so a prompt sent alongside a decision stays first.

        :param requests: List to append the resume request to
        :param req: Chat request that may carry a resume block
        :return: None
        """
        if req.resume is None:
            return
        RequestBuilder._log.debug(f"Adding resume decisions: {[d.id for d in req.resume.decisions]}")
        requests.append(AgentResumeRequestAny(run_id=req.resume.run_id, decisions=req.resume.decisions))

    @staticmethod
    def _attach_additional_context(req: BaseRunRequest, requests: list[Any]):
        """Attach additional context fields from request as AgentRequestAny objects.

        :param req: Base run request containing additional context fields
        :param requests: List to append context requests to
        :return: None
        """
        known_fields = {
            "request_id",
            # Identity envelope: the principal the surface authenticated, read by the runtime and
            # the ownership checks, never shown to the agent as context.
            "principal",
            # Where the request entered: read by the availability check and the agent selection.
            "surface",
            "group_id",
            "thread_name",
            "prompt",
            "agent",
            "session_id",
            "images",
            "files",
            # Scheduling envelope: the schedule block is consumed before the agent runs, and the
            # trigger metadata describes the occurrence, not the user's request.
            "schedule",
            "scheduled_task_id",
            "scheduled_time",
            "requests",
            # Resume envelope: the decisions are consumed by the runner, never shown to the agent
            # as context.
            "resume",
            # AG-UI envelope: the client's per-run state/forwardedProps/context,
            # applied to the session by the runner. Not something the user asked the agent.
            "agui",
        }
        for key, value in req.model_dump().items():
            if key in known_fields:
                continue
            RequestBuilder._log.info(f"Adding additional context: {key}={value}")
            requests.append(AgentRequestAny(name=key, content=value))

    @staticmethod
    async def _add_multipart_files(requests: list[Any], files: list[Any] | None):
        """Process and add multipart uploaded files to request list.

        :param requests: List to append file requests to
        :param files: Optional list of uploaded file objects from multipart form
        :return: None
        """
        if not files:
            return
        for file in files:
            RequestBuilder._log.debug(f"Processing uploaded file: {file.filename}")
            content = await file.read()
            if len(content) > RequestBuilder._max_file_size():
                raise ValueError(f"File {file.filename} exceeds maximum size ({len(content) / (1024 * 1024):.2f} MB)")
            requests.append(
                AgentRequestFile(
                    file_data=base64.b64encode(content).decode("utf-8"),
                    name=file.filename or "unknown",
                    mime_type=file.content_type,
                )
            )

    @staticmethod
    async def _add_multipart_images(requests: list[Any], images: list[Any] | None):
        """Process and add multipart uploaded images to request list.

        :param requests: List to append image requests to
        :param images: Optional list of uploaded image objects from multipart form
        :return: None
        """
        if not images:
            return
        for image in images:
            RequestBuilder._log.debug(f"Processing uploaded image: {image.filename}")
            content = await image.read()
            if len(content) > RequestBuilder._max_file_size():
                raise ValueError(f"Image {image.filename} exceeds maximum size ({len(content) / (1024 * 1024):.2f} MB)")
            if image.content_type and not image.content_type.startswith("image/"):
                raise ValueError(f"Invalid image type: {image.content_type}")
            requests.append(
                AgentRequestImage(
                    image_data=base64.b64encode(content).decode("utf-8"),
                    name=image.filename or "unknown",
                    mime_type=image.content_type,
                )
            )


class AgentHandler:
    """Manages AgentService lifecycle: selection, validation, and execution."""

    _log = logging.getLogger("ak.chatservice.agenthandler")

    def __init__(self):
        """Initialize AgentHandler with no active service.

        :return: None
        """
        self.service: AgentService | None = None

    def initialize(self, session_id: str | None, agent: str | None, surface: AgentSurface | None = None, principal: Principal | None = None):
        """Initialize AgentService with session and agent selection.

        The availability rule is checked before selecting, so an unservable request fails
        without a session being created or loaded for it. This is where the agent runs, so it
        has to be hosted by this process: one a shared registry knows from another process
        could not be selected, and the request fails here rather than opening a stream that
        can only carry an error.

        A request that entered by an agent surface is served only the agents on it: one kept off
        that surface is refused as an agent this process does not host is, and an unnamed request
        defaults to the first agent that is on it.

        With an ``authorization`` block the access gate is asked for the request's principal here
        too, so a caller that may not have the agent is refused before a session is loaded.
        ``Runtime`` asks again when the run starts.

        :param session_id: Session identifier for the agent
        :param agent: Optional agent name/identifier to select
        :param surface: The surface the request entered by, or None for a request no surface governs
        :param principal: Who the request acts as, for the access gate; None is the anonymous principal
        :return: None
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept
            off its surface, or one its principal may not see
        :raises PermissionError: If the principal may see the agent and holds no level on it
        :raises ValueError: If the request names no agent and this process hosts none on its surface
            that the principal may see
        """
        self.service = AgentService()
        self.service.ensure_agent_available(agent, principal, hosted=True, surface=surface)
        self.service.select(session_id, agent, surface=surface)

    @staticmethod
    def _run_async_sync(coro) -> Any:
        """Run an async coroutine from sync code, handling event loop state.

        Kept as a method because callers (and their tests) reach the bridge through it; the
        loop handling itself is shared with the pipeline's synchronous consumers.

        :param coro: Coroutine to execute
        :return: Result of the coroutine
        """
        return run_async_sync(coro)

    @staticmethod
    def _iterate_async_sync(agen) -> Iterator[Any]:
        """Consume an async generator from sync code, handling event loop state.

        The streaming sibling of _run_async_sync, and a method for the same reason: callers
        (and their tests) reach the bridge through the handler.

        :param agen: Async generator to consume
        :return: Iterator over the generator's items
        """
        return iterate_async_sync(agen)

    def run_sync(self, requests: list[Any], principal: Principal | None = None, request_id: str | None = None) -> Any:
        """Run agent requests synchronously.

        :param requests: List of AgentRequest objects to process
        :param principal: The principal the surface authenticated, published for the run (see Runtime.run)
        :param request_id: The id of the request the run serves (see Runtime.run); None mints one
        :return: Agent execution result
        """
        return AgentHandler._run_async_sync(self.service.run_multi(requests=requests, principal=principal, request_id=request_id))

    async def run_async(self, requests: list[Any], principal: Principal | None = None, request_id: str | None = None) -> Any:
        """Run agent requests asynchronously.

        :param requests: List of AgentRequest objects to process
        :param principal: The principal the surface authenticated, published for the run (see Runtime.run)
        :param request_id: The id of the request the run serves (see Runtime.run); None mints one
        :return: Agent execution result
        """
        return await self.service.run_multi(requests=requests, principal=principal, request_id=request_id)

    def run_stream_sync(self, requests: list[Any], principal: Principal | None = None, request_id: str | None = None) -> Iterator[Any]:
        """Run agent streaming requests synchronously.

        Manages event loop lifecycle internally and hands over each chunk as the run produces
        it, so a sync consumer streams live instead of receiving the whole run at once.

        :param requests: List of AgentRequest objects to process
        :param principal: The principal the surface authenticated, published for the run (see Runtime.stream)
        :param request_id: The id of the request the run serves (see Runtime.stream); None mints one
        :return: Iterator of StreamChunk objects
        """
        return AgentHandler._iterate_async_sync(self.service.stream_multi(requests=requests, principal=principal, request_id=request_id))

    async def run_stream_async(
        self, requests: list[Any], principal: Principal | None = None, request_id: str | None = None
    ) -> AsyncGenerator[Any, None]:
        """Run agent streaming requests asynchronously.

        :param requests: List of AgentRequest objects to process
        :param principal: The principal the surface authenticated, published for the run (see Runtime.stream)
        :param request_id: The id of the request the run serves (see Runtime.stream); None mints one
        :return: AsyncGenerator yielding StreamChunk objects
        """
        async for chunk in self.service.stream_multi(requests=requests, principal=principal, request_id=request_id):
            yield chunk

    def get_response_session_id(self, session_id: str | None) -> str | None:
        """Get the session ID for the response.

        :param session_id: Original session ID from request
        :return: Response session ID from service or original if service unavailable
        """
        return self.service.get_response_session_id(session_id) if self.service else session_id


class ResponseBuilder:
    """Formats agent results and errors into response dicts."""

    @staticmethod
    def build_response(status_code: int, session_id: str | None, rest_api_mode: bool, result: Any = None, error: Exception | None = None):
        """Build response from agent result or error.

        A structured reply whose ``media_type`` is set puts its content in ``result`` as an object
        and names the format alongside it, so a client parses once instead of twice. Every other
        reply — text, image, and a structured reply with no media type — is serialised exactly as it
        was before that field existed, which is what makes ``result``'s ``str | dict | list`` shape
        unobservable to anyone who has not opted in. Only a post-hook sets a media type; no framework
        adapter does.

        A paused reply also carries `status: "PAUSED"`, `run_id`, `agent` and `interruptions` as
        top-level keys, so a client branches on the outcome without parsing `result`. `agent` is
        there because a resume has to name the agent that paused, and a request that named none was
        served by the default agent — without this the client cannot answer its own pause.

        **The dict this returns is JSON-safe, and that is a guarantee rather than a coincidence.**
        Every other value it holds is a `str` or a `model_dump(mode="json")`; the object form is
        the one way a payload reaches a client untouched, so that branch re-runs
        ``PayloadCodec.normalise`` to close the two bypasses the field validator cannot see
        (`model_copy` over `content`, and in-place mutation). The point is what it buys downstream:
        a deployment adapter can serialise this body with a bare ``json.dumps`` and be correct,
        instead of having to know that a codec exists.

        `normalise` rather than a lenient variant, deliberately. It raises on a `NaN`, which the
        lenient path would render as `null` — indistinguishable from a field the agent chose to
        omit, which is the whole reason Decision 8 refuses it at construction. Refusing it here too
        costs nothing a caller wants: the error names the key path and is reported, where `null`
        would ship wrong data quietly. Leniency belongs at a queue boundary, where a raise loses
        the message instead of reporting anything.

        :param status_code: HTTP status code
        :param session_id: Session identifier for the response
        :param rest_api_mode: If True, return dict only on success or raise HTTPException on error; if False, return tuple
        :param result: Agent execution result (mutually exclusive with error)
        :param error: Exception that occurred (mutually exclusive with result)
        :return: Response dict or (status_code, response_dict) tuple; raises HTTPException if error in rest_api_mode
        """
        response_dict: dict[str, Any]
        if error:
            response_dict = {"error": str(error)}
        elif isinstance(result, AgentReplyAny) and result.media_type:
            response_dict = {"result": PayloadCodec.normalise(result.content), "media_type": result.media_type}
        else:
            response_dict = {
                "result": str(result) if isinstance(result, (AgentReplyText, AgentReplyImage, AgentReplyAny)) else "Non textual result received"
            }

        if isinstance(result, AgentPausedReplyAny):
            # 202 now carries two meanings — a deferred request and a paused one — so the body key
            # is what separates them, and a client branches on it without parsing `result`.
            response_dict["status"] = "PAUSED"
            response_dict["run_id"] = result.run_id
            response_dict["agent"] = result.agent
            response_dict["interruptions"] = [i.model_dump(mode="json") for i in result.interruptions]
            response_dict["answer_together"] = result.answer_together

        if session_id:
            response_dict["session_id"] = session_id

        if error and rest_api_mode:
            from fastapi import HTTPException

            raise HTTPException(status_code=status_code, detail=response_dict)

        if rest_api_mode and status_code != 200:
            # A success that is not a plain 200 — the 202 acknowledging a deferred request — has to
            # reach the client with its status, which a returned dict cannot carry.
            from fastapi.responses import JSONResponse

            return JSONResponse(content=response_dict, status_code=status_code)

        return response_dict if rest_api_mode else (status_code, response_dict)

    @staticmethod
    def stream_chunk(chunk: StreamChunk, session_id: str, sse_format: bool = False) -> str:
        """Format a StreamChunk as JSON or SSE.

        :param chunk: StreamChunk to format
        :param session_id: Session identifier to include in the payload
        Dumped in JSON mode so an event carrying a payload reaches ``json.dumps`` already converted.
        Every field of every other event is a str, int or bool, so this is byte-identical for them;
        without it a payload would raise here, mid-stream, after the client had rendered part of
        the message.

        :param sse_format: When True, wrap the JSON payload as an SSE frame.
        :return: JSON string or SSE-formatted string with excluded None values
        """
        payload_dict = chunk.model_dump(mode="json", exclude_none=True)
        payload_dict["session_id"] = session_id
        payload = json.dumps(payload_dict)
        return f"data: {payload}\n\n" if sse_format else payload


class SkippedOccurrenceReply(AgentReplyText):
    """The reply of a scheduled occurrence that was not run: its owner may no longer use the agent.

    A reply and not an error, because the occurrence was handled, by not running it. It is a type
    of its own so that the status follows what the service did (``ChatService.success_status``),
    never the text an agent happened to answer with.
    """

    TEXT: ClassVar[str] = "scheduled task skipped: the owner no longer holds access to the agent"

    response: str = TEXT


class ChatService:
    def __init__(self, rest_api_mode: bool = False):
        """Initialize ChatService.

        :param rest_api_mode: If True, use FastAPI error handling; if False, use tuple responses
        :return: None
        """
        self._log = logging.getLogger("ak.chatservice")
        self.rest_api_mode = rest_api_mode

    def prepare_agent_handler(
        self, session_id: str | None, agent: str | None, surface: AgentSurface | None = None, principal: Principal | None = None
    ) -> AgentHandler:
        """Select the agent and load the session, without running.

        Surfaces that need the session object between load and run — AG-UI writes
        state and client context onto it — call this instead of execute_stream, which
        hides the handler. execute / execute_stream use it internally.

        :param session_id: Session identifier to load, or None to create a new session.
        :param agent: Agent name to select, or None for the default agent.
        :param surface: The surface the request entered by (a request's ``surface``), or None for
                        a request no surface governs. Only an agent on it is selected.
        :param principal: Who the request acts as (a request's ``principal``), for the access gate;
                        None is the anonymous principal. Pass the principal the run will be given.
        :return: The initialized AgentHandler holding the selected agent and session.
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept
                        off its surface, or one its principal may not see.
        :raises PermissionError: If the principal may see the agent and holds no level on it.
        :raises ValueError: If the request names no agent and this process hosts none on its surface.
        """
        handler = AgentHandler()
        handler.initialize(session_id, agent, surface=surface, principal=principal)
        return handler

    async def execute(self, req: BaseChatRequest, requests: list[AgentRequest] | None = None) -> tuple[AgentReply, str | None]:
        """Validate, build (unless prebuilt), select the agent, and run the request.

        Transport-neutral execution core: returns the typed reply and lets exceptions
        propagate, so callers own their response shaping and error handling.

        :param req: Chat request carrying prompt, agent, and session_id
        :param requests: Optional prebuilt AgentRequest list. When given, RequestBuilder is
                         skipped and prompt is optional; the list must be non-empty.
        :return: Tuple of (typed agent reply, response session id)
        :raises ValueError: If validation fails, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        self.reject_unprocessable(req)
        scheduled = self._maybe_schedule(req)
        if scheduled is not None:
            return scheduled, req.session_id
        skipped = self._record_trigger(req)
        if skipped is not None:
            return skipped, req.session_id
        requests = await self._prepare_async(req, requests)
        handler = self.prepare_agent_handler(req.session_id, req.agent, surface=req.surface, principal=req.principal)
        result = await handler.run_async(requests, principal=req.principal, request_id=getattr(req, "request_id", None))
        return result, handler.get_response_session_id(req.session_id)

    def execute_sync(self, req: BaseRunRequest, requests: list[AgentRequest] | None = None) -> tuple[AgentReply, str | None]:
        """Synchronous counterpart of execute().

        :param req: Run request carrying prompt, agent, and session_id
        :param requests: Optional prebuilt AgentRequest list (see execute())
        :return: Tuple of (typed agent reply, response session id)
        :raises ValueError: If validation fails, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        self.reject_unprocessable(req)
        scheduled = self._maybe_schedule(req)
        if scheduled is not None:
            return scheduled, req.session_id
        skipped = self._record_trigger(req)
        if skipped is not None:
            return skipped, req.session_id
        requests = self._prepare_sync(req, requests)
        handler = self.prepare_agent_handler(req.session_id, req.agent, surface=req.surface, principal=req.principal)
        result = handler.run_sync(requests, principal=req.principal, request_id=getattr(req, "request_id", None))
        return result, handler.get_response_session_id(req.session_id)

    async def execute_stream(self, req: BaseChatRequest, requests: list[AgentRequest] | None = None) -> AsyncGenerator[StreamChunk, None]:
        """Streaming counterpart of execute(): yields raw StreamChunk objects, no framing.

        Validates and selects the agent eagerly, so invalid input raises at call time,
        before the generator is returned. A failure inside the stream is yielded as a
        final StreamChunk carrying the error instead of raising.

        :param req: Chat request carrying prompt, agent, and session_id
        :param requests: Optional prebuilt AgentRequest list (see execute())
        :return: Async generator yielding raw StreamChunk objects
        :raises ValueError: If validation fails, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        self.reject_unprocessable(req)
        scheduled = self._maybe_schedule(req)
        if scheduled is not None:
            return self._acknowledgement_stream(scheduled)
        skipped = self._record_trigger(req)
        if skipped is not None:
            return self._skipped_stream(skipped)
        requests = await self._prepare_async(req, requests)
        handler = self.prepare_agent_handler(req.session_id, req.agent, surface=req.surface, principal=req.principal)

        async def _stream() -> AsyncGenerator[StreamChunk, None]:
            try:
                async for chunk in handler.run_stream_async(requests, principal=req.principal, request_id=getattr(req, "request_id", None)):
                    yield chunk
            except Exception as e:
                yield StreamChunk(error=ErrorUtil.error_text(e), done=True)

        return _stream()

    def execute_stream_sync(self, req: BaseRunRequest, requests: list[AgentRequest] | None = None) -> Generator[StreamChunk, None, None]:
        """Synchronous counterpart of execute_stream().

        Chunks arrive as the run produces them: AgentHandler.run_stream_sync pumps the async
        stream one chunk at a time, so an exception mid-run reaches the caller as an error
        chunk after the chunks already yielded, exactly as on the async path.

        :param req: Run request carrying prompt, agent, and session_id
        :param requests: Optional prebuilt AgentRequest list (see execute())
        :return: Generator yielding raw StreamChunk objects
        :raises ValueError: If validation fails, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        self.reject_unprocessable(req)
        scheduled = self._maybe_schedule(req)
        if scheduled is not None:
            return self._acknowledgement_stream_sync(scheduled)
        skipped = self._record_trigger(req)
        if skipped is not None:
            return self._skipped_stream_sync(skipped)
        requests = self._prepare_sync(req, requests)
        handler = self.prepare_agent_handler(req.session_id, req.agent, surface=req.surface, principal=req.principal)

        def _stream() -> Generator[StreamChunk, None, None]:
            with contextlib.closing(
                handler.run_stream_sync(requests, principal=req.principal, request_id=getattr(req, "request_id", None))
            ) as chunks:
                try:
                    for chunk in chunks:
                        yield chunk
                except Exception as e:
                    yield StreamChunk(error=ErrorUtil.error_text(e), done=True)

        return _stream()

    def _maybe_schedule(self, req: BaseChatRequest) -> AgentReplyAny | None:
        """Register a request that carries a schedule block instead of running it.

        The interception point for every chat surface: whatever transport delivered the request,
        a schedule block means "not now", and the caller gets an acknowledgement carrying the
        task id it can manage the schedule by.

        :param req: The incoming chat request.
        :return: The acknowledgement reply when the request was deferred, None when it must run now.
        :raises ValueError: If the request carries a schedule block while the capability is disabled,
                            or the schedule itself is unusable.
        """
        if req.schedule is None:
            return None
        # Imported inside the enabled-check: core must not load the capability (nor its optional
        # dependencies) in processes that never schedule anything.
        from ..schedule.manager import ScheduleManager

        manager = ScheduleManager.get()
        if manager is None:
            raise ValueError("Scheduling is not configured. Add a 'schedule' block to config.yaml")
        task = manager.create_from_request(req)
        self._log.info(f"Deferred request as scheduled task {task.task_id}")
        return AgentReplyAny(content={"status": "SCHEDULED", "scheduled_task_id": task.task_id, "session_id": task.session_id})

    def _record_trigger(self, req: BaseChatRequest) -> SkippedOccurrenceReply | None:
        """Record the occurrence a scheduled trigger is running, when this request is one, and say
        whether it may run.

        An occurrence runs as the task's owner, unattended and long after the task was created, so
        the owner's access is checked again here (#603): the same check the run would make, asked
        first so that the outcome is on the record. An occurrence the owner may no longer run (no
        level on the agent, or an agent that is gone, hidden or off the task's surface) is recorded
        with the reason and skipped, with one warning naming the task. The run never starts.

        The recording never raises: the occurrence bookkeeping is advisory, so a store that cannot
        take it must not fail the run the trigger started, and does not turn a skip into a run.

        :param req: The incoming chat request, carrying trigger metadata when it is an occurrence.
        :return: The reply of an occurrence that must not run; None for one that may, and for a
            request that is no occurrence.
        """
        task_id = getattr(req, "scheduled_task_id", None)
        if not task_id:
            return None
        skipped, error = self._occurrence_refusal(req)
        try:
            from ..schedule.manager import ScheduleManager

            manager = ScheduleManager.get()
            if manager is None:
                self._log.warning(f"Trigger of scheduled task {task_id} arrived while scheduling is not configured")
            else:
                # The principal is passed so the manager can reject a request that named someone
                # else's task: the public chat routes reject this metadata, but a custom route that
                # parses BaseRunRequest can still carry it, so it is not a channel only a provider can reach.
                reason = {"error": error} if error else {}
                manager.record_trigger(
                    task_id,
                    req.principal,
                    request_id=getattr(req, "request_id", None),
                    occurred_at=getattr(req, "scheduled_time", None),
                    **reason,
                )
        except Exception as e:
            self._log.error(f"Failed to record trigger of scheduled task {task_id}: {e}")
        if not skipped:
            return None
        self._log.warning(f"Skipped an occurrence of scheduled task {task_id}: {error}")
        return SkippedOccurrenceReply()

    @staticmethod
    def _occurrence_refusal(req: BaseChatRequest) -> tuple[bool, str | None]:
        """Ask, for a scheduled occurrence, the question the run is about to be asked.

        Two outcomes keep the occurrence from running, and only the first is a skip. A named agent
        the owner cannot have is refused as it is on every surface, and the occurrence is skipped.
        A task naming no agent while there is none to default to (none hosted on the task's surface,
        or a default its owner may not see) has no name to refuse: the run raises that error itself
        and the caller answers it as it always did, with the reason recorded all the same.

        :param req: The occurrence's request.
        :return: Whether the occurrence is skipped, and why it will not run (None when it will).
        """
        try:
            AgentService.ensure_agent_available(req.agent, req.principal, hosted=True, surface=req.surface)
        except (PermissionError, AgentNotFoundError) as refusal:
            return True, str(refusal)
        except ValueError as unavailable:
            return False, str(unavailable)
        return False, None

    @staticmethod
    async def _acknowledgement_stream(ack: AgentReplyAny) -> AsyncGenerator[StreamChunk, None]:
        """Stream a deferred request's acknowledgement as the single terminal chunk.

        Deliberately not an error chunk: deferring the request is the requested outcome, so a
        streaming client sees one final delta carrying the acknowledgement.

        :param ack: The acknowledgement built by :meth:`_maybe_schedule`.
        :return: Async generator yielding exactly one done chunk.
        """
        yield StreamChunk(delta=str(ack), done=True)

    @staticmethod
    def _acknowledgement_stream_sync(ack: AgentReplyAny) -> Generator[StreamChunk, None, None]:
        """Synchronous counterpart of _acknowledgement_stream().

        :param ack: The acknowledgement built by :meth:`_maybe_schedule`.
        :return: Generator yielding exactly one done chunk.
        """
        yield StreamChunk(delta=str(ack), done=True)

    @staticmethod
    async def _skipped_stream(skipped: SkippedOccurrenceReply) -> AsyncGenerator[StreamChunk, None]:
        """Stream a skipped occurrence as the single terminal chunk.

        An error chunk, unlike a deferred request's acknowledgement: the occurrence was refused.
        Raised instead, the refusal would reach a queue consumer as a failed message and be retried,
        and recorded, once for each delivery.

        :param skipped: The reply built by :meth:`_record_trigger`.
        :return: Async generator yielding exactly one done chunk.
        """
        yield StreamChunk(error=str(skipped), done=True)

    @staticmethod
    def _skipped_stream_sync(skipped: SkippedOccurrenceReply) -> Generator[StreamChunk, None, None]:
        """Synchronous counterpart of _skipped_stream().

        :param skipped: The reply built by :meth:`_record_trigger`.
        :return: Generator yielding exactly one done chunk.
        """
        yield StreamChunk(error=str(skipped), done=True)

    @staticmethod
    def reject_unprocessable(req: BaseChatRequest) -> None:
        """Reject a request that must not act at all, before anything acts on it.

        Called as the first statement of every entry point, ahead of ``_maybe_schedule`` and
        ``_record_trigger``: scheduling returns its 202 and an occurrence is recorded before
        ``_validate`` is ever reached, so a guard placed there would fire after the side effect.
        Public because the edges that write before they call the service (the thread handlers'
        recording, the pipeline's enqueue) run the same guard first.

        :param req: The chat request to check.
        :return: None
        :raises ValueError: If the body carries a ``user_id`` (the acting user comes from the
            credential, never from the client), or both a schedule and a resume block.
        """
        if "user_id" in (req.model_extra or {}):
            raise ValueError(USER_ID_NOT_A_FIELD)
        if req.schedule is not None and req.resume is not None:
            raise ValueError("A request cannot carry both 'schedule' and 'resume': a decision deferred to a later occurrence is no longer a decision")

    @staticmethod
    def success_status(req: BaseChatRequest, reply: AgentReply | None = None) -> int:
        """Return the status a response that carries a reply has: 202 when deferred or paused, and
        403 for a scheduled occurrence that was skipped.

        Two sources, deliberately not collapsed into one condition: a deferred request is knowable
        from the request, a paused run and a skipped occurrence only from the reply. The skipped
        occurrence is not a success, but it is a reply and not an exception, so its status is
        decided here beside the others.

        :param req: The processed chat request.
        :param reply: The reply produced, when the request ran.
        :return: 202 for a deferred or paused request, 403 for a skipped occurrence, 200 for a
            request that completed.
        """
        if req.schedule is not None:
            return 202
        if isinstance(reply, AgentPausedReplyAny):
            return 202
        if isinstance(reply, SkippedOccurrenceReply):
            return 403
        return 200

    async def _prepare_async(self, req: BaseChatRequest, requests: list[AgentRequest] | None) -> list[AgentRequest]:
        """Validate the request and return the effective request list (built or prebuilt).

        :param req: Chat request to validate
        :param requests: Optional prebuilt AgentRequest list
        :return: The request list to run the agent with
        :raises ValueError: If validation fails
        """
        self._validate(req, requests)
        return await RequestBuilder.from_base_request_async(req) if requests is None else requests

    def _prepare_sync(self, req: BaseRunRequest, requests: list[AgentRequest] | None) -> list[AgentRequest]:
        """Synchronous counterpart of _prepare_async().

        :param req: Run request to validate
        :param requests: Optional prebuilt AgentRequest list
        :return: The request list to run the agent with
        :raises ValueError: If validation fails
        """
        self._validate(req, requests)
        return RequestBuilder.from_base_request_sync(req) if requests is None else requests

    def process_chat_request(self, req: BaseRunRequest, requests: list[AgentRequest] | None = None) -> tuple[int, dict[str, Any]] | dict[str, Any]:
        """Process a chat request synchronously.

        :param req: Base run request with prompt, session_id, agent, and attachments
        :param requests: Optional prebuilt AgentRequest list (see execute_sync())
        :return: When rest_api_mode=False: tuple of (status_code, response_dict).
                 When rest_api_mode=True: response_dict only.
        """
        try:
            result, session_id = self.execute_sync(req, requests)
            return ResponseBuilder.build_response(self.success_status(req, result), session_id, self.rest_api_mode, result=result)
        except GatewayError as ge:
            # The gateway refused the model call: its status and its own message reach the caller (#954).
            self._log.warning(f"LLM gateway refused the request: {ge.status_code} {type(ge).__name__}")
            return ResponseBuilder.build_response(ge.http_status, req.session_id, self.rest_api_mode, error=ge)
        except ValueError as ve:
            self._log.error(f"ValueError processing request: {ve}")
            return ResponseBuilder.build_response(400, req.session_id, self.rest_api_mode, error=ve)
        except PermissionError as pe:
            # Scheduling by an anonymous principal, and from the access gate onwards every refusal.
            self._log.warning(f"Refused request: {pe}")
            return ResponseBuilder.build_response(403, req.session_id, self.rest_api_mode, error=pe)
        except AgentNotFoundError as nf:
            # An agent the request named and cannot have: unknown here, and from the access gate onwards hidden too.
            self._log.warning(f"Agent not found: {nf}")
            return ResponseBuilder.build_response(404, req.session_id, self.rest_api_mode, error=nf)
        except Exception as e:
            self._log.error(f"Error processing request: {e}")
            return ResponseBuilder.build_response(500, req.session_id, self.rest_api_mode, error=e)

    async def process_async_chat_request(self, req: BaseChatRequest) -> tuple[int, dict[str, Any]] | dict[str, Any]:
        """Process a chat request asynchronously.

        :param req: Base chat request (could be a BaseRunRequest or another subclass
                    that represents multipart/upload requests).
        :return: When rest_api_mode=False: tuple of (status_code, response_dict).
                 When rest_api_mode=True: response_dict only.
        """
        try:
            result, session_id = await self.execute(req)
            return ResponseBuilder.build_response(self.success_status(req, result), session_id, self.rest_api_mode, result=result)
        except GatewayError as ge:
            # The gateway refused the model call: its status and its own message reach the caller (#954).
            self._log.warning(f"LLM gateway refused the request: {ge.status_code} {type(ge).__name__}")
            return ResponseBuilder.build_response(ge.http_status, req.session_id, self.rest_api_mode, error=ge)
        except ValueError as ve:
            self._log.error(f"ValueError processing request: {ve}")
            return ResponseBuilder.build_response(400, req.session_id, self.rest_api_mode, error=ve)
        except PermissionError as pe:
            self._log.warning(f"Refused request: {pe}")
            return ResponseBuilder.build_response(403, req.session_id, self.rest_api_mode, error=pe)
        except AgentNotFoundError as nf:
            self._log.warning(f"Agent not found: {nf}")
            return ResponseBuilder.build_response(404, req.session_id, self.rest_api_mode, error=nf)
        except Exception as e:
            self._log.error(f"Error processing request: {e}")
            return ResponseBuilder.build_response(500, req.session_id, self.rest_api_mode, error=e)

    async def process_stream_chat_async(
        self,
        req: BaseChatRequest,
        sse_format: bool = False,
    ) -> AsyncGenerator[str, None]:
        """Process a streaming chat request asynchronously.

        Validate, initialize, and return a streaming chat response generator.

        :param req: Base chat request with prompt, session_id, agent, and optional attachments
        :param sse_format: When True, yield Server-Sent Events formatted frames.
                           When False, yield raw StreamChunk JSON payloads.
        :return: Async generator yielding StreamChunk payloads as JSON or SSE-formatted strings
        :raises ValueError: If session_id or prompt is missing, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        session_id = req.session_id
        chunks = await self.execute_stream(req)

        async def _stream() -> AsyncGenerator[str, None]:
            try:
                async for chunk in chunks:
                    yield ResponseBuilder.stream_chunk(chunk, session_id, sse_format=sse_format)
            except Exception as e:
                error_chunk = StreamChunk(error=ErrorUtil.error_text(e), done=True)
                yield ResponseBuilder.stream_chunk(error_chunk, session_id, sse_format=sse_format)

        return _stream()

    def process_stream_chat_sync(
        self,
        req: BaseRunRequest,
        sse_format: bool = False,
        requests: list[AgentRequest] | None = None,
    ) -> Generator[str, None, None]:
        """Process a streaming chat request synchronously.

        Validates and initializes eagerly (before returning the generator), then
        yields formatted streaming chunks. Mirrors the async version's pattern so
        ValueError is raised at call time, not deferred until the first iteration.

        :param req: Base run request with prompt, session_id, agent, and attachments
        :param sse_format: When True, yield Server-Sent Events formatted frames.
                           When False, yield raw StreamChunk JSON payloads.
        :param requests: Optional prebuilt AgentRequest list (see execute_stream_sync())
        :return: Generator yielding StreamChunk payloads as JSON or SSE-formatted strings
        :raises ValueError: If session_id or prompt is missing, or the request names no agent and none is available
        :raises AgentNotFoundError: If the request names an agent this process does not host, one kept off its surface,
            or one its principal may not see
        :raises PermissionError: If the access gate refuses the principal an agent it may see
        """
        session_id = req.session_id
        chunks = self.execute_stream_sync(req, requests)

        def _stream() -> Generator[str, None, None]:
            with contextlib.closing(chunks) as raw_chunks:
                try:
                    for chunk in raw_chunks:
                        yield ResponseBuilder.stream_chunk(chunk, session_id, sse_format=sse_format)
                except Exception as e:
                    error_chunk = StreamChunk(error=ErrorUtil.error_text(e), done=True)
                    yield ResponseBuilder.stream_chunk(error_chunk, session_id, sse_format=sse_format)

        return _stream()

    @staticmethod
    def _validate(req: BaseChatRequest, requests: list[AgentRequest] | None) -> None:
        """Validate that required fields are present in the request.

        :param req: Chat request to validate
        :param requests: Optional prebuilt AgentRequest list; when given, prompt is
                         optional but the list must be non-empty
        :return: None
        :raises ValueError: If session_id is missing, prompt is missing on the built path,
                            a prebuilt request list is empty, or it omits the request's resume
                            block (the run would otherwise drop the decision silently)
        """
        if not req.session_id:
            raise ValueError("No session_id is provided in the request")
        if requests is None:
            if not req.prompt and req.resume is None:
                raise ValueError("No prompt provided in the request")
        elif not requests:
            raise ValueError("No requests provided in the request")
        elif req.resume is not None and not any(isinstance(r, AgentResumeRequestAny) for r in requests):
            raise ValueError("The request carries a resume block, but the prebuilt request list has no resume decisions")
