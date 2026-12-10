"""
Conversation Thread Support as an integration-style handler.

The thread chat surface is mounted in place of the default chat handler, and
mounting it is what enables threads:

    RESTGateway.run(request_handler=ThreadRequestHandler())

The agent runs on the far side of the input queue, so ThreadRequestHandler
records the user message before enqueueing and marks the message, and
AgentRunner records the reply. It also serves the thread read routes.
"""

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request

from ...api.handler import AuthorisedRESTRequestHandler
from ...core.chat_service import RequestBuilder
from ...core.model import BaseRunRequest, ChatRunRequest
from ...core.registry import AgentNotFoundError
from ...core.service import AgentService
from ...pipeline.envelope import ATTR_THREAD
from ...pipeline.producer import RequestProducer
from ...pipeline.request_handler import RequestHandler
from .manager import ConversationThreadManager
from .recorder import ThreadRecorder


class ThreadRequestHandler(RequestHandler):
    """
    Pipeline chat handler with Conversation Thread Support. Mount it in place of
    the pipeline's own RequestHandler, which it extends, so the chat route stays a
    single route:

        RESTGateway.run(request_handler=ThreadRequestHandler())

    The recording is split across the queue because the run is: the user message,
    the thread itself and the attachment offload happen here, before anything is
    enqueued, and AgentRunner appends the assistant message on the other side (it
    is the only process holding the reply). The `thread` message attribute carries
    that intent across, so a request enqueued by any other producer grows no thread.

    Endpoints: the inherited pipeline chat/agents/poll routes, plus the thread read
    routes (see ThreadRESTRequestHandler).
    """

    def __init__(self):
        """
        :raises ValueError: If no 'thread' block is present in the configuration.
        :raises AKConfigError: If no identity provider is configured: threads are keyed on the
            caller, so the handler composes the thread read routes, which require one.
        """
        super().__init__()
        self._log = logging.getLogger("ak.integration.thread.pipeline")
        manager = ConversationThreadManager.get()
        if manager is None:
            raise ValueError("Conversation Thread Support is not configured. Add a 'thread' block to config.yaml")
        self._recorder = ThreadRecorder(manager)
        self._read_handler = ThreadRESTRequestHandler()
        # The user message is recorded only for an agent the registry knows (`_record_user_message`), so a web tier
        # that loads no agent and shares no registry would refuse every chat.
        self._warn_if_no_agents_known(
            self._log, "Conversation thread support", "every chat request is refused before its thread is written (404, or 400 naming no agent)"
        )

    def get_router(self) -> APIRouter:
        """The inherited pipeline chat routes plus the thread read routes."""
        router = super().get_router()
        router.include_router(self._read_handler.get_router())
        return router

    def _enqueue_request(self, body: BaseRunRequest, request_id: str):
        """Enqueue, marking the message for reply recording unless the request was deferred.

        A `schedule` block registers a task instead of running it, so there is no exchange to
        record — and the 202 acknowledgement must never be appended to a thread as if the agent
        had said it. Its occurrences reach the queue from the schedule provider, which stamps no
        thread marker, so they are not recorded either.
        """
        attributes = {} if body.schedule is not None else {ATTR_THREAD: "1"}
        return RequestProducer(self.get_transport()).enqueue(body, request_id, attributes=attributes)

    async def run_chat(self, body: ChatRunRequest, request: Request):
        """POST /api/v1/chat: record the user message, then enqueue as the pipeline normally does.

        Every rejection the inherited route can raise runs before the recording: the 401 for a
        request nothing authenticated, the two validation messages here, and the
        mode/response-store checks in ``_reject_unroutable``. A 400 raised after
        ``_record_user_message`` would leave a thread holding a user message no reply ever answers.
        """
        # Before the recorder reads it: the surface assigns the principal, a client value is
        # overwritten, and a request nothing authenticated is refused since a thread is keyed on
        # its caller.
        body.principal = self._read_handler._resolve_user(request)
        # Before the availability check reads it: the request entered by the REST API.
        body.surface = "rest"
        from ...identity.credential.manager import CredentialManager

        # A refusal before the inherited route answers a request no runner will see, so it releases the credential (#603).
        async with CredentialManager.released_on_error(body.principal):
            if not body.session_id:
                raise HTTPException(status_code=400, detail={"error": "No session_id is provided in the request"})
            if not body.prompt and body.resume is None:
                raise HTTPException(status_code=400, detail={"error": "No prompt provided in the request", "session_id": body.session_id})
            self._reject_unprocessable(body)
            self._reject_unroutable(body)
            self._reject_unqueueable_attachments(body)
            if body.schedule is None:
                await self._record_user_message(body)
        return await super().run_chat(body, request)

    async def _reject_unavailable(self, body: BaseRunRequest) -> None:
        """Ask about the agent only for a request the recording step has not asked about.

        The inherited route asks whether the agent is available to the caller before it enqueues.
        ``_record_user_message`` has already asked that, ahead of its first thread write, for every
        request that runs now, so asking again would read the registry's store twice for an agent
        another process hosts. A deferred request records nothing and was not asked about.

        :param body: The chat request, with the principal and surface the route assigned.
        :raises HTTPException: 404 or 403 for a deferred request naming an agent its caller cannot have.
        """
        if body.schedule is not None:
            await super()._reject_unavailable(body)

    async def _record_user_message(self, body: BaseRunRequest) -> None:
        """Do the pre-run thread work at the edge and rewrite the body for the queue.

        The rebuilt request list replaces `files`/`images` on the body: `pre_run` has already
        stored the bytes and swapped in AgentRequestAttachmentRef entries, so leaving the
        originals on the body would send every attachment through the broker a second time
        (where a real broker's message-size limit is waiting), for a field the runner ignores
        once `requests` is set.

        The agent is checked against the registry this process reads, so the process needs the agents: it imports
        the agent modules, or shares the registry the agent runner registers into. A web tier with neither refuses
        every request here (``__init__`` warns about it at startup).

        :param body: The chat request, mutated in place into its queue-ready form.
        :raises HTTPException: 404 when the request names an agent the registry does not know or one
            kept off the `rest` surface, 400
            when it names none and there is none or the attachment configuration rejects the
            request, 403 when another principal owns the thread, all of them before any thread
            write, so an unanswerable request leaves no phantom thread behind.
        """
        try:
            # Off the event loop: for an agent another process hosts this reads the registry's store.
            await asyncio.to_thread(AgentService.ensure_agent_available, body.agent, body.principal, surface=body.surface)
            requests = await RequestBuilder.from_base_request_async(body)
            requests, _ = self._recorder.pre_run(body, requests)
        except ValueError as e:
            self._log.error(f"Rejected before recording: {e}")
            raise HTTPException(status_code=400, detail={"error": str(e), "session_id": body.session_id})
        except PermissionError as e:
            self._log.warning(f"Refused before recording: {e}")
            raise HTTPException(status_code=403, detail={"error": str(e), "session_id": body.session_id})
        except AgentNotFoundError as e:
            self._log.warning(f"Agent not found, nothing recorded: {e}")
            raise HTTPException(status_code=404, detail={"error": str(e), "session_id": body.session_id})
        body.requests = requests
        body.files = None
        body.images = None


