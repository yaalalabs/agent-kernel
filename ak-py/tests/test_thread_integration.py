import datetime
import decimal
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError

from agentkernel.core.base import Agent, Runner
from agentkernel.core.config import AKConfig, _ThreadStoreConfig
from agentkernel.core.model import AgentReplyAny, AgentReplyText, AgentRequestText, BaseRunRequest, Principal
from agentkernel.core.runtime import Runtime
from agentkernel.identity import AuthenticationError, IdentityProvider, IdentityProviderFactory
from agentkernel.integration.thread import (
    ConversationThreadManager,
    ThreadAttachment,
    ThreadMessage,
    ThreadNamingStrategy,
    ThreadRecorder,
    ThreadRequestHandler,
)
from agentkernel.integration.thread.model import HITL_MEDIA_TYPE
from agentkernel.integration.thread.store.in_memory import InMemoryThreadStore

MEDIA_TYPE = "application/a2ui+json"


def _principal(subject: str) -> Principal:
    return Principal(subject=subject, provider="static", namespace="static")


U1 = _principal("u1")
ALICE = _principal("alice")
BOB = _principal("bob")
TOKENS = {"alice-token": ALICE, "bob-token": BOB}
AUTH = {"Authorization": "Bearer alice-token"}
BOB_AUTH = {"Authorization": "Bearer bob-token"}


class _Provider(IdentityProvider):
    """One token per test user: the surface, never the client, establishes the principal a thread is keyed on."""

    name = "static"

    async def authenticate(self, credential, context=None):
        principal = TOKENS.get(credential)
        if principal is None:
            raise AuthenticationError("unknown token")
        return principal


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    """Stand the configured identity provider in: the thread handlers require one at construction."""
    provider = _Provider()
    monkeypatch.setattr(IdentityProviderFactory, "get", classmethod(lambda cls: provider))
    return provider


class EchoNaming(ThreadNamingStrategy):
    """Offline test strategy: the first prompt becomes the name, no LLM call."""

    def generate_name(self, prompt: str) -> str:
        return (prompt or "").strip()


class DummyRunner(Runner):
    async def run(self, agent, session, requests):
        prompt = requests[0].prompt if isinstance(requests[0], AgentRequestText) else ""
        return AgentReplyText(response=f"ok:{prompt}")

    async def stream(self, agent, session, requests):
        raise NotImplementedError()
        yield


class DummyAgent(Agent):
    def __init__(self, name="thread-test-agent"):
        super().__init__(name, DummyRunner("DummyRunner"))

    def get_description(self) -> str:
        return "Test agent"

    def override_system_prompt(self, prompt):
        pass

    def attach_tool(self, tool):
        pass


@pytest.fixture
def thread_enabled():
    """Enable thread support with the in-memory store for the duration of a test."""
    AKConfig.get().thread = _ThreadStoreConfig(type="in_memory")
    ConversationThreadManager.reset()
    ConversationThreadManager.set_naming_strategy(EchoNaming())
    InMemoryThreadStore._threads.clear()
    InMemoryThreadStore._messages.clear()
    yield ConversationThreadManager.get()
    AKConfig.get().thread = None
    ConversationThreadManager.reset()
    InMemoryThreadStore._threads.clear()
    InMemoryThreadStore._messages.clear()


@pytest.fixture
def registered_agent():
    agent = DummyAgent()
    Runtime.current().register(agent)
    yield agent
    Runtime.current().deregister(agent)


