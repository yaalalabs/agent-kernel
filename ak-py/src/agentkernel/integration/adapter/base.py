"""The messaging-integration adapter seam (spec #524 §1).

A platform integration is two pure translation functions with a queue between them:

- :class:`InboundAdapter` turns one platform delivery into normalized
  :class:`InboundRequest` envelopes. It verifies, parses, downloads and stores attachments —
  and never runs the agent.
- :class:`OutboundAdapter` turns an agent reply back into platform API calls, using only the
  flat ``reply_context`` the inbound side resolved.

Between them sits the pipeline's input queue, so a slow agent run can no longer hold a webhook
turn open past the platform's delivery timeout.
"""

import base64
import hashlib
import json
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from ...core.event import PausedInterruption
from ...core.model import AgentPausedReplyAny, AgentReply, AgentReplyText, AgentRequestUnion, AgentRequestVoice, StreamChunk

if TYPE_CHECKING:  # typing only; producer.py imports this module, and base.py must load without FastAPI
    from fastapi import APIRouter

    from .producer import IntegrationProducer

ATTACHMENTS_DISABLED_ERROR = (
    "Attachments from messaging integrations require multimodal support — set multimodal.enabled: true in config.yaml to accept images and files"
)
# in_memory is deliberately not offered here: it is process-local too, and on every transport but
# in_memory the runner that resolves the attachment is a different process. The mount-time check in
# IntegrationProducer refuses that pairing; this message only has to name the stores that work
# everywhere.
SESSION_CACHE_ERROR = (
    "multimodal.storage_type 'session_cache' is not supported for messaging integrations — "
    "it writes into a session copy the agent's process never sees; use redis or dynamodb "
    "(or in_memory only on the single-process in_memory transport)"
)


class Source(StrEnum):
    """How an adapter that feeds the input queue is hosted."""

    WEBHOOK = "webhook"
    POLLER = "poller"
    REALTIME = "realtime"


class InboundRequest(BaseModel):
    """One normalized platform message, fully resolved at the edge.

    ``session_id`` and ``request_id`` are resolved here rather than downstream because only the
    adapter knows the platform's own identifiers: the session key is the platform's conversation
    key, and the request id is the platform's message id, which is what makes a webhook retry
    deduplicate instead of running the agent twice.
    """

    session_id: str
    request_id: str
    requests: list[AgentRequestUnion]
    prompt: str = ""
    agent: str | None = None
    # The platform's own id for the sender (a Slack user id, a WhatsApp phone number, an email
    # address). It becomes ``Principal.subject`` with ``messaging:<platform>`` as the provider.
    user_id: str | None = None
    # The platform scope ``user_id`` is unique within, which becomes ``Principal.namespace``: a Slack
    # team id, a Teams tenant id, the Gmail inbox address, a WhatsApp ``phone_number_id``, a
    # Messenger or Instagram page id, a Telegram bot id, a LiveKit API key id. The same sender id
    # seen under two scopes is two different principals.
    namespace: str | None = None
    # Platform facts about the sender worth carrying on the principal's ``claims`` (Gmail's
    # ``Authentication-Results`` header); empty for platforms that vouch for the sender themselves.
    claims: dict[str, Any] = Field(default_factory=dict)
    group_id: str | None = None
    reply_context: dict[str, str] = Field(default_factory=dict)
    end_session: bool = False
    """A stateful edge's end-of-session control: ``requests`` is empty and the realtime session closes at once."""


@dataclass
class InboundParseResult:
    """What one platform delivery parsed into.

    ``requests`` is a list because a single delivery can carry several messages: the Meta
    platforms iterate ``entry`` x ``messaging``/``messages``. An empty list means the delivery
    is legitimately ignored — a bot's own message, a non-message activity, an echo, a delivery
    receipt — so "ignore" never has to be an exception.

    ``response`` carries the platform-expected HTTP response when the platform SDK produced one
    itself (Bolt's ``handle``, which also answers Slack's ``url_verification`` handshake, and
    the Bot Framework adapter's invoke response). ``None`` means the host answers with the
    adapter's :meth:`InboundAdapter.success_response`.
    """

    requests: list[InboundRequest] = field(default_factory=list)
    response: Any = None