class ThreadRESTRequestHandler(AuthorisedRESTRequestHandler):
    """
    API router that exposes endpoints to read conversation threads.
    Endpoints:
    - GET /api/v1/threads: List the caller's threads, optionally filtered by group_id
    - GET /api/v1/threads/{session_id}: Get a thread with full message history

    Threads are renamed via the chat request's thread_name field, not through
    this router. Every request is authenticated by the identity dependency
    ``RESTAPI`` installs (the inherited ``_resolve_user`` refuses the anonymous
    principal with a 401): listings are the caller's own threads and a thread
    read enforces ownership on the principal's subject.
    """

    def __init__(self):
        """
        Initializes a ThreadRESTRequestHandler instance.
        :raises AKConfigError: If no identity provider is configured.
        """
        super().__init__()
        self._log = logging.getLogger("ak.api.thread")

    def get_router(self) -> APIRouter:
        """
        Returns the APIRouter instance.
        """
        router = APIRouter()

        @router.get("/api/v1/threads")
        def list_threads(
            request: Request,
            group_id: str | None = None,
            limit: int | None = None,
            cursor: str | None = None,
        ):
            manager = ConversationThreadManager.get()
            if manager is None:
                raise HTTPException(status_code=404, detail="Thread support is not enabled")
            # The listing is the caller's own: there is no query parameter that widens it.
            user_id = self._resolve_user(request).subject
            try:
                page = manager.list_threads(user_id=user_id, group_id=group_id, limit=limit, cursor=cursor)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            return {
                "threads": [thread.model_dump(mode="json", exclude={"messages"}) for thread in page.threads],
                "next_cursor": page.next_cursor,
            }

        @router.get("/api/v1/threads/{session_id}")
        def get_thread(session_id: str, request: Request, limit: int | None = None, cursor: str | None = None):
            manager = ConversationThreadManager.get()
            if manager is None:
                raise HTTPException(status_code=404, detail="Thread support is not enabled")
            user_id = self._resolve_user(request).subject
            try:
                thread = manager.get_thread(session_id, user_id=user_id)
            except PermissionError:
                raise HTTPException(status_code=403, detail="Thread is not owned by the authorised user")
            if thread is None:
                raise HTTPException(status_code=404, detail=f"Thread {session_id} not found")
            try:
                page = manager.get_messages(session_id, limit=limit, cursor=cursor)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            body = thread.model_dump(mode="json", exclude={"messages"})
            body["messages"] = [message.to_wire() for message in page.messages]
            body["next_cursor"] = page.next_cursor
            return body

        return router