class TestThreadRecorder:
    @pytest.mark.parametrize("principal", [None, Principal.anonymous()])
    def test_an_anonymous_request_is_refused_with_exact_message(self, principal):
        manager = MagicMock()
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=principal)
        with pytest.raises(PermissionError, match="thread support requires an authenticated principal"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])
        manager.get_or_create_thread.assert_not_called()

    def test_a_foreign_thread_is_refused_before_any_attachment_is_written(self):
        """Spec 8.10: refused before any write, so another user's session_id never receives this request's bytes (#603 review)."""
        manager = MagicMock()
        manager.get_thread.side_effect = PermissionError("Thread s1 is not owned by user u1")
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        with pytest.raises(PermissionError, match="not owned"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        manager.get_thread.assert_called_once_with("s1", user_id="u1")
        manager.store_attachments.assert_not_called()
        manager.get_or_create_thread.assert_not_called()

    def test_store_attachments_rejection_fires_before_thread_creation(self):
        manager = MagicMock()
        manager.store_attachments.side_effect = ValueError("attachments need multimodal")
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        with pytest.raises(ValueError, match="multimodal"):
            recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        manager.get_or_create_thread.assert_not_called()
        manager.append_message.assert_not_called()

    def test_pre_run_appends_user_message_and_returns_rebuilt_requests(self):
        manager = MagicMock()
        rebuilt, attachments = [AgentRequestText(prompt="hi")], ["att-ref"]
        manager.store_attachments.return_value = (rebuilt, attachments)
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1, group_id="g1", thread_name="Chat")

        out_requests, out_attachments = recorder.pre_run(req, [AgentRequestText(prompt="hi")])

        assert out_requests is rebuilt
        assert out_attachments is attachments
        manager.get_or_create_thread.assert_called_once_with(session_id="s1", user_id="u1", group_id="g1", name="Chat", first_prompt="hi")
        manager.append_message.assert_called_once_with("s1", "user", "hi", attachments=attachments, media_type=None)

    def test_post_run_appends_assistant_message(self):
        manager = MagicMock()
        recorder = ThreadRecorder(manager)
        req = BaseRunRequest(prompt="hi", session_id="s1", principal=U1)

        recorder.post_run(req, AgentReplyText(response="agent says hi"))

        manager.append_message.assert_called_once_with("s1", "assistant", "agent says hi", media_type=None)


def _request(principal: Principal | None = U1) -> Request:
    """A request for calling a route method directly, carrying what the identity dependency puts on its state."""
    return Request({"type": "http", "headers": [], "state": {"principal": principal}})


class TestThreadMessageShape:
    """What ``ThreadMessage`` accepts, refuses, and puts on the wire (#763).

    The union is the part worth pinning rather than trusting: ``Union[str, JSONPayload]`` leans on
    pydantic's smart union to keep a string a string, and a reply whose text happens to look like
    JSON is exactly the value that would be wrong to promote to an object.
    """

    def test_text_content_stays_text(self):
        assert ThreadMessage(role="assistant", content="hello").content == "hello"

    def test_a_json_looking_string_is_not_promoted_to_an_object(self):
        message = ThreadMessage(role="assistant", content='{"a": 1}')

        assert message.content == '{"a": 1}'
        assert message.media_type is None

    def test_object_content_is_normalised_like_a_reply(self):
        """The same normalisation ``AgentReplyAny.content`` runs, so neither store holds a datetime."""
        raw = {"submittedAt": datetime.datetime(2026, 9, 22, 14, 30), "amount": decimal.Decimal("250.00")}

        message = ThreadMessage(role="assistant", content=raw, media_type=MEDIA_TYPE)

        assert message.content == AgentReplyAny(content=raw).content
        assert message.content == {"submittedAt": "2026-09-22T14:30:00", "amount": "250.00"}

    def test_a_scalar_is_refused(self):
        with pytest.raises(ValidationError):
            ThreadMessage(role="assistant", content=42)

    def test_an_object_without_a_label_is_refused(self):
        with pytest.raises(ValidationError, match="media_type is unset"):
            ThreadMessage(role="assistant", content={"a": 1})

    def test_a_label_over_text_is_refused(self):
        with pytest.raises(ValidationError, match="content is text"):
            ThreadMessage(role="assistant", content="hello", media_type=MEDIA_TYPE)

    def test_a_blank_label_over_text_is_no_label(self):
        """Every other layer reads a blank label as unlabelled; the wire form must not disagree."""
        message = ThreadMessage(role="assistant", content="plain text", media_type="")

        assert message.media_type is None
        assert "media_type" not in message.to_wire()

    def test_a_whitespace_only_label_is_no_label(self):
        assert ThreadMessage(role="assistant", content="plain text", media_type="   ").media_type is None

    def test_an_object_with_a_blank_label_is_refused(self):
        with pytest.raises(ValidationError, match="media_type is unset"):
            ThreadMessage(role="assistant", content={"a": 1}, media_type="")

    def test_a_row_written_before_the_field_existed_still_reads(self):
        message = ThreadMessage.model_validate_json('{"message_id": "m1", "role": "assistant", "content": "hi"}')

        assert (message.content, message.media_type) == ("hi", None)

    def test_the_wire_form_omits_an_unset_label(self):
        wire = ThreadMessage(role="assistant", content="hello").to_wire()

        assert "media_type" not in wire
        assert wire["content"] == "hello"

    def test_the_wire_form_carries_a_set_label(self):
        wire = ThreadMessage(role="assistant", content={"a": 1}, media_type=MEDIA_TYPE).to_wire()

        assert wire["media_type"] == MEDIA_TYPE
        assert wire["content"] == {"a": 1}

    def test_the_wire_form_keeps_an_attachments_unset_fields(self):
        """The regression guard for excluding a named field rather than ``exclude_none``, which recurses."""
        attachment = ThreadAttachment(attachment_id="a1")

        wire = ThreadMessage(role="assistant", content="hello", attachments=[attachment]).to_wire()

        assert wire["attachments"] == [{"attachment_id": "a1", "name": None, "mime_type": None}]


