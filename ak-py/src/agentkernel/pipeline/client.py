"""Send one chat request through the queue pipeline and wait for its whole reply (#959).

``PipelineClient`` has no HTTP in it: this module imports neither FastAPI nor ``api/``. A2A and MCP create
one to reach the agent runner, and ``RequestHandler`` extends it to serve the REST chat routes.
"""

import asyncio
import logging
import uuid
from typing import Any

from pydantic import BaseModel

from ..core.config import AKConfig
from ..core.model import BaseRunRequest
from ..core.registry import AgentNotFoundError
from ..core.runtime import Runtime
from ..core.service import AgentService
from .envelope import ATTR_PROTOCOL
from .producer import RequestProducer
from .response_store.base import ResponseStore
from .response_store.factory import ResponseStoreFactory
from .transport.base import QueueTransport, QueueTransportFactory

_DEFAULT_RESPONSE_RETRY = (60, 1.0)


class QueuedReply(BaseModel):
    """One whole reply read back from the response store, as ``PipelineClient.request`` returns it.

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


class PipelineClient:
    """Sends one chat request through the pipeline and waits for its reply in the response store.

    ``request`` is the whole exchange: enqueue on the input queue, then read the response store until
    the reply arrives or the budget (``execution.response_store.retry_count`` reads ``delay`` seconds
    apart) runs out. ``get_transport`` and ``get_response_store`` are the seams a subclass or a test
    overrides to inject either.
    """

    def __init__(self, logger_name: str = "ak.pipeline.client"):
        """
        :param logger_name: The logger this client writes to; ``RequestHandler`` passes its own.
        """
        # Cooperative, so a subclass's other bases (RequestHandler's route handler) initialise too.
        super().__init__()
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

    def _response_retry_config(self) -> tuple[int, float]:
        """The (retry_count, delay) budget for awaiting a queued response."""
        response_store_config = self._config.execution.response_store
        if response_store_config is None:
            return _DEFAULT_RESPONSE_RETRY
        return response_store_config.retry_count, response_store_config.delay

    async def _await_response_record(self, request_id: str) -> dict[str, Any] | None:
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