class InboundAdapter(ABC):
    """Platform -> Agent Kernel. Verifies and normalizes; never executes.

    An implementation must not import or call ChatService, AgentService or Runtime. Its only
    side effects are platform API calls (attachment downloads) and attachment storage.
    """

    name: str = ""
    source: Source = Source.WEBHOOK
    webhook_path: str = ""
    challenge_path: str | None = None

    DEDUP_ID_LIMIT: int = 128
    """What a ``request_id`` has to fit inside, with the adapter name and a colon.

    ``IntegrationProducer`` makes the queue's deduplication key out of both
    (``dedup_id=f"{adapter_name}:{request.request_id}"``, ``adapter/producer.py``), and
    ``SQSTransport`` passes it to ``MessageDeduplicationId`` unchanged, which SQS caps here.
    """

    @classmethod
    def _bounded_request_id(cls, head: str, tail: str) -> str:
        """A request id that cannot grow past the queue's deduplication budget.

        ``head`` is the platform's own coordinates, which the platform itself bounds. ``tail`` is
        whatever a framework's interruption ids make unbounded: an id long enough to pass a
        platform's own budget would otherwise render a control whose press could never be
        enqueued. Digesting only the tail keeps a log line readable in the ordinary case.

        :param head: The bounded part, kept verbatim.
        :param tail: The unbounded part, digested when it does not fit.
        :return: The request id to put on the envelope.
        """
        composed = f"{head}:{tail}"
        if len(composed) <= cls.DEDUP_ID_LIMIT - len(cls.name) - 1:
            return composed
        return f"{head}:{hashlib.sha256(tail.encode()).hexdigest()[:16]}"

    async def verify(self, raw: Any) -> None:
        """Reject a delivery that did not come from the platform.

        Concrete and a no-op by default: Slack and Teams verify inside their SDK's own dispatch
        (so their check happens during :meth:`parse`), and a poller has nothing to verify.
        Implementations that do override it raise the platform's expected ``HTTPException``, and
        it always runs before parsing and before anything is enqueued.

        :param raw: The delivery as the host received it.
        """

    @abstractmethod
    async def parse(self, raw: Any) -> InboundParseResult:
        """Normalize one platform delivery into queue-ready requests.

        :param raw: The delivery as the host received it — a FastAPI ``Request`` for a webhook
            adapter, whatever :meth:`PollingInboundAdapter.poll` yielded for a poller.
        :return: The parsed requests (possibly none) and any SDK-produced HTTP response.
        """

    async def challenge(self, raw: Any) -> Any:
        """Answer the platform's subscription handshake.

        :param raw: The incoming request.
        :return: The platform's expected handshake response.
        :raises HTTPException: 404 by default — most platforms have no handshake.
        """
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail=f"{self.name} has no webhook challenge endpoint")

    def success_response(self) -> Any:
        """The success body returned when the platform SDK did not produce a response itself."""
        return {"status": "ok"}

    def missing_verification_settings(self) -> list[str]:
        """Settings without which this adapter accepts deliveries it cannot authenticate.

        LambdaWebhookHost refuses to serve an adapter that returns any, because behind the API Gateway
        authorizer's integration bypass the adapter's own check is the only one. Empty by default,
        so bring-your-own adapters stay servable.

        :return: The unset settings, named as the user sets them (e.g. "whatsapp.app_secret").
        """
        return []