class TestThreadContentEncoding:
    """Both recording paths must store the same content and label for the same reply.

    ``ThreadRecorder.post_run`` is called with three different types — an ``AgentReply`` from the
    direct handler, the accumulated text from the streaming one, and the response body's ``result``
    value from the queue runner, which for a labelled reply is a dict.
    """

    def test_a_labelled_reply_records_the_object_and_its_label(self):
        """The direct handler's shape: the reply carries its own label."""
        reply = AgentReplyAny(content={"a": 1}, media_type=MEDIA_TYPE)

        assert ThreadRecorder._as_thread_message(reply) == ({"a": 1}, MEDIA_TYPE)

    def test_a_labelled_queue_body_records_the_object_and_its_label(self):
        """The queue runner's shape: the label arrives beside the result, not on it."""
        assert ThreadRecorder._as_thread_message({"a": 1}, MEDIA_TYPE) == ({"a": 1}, MEDIA_TYPE)

    def test_an_unlabelled_agent_reply_records_json(self):
        """The label is the switch: without one, a structured reply is still text."""
        assert ThreadRecorder._as_thread_message(AgentReplyAny(content={"a": 1})) == ('{"a": 1}', None)

    def test_text_reply_records_its_text(self):
        assert ThreadRecorder._as_thread_message(AgentReplyText(response="hello")) == ("hello", None)

    def test_accumulated_stream_text_passes_through(self):
        assert ThreadRecorder._as_thread_message("hel" + "lo") == ("hello", None)

    def test_an_unlabelled_dict_records_json_not_a_python_repr(self):
        content, label = ThreadRecorder._as_thread_message({"root": None, "ok": True})

        assert (content, label) == ('{"root": null, "ok": true}', None)
        assert "'" not in content
        assert "None" not in content

    def test_both_paths_record_the_same_pair(self):
        """A reply object, and its body content with the label held beside it (as the runner has it), record one pair."""
        content = {"version": "v1.0", "createSurface": {"surfaceId": "s1"}}
        reply = AgentReplyAny(content=content, media_type=MEDIA_TYPE)

        assert ThreadRecorder._as_thread_message(reply) == ThreadRecorder._as_thread_message(content, MEDIA_TYPE) == (content, MEDIA_TYPE)


class TestThreadMessageModel:
    """The payload-or-text pair on ThreadMessage (issue #607).

    The label is the switch everywhere else in the codebase — `build_response` puts a payload in
    `result` as an object only when one is set — so the model enforces the pair rather than
    documenting it, and the wire rendering keeps an unlabelled message byte-identical to what it
    was before the field existed.
    """

    def test_text_needs_no_label(self):
        message = ThreadMessage(role="user", content="hello")

        assert message.content == "hello"
        assert message.media_type is None

    def test_a_payload_is_stored_as_an_object(self):
        message = ThreadMessage(role="assistant", content={"interruptions": []}, media_type=HITL_MEDIA_TYPE)

        assert message.content == {"interruptions": []}
        assert message.media_type == "application/json"

    def test_a_label_over_text_is_refused(self):
        with pytest.raises(ValidationError, match="carries its payload as an object"):
            ThreadMessage(role="user", content="hello", media_type=HITL_MEDIA_TYPE)

    def test_an_object_without_a_label_is_refused(self):
        with pytest.raises(ValidationError, match="an unlabelled message carries text"):
            ThreadMessage(role="user", content={"decisions": []})

    def test_a_payload_is_normalised_on_construction(self):
        """The same JSONPayload annotation AgentReplyAny.content uses, so both normalise once."""
        import datetime

        when = datetime.datetime(2026, 10, 20, 9, 30, tzinfo=datetime.timezone.utc)
        message = ThreadMessage(role="user", content={"at": when}, media_type=HITL_MEDIA_TYPE)

        assert message.content == {"at": "2026-10-20T09:30:00Z"}

    def test_a_payload_with_no_json_form_is_refused(self):
        with pytest.raises(ValidationError, match="NaN"):
            ThreadMessage(role="user", content={"ratio": float("nan")}, media_type=HITL_MEDIA_TYPE)

    def test_to_wire_omits_an_unset_label(self):
        """A message written before this field existed reads back exactly as it did."""
        wire = ThreadMessage(role="user", content="hello").to_wire()

        assert "media_type" not in wire
        assert list(wire) == ["message_id", "role", "content", "timestamp", "attachments"]

    def test_to_wire_keeps_a_set_label_beside_its_payload(self):
        wire = ThreadMessage(role="assistant", content={"a": 1}, media_type=HITL_MEDIA_TYPE).to_wire()

        assert wire["content"] == {"a": 1}
        assert wire["media_type"] == "application/json"

    def test_to_wire_keeps_an_attachment_s_unset_fields(self):
        """exclude_none would recurse and drop these; the exclusion names one field instead."""
        message = ThreadMessage(role="user", content="see this", attachments=[ThreadAttachment(attachment_id="a1")])

        assert message.to_wire()["attachments"] == [{"attachment_id": "a1", "name": None, "mime_type": None}]

    def test_the_label_sits_between_content_and_timestamp(self):
        """Field order is key order in model_dump_json, and all four recording paths must agree."""
        message = ThreadMessage(role="assistant", content={"a": 1}, media_type=HITL_MEDIA_TYPE)

        assert list(message.model_dump()) == ["message_id", "role", "content", "media_type", "timestamp", "attachments"]

    def test_a_pre_change_message_round_trips(self):
        """Stored JSON written before this change still loads: the new key is simply absent."""
        stored = '{"message_id": "m1", "role": "user", "content": "hi", "timestamp": "2026-01-01T00:00:00Z", "attachments": []}'

        message = ThreadMessage.model_validate_json(stored)

        assert (message.content, message.media_type) == ("hi", None)