class PollingInboundAdapter(InboundAdapter):
    """An inbound adapter whose events are pulled rather than pushed.

    Hosted by ``PollerRunner`` in its own process, so poller lifetime is never coupled to the
    replica count of the webhook tier.
    """

    source = Source.POLLER
    poll_interval: float = 30.0

    @abstractmethod
    async def poll(self) -> list[Any]:
        """Return the raw events to parse this iteration. Must not run the agent.

        :return: Raw platform events, each of which is passed to :meth:`parse`.
        """

    def mark_handled(self, raw: Any) -> None:
        """Record that a raw event has been enqueued, so the next poll skips it.

        Default no-op: a platform whose poll query stops returning an event once it has been
        acted on needs nothing here.

        :param raw: The event that was just enqueued.
        """


class OutboundAdapter(ABC):
    """Agent Kernel -> platform. Delivers a reply using only the reply context.

    Instances are cached by the factory and shared across the Response Handler's consumer
    threads, so an implementation must keep no per-message state on ``self``. Each call is
    driven on its own event loop, so a client bound to a loop (an ``httpx.AsyncClient`` held on
    ``self``) would break on the second delivery: construct such clients per call.
    """

    name: str = ""
    MESSAGE_LIMIT: int = 4096
    MAX_CHUNKS: int | None = None
    TRUNCATION_NOTICE: str = "The response was truncated because it exceeds this platform's size limit."
    ERROR_MESSAGE: str = "Sorry, there was an error processing your request."

    DECISIONS: tuple[str, ...] = ("approved", "denied")
    DECISION_LABELS: dict[str, str] = {"approved": "Approve", "denied": "Deny", "cancelled": "Cancel"}
    DECIDABLE_KINDS: tuple[str, ...] = ("tool_call", "confirmation")
    DENY_COLLECTS_REASON: bool = False
    TYPED_ANSWER_NOTICE: str = "This needs a typed answer, which cannot be sent from here."
    UNPRESSABLE_NOTICE: str = "This cannot be answered here."
    ANSWER_TOGETHER_NOTICE: str = "These have to be answered together, which cannot be done from here — answer them over another surface."
    PAUSE_APPROVAL_TEXT: str = "⏸ Approval needed\n\n{body}\n\nThis run is paused until someone approves it."
    PAUSE_INPUT_TEXT: str = "⏸ Input needed\n\n{body}\n\nThis run is paused until someone answers."

    @abstractmethod
    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None:
        """Send the agent reply to the platform.

        The reply always arrives as an ``AgentReplyText``: the Agent Runner serializes the typed
        reply to its string form before the output queue, which is the same collapse every
        integration performed inline before this seam existed.

        Raising hands the message back to the consumer loop, which retries it up to
        ``execution.queues.output.max_receive_count`` and then calls :meth:`deliver_error`.

        A run that stopped to wait for a human arrives through :meth:`deliver_paused` instead.

        :param reply: The agent's reply.
        :param reply_context: The delivery coordinates resolved at the edge.
        """

    async def deliver_paused(self, reply: AgentPausedReplyAny, reply_context: dict[str, str]) -> None:
        """Send a run that has stopped to wait for a human.

        Concrete, not abstract: overriding it is how an adapter declares it can draw controls.

        :param reply: The paused reply, carrying the interruptions a human must answer.
        :param reply_context: The delivery coordinates resolved at the edge.
        """
        await self.deliver(AgentReplyText(response=self.format_pause(reply)), reply_context)

    def format_pause(self, reply: AgentPausedReplyAny) -> str:
        """Render a whole pause as text, for a platform with no controls to draw it with.

        No reply instruction is offered: nothing maps a typed word onto a decision.

        :param reply: The paused reply to render.
        :return: The text to deliver.
        """
        body = "\n\n".join(self._format_interruption(interruption) for interruption in reply.interruptions)
        opening, closing = self._pause_template(reply)
        return f"{opening}{body}{closing}"

    @classmethod
    def _pause_template(cls, reply: AgentPausedReplyAny) -> tuple[str, str]:
        """The chosen template's two halves, either side of the questions.

        Chosen per message, not per interruption. Handed back in halves so a platform that puts
        its controls beside each question can place the lines itself.

        :param reply: The paused reply to render.
        :return: What goes before the questions, and what goes after.
        """
        kinds = {i.kind for i in reply.interruptions}
        template = cls.PAUSE_INPUT_TEXT if kinds == {"input_required"} else cls.PAUSE_APPROVAL_TEXT
        opening, _, closing = template.partition("{body}")
        return opening, closing

    @classmethod
    def _decidable(cls, interruption: PausedInterruption) -> bool:
        """Whether a decision verb can answer this interruption.

        An `input_required` question wants a value, so a verb would resume it with no answer.

        :param interruption: The question to check.
        :return: True when a control can answer it.
        """
        return interruption.kind in cls.DECIDABLE_KINDS

    @classmethod
    def _label(cls, verb: str) -> str:
        """The word a control offers a decision verb in.

        Separate from :data:`DECISIONS` so that retuning the wording does not mean re-declaring
        which verbs exist, and falling back to the verb so that adding one to ``DECISIONS`` cannot
        fail a whole message over a missing label.

        :param verb: The decision the control records.
        :return: What to write on it.
        """
        return cls.DECISION_LABELS.get(verb, verb.capitalize())

    @classmethod
    def _answerable_together(cls, reply: AgentPausedReplyAny) -> bool:
        """Whether one submit could answer the whole of a pause that has to be answered at once.

        A question wanting a typed answer has no verb to put in the submission, and the framework
        refuses a resume that leaves it out, so a surface drawing only controls cannot answer the
        pause at all — not even the questions beside it. Offering a submit there would collect a
        verdict on something that wanted a value.

        :param reply: The paused reply, already known to set ``answer_together``.
        :return: True when every question takes a verdict.
        """
        return all(cls._decidable(interruption) for interruption in reply.interruptions)

    @classmethod
    def _format_interruption(cls, interruption: PausedInterruption) -> str:
        """One interruption as the lines naming what is waiting.

        :param interruption: The interruption to render.
        :return: Its lines, falling back to the id when the framework named nothing.
        """
        lines: list[str] = []
        if interruption.tool_name:
            lines.append(interruption.tool_name)
        lines.extend(cls._format_arguments(interruption.arguments))
        if interruption.message:
            lines.append(interruption.message)
        if not lines and interruption.payload is not None:
            lines.extend(cls._format_value(interruption.payload, indent=""))
        return "\n".join(lines) if lines else interruption.id

    @classmethod
    def _format_arguments(cls, arguments: str | None) -> list[str]:
        """The call's arguments as indented ``key: value`` lines.

        A JSON string from the framework; neither parsing nor an object shape is guaranteed.

        :param arguments: The JSON-encoded arguments, when the framework supplied any.
        :return: The lines to show, empty when there are none.
        """
        if not arguments:
            return []
        try:
            return cls._format_value(json.loads(arguments))
        except (TypeError, ValueError):
            return [f"  {arguments}"]

    @classmethod
    def _format_value(cls, value: Any, indent: str = "  ") -> list[str]:
        """A decoded JSON value as lines.

        A mapping reads as its pairs, a sequence as one line each, anything else as itself. Shared
        because a framework poses its question in whichever shape it likes: OpenAI encodes call
        arguments as a JSON object, LangGraph hands `interrupt()` whatever the node passed it —
        often a question beside the options that answer it.

        :param value: The decoded value.
        :param indent: What each line hangs under — nothing, when the value is the whole question.
        :return: The lines to show.
        """
        if isinstance(value, dict):
            return [f"{indent}{key}: {cls._inline(item)}" for key, item in value.items()]
        if isinstance(value, list):
            return [f"{indent}{cls._inline(item)}" for item in value]
        return [f"{indent}{value}"]

    @staticmethod
    def _inline(value: Any) -> str:
        """One value on one line, without Python's own punctuation.

        A list of options is something a human reads and answers, so it must not reach them as
        ``['refund', 'replace']`` — the quotes and brackets are an implementation detail of the
        language the question happened to pass through.

        :param value: The value to put on the line.
        :return: Its text.
        """
        if isinstance(value, list):
            return ", ".join(str(item) for item in value)
        return str(value)

    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None:
        """Send a real-time streaming chunk to the platform.

        A realtime run emits the same typed chunks as text streaming: audio as an ``AudioDelta``
        event, transcript as ``TextDelta``, barge-in as ``Interrupt``, and a final ``done``
        chunk. ``AgentChanged`` names the agent speaking from that point on, once when the
        conversation starts and again on every handoff; an edge that shows agents separately
        switches speaker on it, and one with a single voice line can ignore it. Platforms that
        support streaming (e.g., LiveKit for voice) override this to play chunks in real-time; the
        default is a no-op.

        :param chunk: The streamed chunk, carrying a ``StreamEvent`` (or ``done``).
        :param reply_context: The delivery coordinates resolved at the edge.
        """
        pass

    @abstractmethod
    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None:
        """Send a user-facing failure message, so a user is never left silent.

        :param message: The message to show; normally :attr:`ERROR_MESSAGE`.
        :param reply_context: The delivery coordinates resolved at the edge.
        """

    async def acknowledge(self, reply_context: dict[str, str]) -> dict[str, str]:
        """Acknowledge receipt at the edge, before the agent runs.

        This is the "thinking" message, the typing indicator, the read receipt — the feedback a
        user expects immediately, which is why it stays at the edge rather than moving to the
        Response Handler.

        :param reply_context: The delivery coordinates resolved so far.
        :return: Extra reply-context entries to merge in (e.g. the id of the acknowledgement
            message, so delivery can edit it). Empty by default.
        """
        return {}

    def split_reply(self, text: str) -> list:
        """Chunk a reply into pieces the platform will accept.

        :param text: The full reply text.
        :return: The chunks to send, in order.
        """
        chunks = [text[i : i + self.MESSAGE_LIMIT] for i in range(0, len(text), self.MESSAGE_LIMIT)] or [""]
        if self.MAX_CHUNKS is not None and len(chunks) > self.MAX_CHUNKS:
            chunks = chunks[: self.MAX_CHUNKS] + [self.TRUNCATION_NOTICE]
        return chunks


class StatefulEdgeAdapter(ABC):
    """A bidirectional edge that owns a long-lived platform connection (a LiveKit room, a voice call).

    Run by ``EdgeLifecycleRESTRequestHandler`` (its private ``_EdgeRunner``), which registers it so the Response Handler routes replies back to the same connection.
    """

    name: str = ""
    source: Source = Source.REALTIME
    ERROR_MESSAGE: str = "Sorry, there was an error processing your request."
    session_id: str = ""
    # The agent this edge's session is bound to; None selects the runner's default agent.
    agent: str | None = None

    def __init__(self):
        self._producer: "IntegrationProducer | None" = None

    # ── Lifecycle ──

    @abstractmethod
    async def start(self) -> None:
        """Connect and run the edge's loop until the edge ends.

        An edge ends when :meth:`stop` is called: by the platform's end event, by the edge itself (for a per-call edge, when its
        last caller leaves), or at process shutdown.

        The edge runner calls it once per instance: an edge that fails to start is not retried, and the platform's next
        lifecycle webhook builds a new one.
        """

    @abstractmethod
    async def stop(self) -> None:
        """Disconnect and release resources; must make start() return. Called by the edge runner when the edge is to end: on the platform's end event or at process shutdown."""

    @property
    def ending(self) -> bool:
        """Whether this edge has begun to end (its connection is closing) but ``start()`` has not returned yet.

        A start for the session that arrives then (a caller rejoining) is held and served by a new edge once this one has ended.
        """
        return False

    # ── Inbound: Platform -> Agent Kernel ──

    def _init_producer(self) -> None:
        """Call once in start() to set up the input queue producer."""
        # Imported here: producer.py imports InboundRequest from this module.
        from .producer import IntegrationProducer

        self._producer = IntegrationProducer()

    def _enqueue(self, request: AgentRequestUnion, user_id: str | None = None, namespace: str | None = None) -> InboundRequest:
        """Build the normalized inbound request for one platform message.

        The caller hands it to :meth:`IntegrationProducer.enqueue`, which stamps the integration
        and reply-context attributes, so every integration shares one producer.

        :param request: The request the participant made.
        :param user_id: The participant the edge asserts made it, which the producer turns into a
            ``realtime:`` principal; None when the edge cannot name one (#603).
        :param namespace: The scope ``user_id`` is unique within, such as the edge's API key id.
        :return: The request, carrying this edge's session and (if set) its configured agent.
        """
        return InboundRequest(
            session_id=self.session_id,
            request_id=str(uuid.uuid4()),
            requests=[request],
            agent=self.agent,
            user_id=user_id,
            namespace=namespace,
            reply_context={"session_id": self.session_id},
        )

    def _enqueue_end(self) -> InboundRequest:
        """Build the end-of-session control for this edge's session: no requests, and the realtime session closes at once."""
        return InboundRequest(
            session_id=self.session_id,
            request_id=str(uuid.uuid4()),
            requests=[],
            agent=self.agent,
            reply_context={"session_id": self.session_id},
            end_session=True,
        )

    def _enqueue_audio(self, raw_bytes: bytes) -> AgentRequestVoice:
        """Base64-encode a PCM frame/batch into a voice request."""
        b64_audio = base64.b64encode(raw_bytes).decode("utf-8")
        return AgentRequestVoice(prompt="", audio_data=b64_audio, name="mic")

    # ── Outbound: Agent Kernel -> Platform ──

    @abstractmethod
    async def deliver_chunk(self, chunk: StreamChunk, reply_context: dict[str, str]) -> None:
        """Play one streamed chunk (audio, transcript, interrupt) back to the platform."""

    @abstractmethod
    async def deliver(self, reply: AgentReply, reply_context: dict[str, str]) -> None:
        """Deliver a completed reply (non-streamed fallback)."""

    @abstractmethod
    async def deliver_error(self, message: str, reply_context: dict[str, str]) -> None:
        """Surface a failure so the user is never left silent."""