class TestThreadPauseAndResume:
    """
    The thread routes carry a pause like every other surface (issue #606).

    Both defects here came from the same widening: `prompt` became optional so a decision can stand
    alone, and this file held a second promptless guard and a hard-coded 200 that no one revisited.
    """

    @pytest.mark.asyncio
    async def test_a_decision_is_recorded_as_its_payload_not_an_empty_message(self, thread_enabled, registered_agent):
        """`prompt` is "" on a resume-only request, which is what used to reach the store."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = ThreadRequestHandler()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(run_id="run-1", decisions=[ResumeDecision(id="i1", status="approved")]),
        )

        await handler._record_user_message(req)

        decision = thread_enabled.get_messages("s1").messages[0]
        assert decision.role == "user"
        assert decision.media_type == HITL_MEDIA_TYPE
        assert decision.content == {
            "resume": {"run_id": "run-1", "decisions": [{"id": "i1", "status": "approved", "message": None, "payload": None}]}
        }

    @pytest.mark.asyncio
    async def test_a_decision_sent_with_words_is_one_message_carrying_both(self, thread_enabled, registered_agent):
        """The words belong to the decision, so they ride in the same message — prompt first."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = ThreadRequestHandler()
        req = BaseRunRequest(
            prompt="Use the card ending 4242 if store credit fails.",
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="i1", payload="Store credit")]),
        )

        await handler._record_user_message(req)

        messages = thread_enabled.get_messages("s1").messages
        assert len([m for m in messages if m.role == "user"]) == 1
        assert list(messages[0].content) == ["prompt", "resume"]
        assert messages[0].content["prompt"] == "Use the card ending 4242 if store credit fails."

    @pytest.mark.asyncio
    async def test_the_three_statuses_are_recorded_identically(self, thread_enabled, registered_agent):
        """The recorder never branches on what a decision meant; rendering that is the client's job."""
        from agentkernel.core.model import ResumeDecision, ResumeSpec

        handler = ThreadRequestHandler()
        for index, status in enumerate(("approved", "denied", "cancelled")):
            req = BaseRunRequest(
                session_id=f"s{index}",
                principal=U1,
                agent=registered_agent.name,
                resume=ResumeSpec(decisions=[ResumeDecision(id="i1", status=status)]),
            )
            await handler._record_user_message(req)

        shapes = [
            (message.role, message.media_type, list(message.content), list(message.content["resume"]))
            for index in range(3)
            for message in [thread_enabled.get_messages(f"s{index}").messages[0]]
        ]
        assert len(set(map(str, shapes))) == 1

    @pytest.mark.asyncio
    async def test_the_queue_route_accepts_a_resume_without_a_prompt(self, thread_enabled, registered_agent):
        """The second guard, in the queue-mode handler — the one the first fix missed."""
        from unittest.mock import AsyncMock, patch

        from agentkernel.core.model import ResumeDecision, ResumeSpec
        from agentkernel.integration.thread.thread_chat import ThreadRequestHandler
        from agentkernel.pipeline.request_handler import RequestHandler

        handler = ThreadRequestHandler()
        req = BaseRunRequest(
            session_id="s1",
            principal=U1,
            agent=registered_agent.name,
            resume=ResumeSpec(decisions=[ResumeDecision(id="i1", status="approved")]),
        )

        with (
            patch.object(ThreadRequestHandler, "_reject_unroutable"),
            patch.object(ThreadRequestHandler, "_record_user_message", AsyncMock()),
            patch.object(RequestHandler, "run_chat", AsyncMock(return_value={"accepted": True})),
        ):
            assert await handler.run_chat(req, _request()) == {"accepted": True}

    @pytest.mark.asyncio
    async def test_the_queue_route_still_rejects_a_request_carrying_neither(self, thread_enabled, registered_agent):
        from agentkernel.integration.thread.thread_chat import ThreadRequestHandler

        handler = ThreadRequestHandler()

        with pytest.raises(HTTPException) as exc:
            await handler.run_chat(BaseRunRequest(session_id="s1", principal=U1, agent=registered_agent.name, prompt=""), _request())

        assert exc.value.status_code == 400
        assert "No prompt provided" in exc.value.detail["error"]