@dataclass
class EdgeLifecycleEvent:
    """A platform event that starts (``start=True``) or ends the edge for a live connection."""

    session_id: str
    start: bool


class EdgeLifecycleAdapter(ABC):
    """Translates a platform's lifecycle webhooks into edges, one per live connection; hosted by ``EdgeLifecycleRESTRequestHandler``.

    The per-process counterpart of :class:`StatefulEdgeAdapter`, which serves one connection.
    """

    name: str = ""
    webhook_path: str = ""

    @abstractmethod
    async def parse(self, raw: Any) -> EdgeLifecycleEvent | None:
        """Verify and map one delivery (a FastAPI ``Request``); ``None`` starts or ends nothing. Raise ``HTTPException`` to reject it."""

    @abstractmethod
    def create_edge(self, session_id: str) -> StatefulEdgeAdapter:
        """Build the edge that serves one session."""

    def should_start(self, session_id: str) -> bool:
        """Whether a started connection gets an edge; every one by default."""
        return True

    def bind_host(self, start_edge: Callable[[str], None]) -> None:
        """Called once by the host with a function that starts the edge for a session, as a start event does (``should_start`` applies).

        Keep it when the platform can reveal a live connection without a lifecycle event (a media socket that arrives after the
        process restarted, say); nothing by default.
        """

    def extend_router(self, router: "APIRouter") -> None:
        """Add routes the platform needs beyond its webhook (an inbound media websocket, say); none by default.

        The host is mounted outside the identity dependency (``authenticates_itself``), so every route added here
        must authenticate its own callers.
        """
