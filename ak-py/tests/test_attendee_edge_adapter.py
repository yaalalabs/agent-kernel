"""AttendeeEdgeAdapter: one live meeting, audio and chat both ways (no network).

The edge runs on a thread and loop of its own, as it does under ``_EdgeRunner``; deliveries are made from the test's thread, as the
Response Handler makes them.
"""

import asyncio
import base64
import json
import re
import threading
import time

import httpx
import pytest

from agentkernel.core.config import AKConfig
from agentkernel.core.model import AgentReplyText, AgentRequestText, AgentRequestVoice, StreamChunk
from agentkernel.integration.attendee import AttendeeEdgeAdapter
from agentkernel.integration.attendee import adapter as attendee_adapter

SESSION, NONCE = "abc-defg-hij", "nonce-one"


# What Attendee sends, as private builders. The shapes are copied from Attendee v1.105.3 (commit 18c1d679): the webhook envelope
# from bots/tasks/deliver_webhook_task.py, bot.state_change from bots/models.py, chat messages and participant events from
# bots/serializers.py (ChatMessageSerializer, ParticipantEventSerializer), utterances from bots/webhook_payloads.py, and the media
# socket's audio from docs/realtime_audio.md. Ids and names are placeholders.
BOT_ID = "bot_x1y2z3a4b5c6d7e8"
BOT_METADATA = {"ak_session_id": SESSION, "ak_media_nonce": NONCE}
PCM = bytes(range(256)) * 4  # 1024 bytes of PCM16


def _delivery(trigger: str, data: dict, key: str) -> dict:
    return {"idempotency_key": key, "bot_id": BOT_ID, "bot_metadata": dict(BOT_METADATA), "trigger": trigger, "data": data}


def _chat(
    to: str = "everyone",
    text: str = "Hey Max, suggest a name for the project",
    msg_id: str = "msg_aaaaaaaaaaaaaaaa",
    key: str = "77777777-7777-4777-8777-777777777777",
) -> dict:
    data = {
        "id": msg_id,
        "text": text,
        "timestamp_ms": 1796205600000,
        "timestamp": 1796205600,
        "to": to,
        "sender_name": "Dana Guest",
        "sender_uuid": "spaces/abc/devices/1",
        "sender_user_uuid": "users/100",
        "additional_data": {},
    }
    return _delivery("chat_messages.update", data, key)


def _chat_to_the_bot() -> dict:
    return _chat("only_bot", "psst, only for the bot", "msg_bbbbbbbbbbbbbbbb", "88888888-8888-4888-8888-888888888888")


def _participant_event(event_type: str = "join") -> dict:
    data = {
        "id": f"pe_{event_type}",
        "participant_name": "Dana Guest",
        "participant_uuid": "spaces/abc/devices/1",
        "participant_user_uuid": "users/100",
        "participant_is_host": False,
        "event_type": event_type,
        "event_data": {},
        "timestamp_ms": 1796205600000,
    }
    trigger = "participant_events.join_leave" if event_type in ("join", "leave") else "participant_events.speech_start_stop"
    return _delivery(trigger, data, f"key-{event_type}")


def _utterance() -> dict:
    data = {
        "speaker_name": "Dana Guest",
        "speaker_uuid": "spaces/abc/devices/1",
        "speaker_user_uuid": "users/100",
        "speaker_is_host": False,
        "timestamp_ms": 1796205600000,
        "duration_ms": 3200,
        "transcription": {"transcript": "Hey OAK, what did we decide about the launch date?"},
    }
    return _delivery("transcript.update", data, "dddddddd-dddd-4ddd-8ddd-dddddddddddd")


def _mixed_audio(chunk: bytes = PCM, sample_rate: int = 24000, bot_id: str = BOT_ID) -> str:
    """One ``realtime_audio.mixed`` message of the media socket, as the text frame Attendee sends."""
    data = {"chunk": base64.b64encode(chunk).decode(), "timestamp_ms": 1796205600000, "sample_rate": sample_rate}
    return json.dumps({"trigger": "realtime_audio.mixed", "bot_id": bot_id, "data": data})


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the edge")
        time.sleep(0.01)


class _Producer:
    def __init__(self):
        self.calls = []
        self.gate: threading.Event | None = None
        # Set once a send is inside enqueue, held by ``gate``.
        self.in_broker = threading.Event()

    def enqueue(self, adapter_name, request, source=None):
        if self.gate is not None:
            self.in_broker.set()
            self.gate.wait(10)
        self.calls.append({"adapter_name": adapter_name, "request": request, "source": source})

    @property
    def inbound(self):
        return [call["request"] for call in self.calls]

    def voice(self):
        return [r for r in self.inbound if r.requests and isinstance(r.requests[0], AgentRequestVoice)]

    def text(self):
        return [r for r in self.inbound if r.requests and isinstance(r.requests[0], AgentRequestText)]

    def ends(self):
        return [r for r in self.inbound if r.end_session]


class _Client:
    """Stands in for _AttendeeClient: records posts and leaves, can block or fail."""

    def __init__(self):
        self.chats = []
        self.leaves = []
        self.fail = False
        self.block: threading.Event | None = None
        # Set while a leave is in flight; ``leave_gate`` holds it there until set.
        self.leave_started = threading.Event()
        self.leave_gate: threading.Event | None = None

    async def send_chat(self, bot_id, text, to_user_uuid=None):
        if self.block is not None:
            await asyncio.to_thread(self.block.wait, 10)
        if self.fail:
            raise RuntimeError("attendee unreachable")
        self.chats.append((bot_id, text, to_user_uuid))

    async def leave(self, bot_id):
        self.leave_started.set()
        if self.leave_gate is not None:
            await asyncio.to_thread(self.leave_gate.wait, 10)
        if self.fail:
            raise RuntimeError("attendee unreachable")
        self.leaves.append(bot_id)


class _Link:
    """Stands in for ``_MediaLink``: the edge only calls its thread-safe send, clear and close."""

    def __init__(self):
        self.sent: list[str] = []
        self.clears = 0
        self.closed = 0

    def send(self, message):
        self.sent.append(message)

    def clear(self):
        self.clears += 1

    def close(self):
        self.closed += 1


class _Run:
    """An edge started on its own thread and loop, as under ``_EdgeRunner``."""

    def __init__(self, edge: AttendeeEdgeAdapter, producer: _Producer):
        self.edge, self.producer = edge, producer
        edge._init_producer = lambda: setattr(edge, "_producer", producer)
        self.loop = asyncio.new_event_loop()
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.edge.start())
        finally:
            # What asyncio.run does when the edge's start() returns: cancel what is left and close the loop.
            leftover = asyncio.all_tasks(self.loop)
            for task in leftover:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*leftover, return_exceptions=True))
            self.loop.close()
            self.finished.set()

    def start(self) -> "_Run":
        self.thread.start()
        _wait_until(lambda: self.edge.ready)
        return self

    def stop(self):
        if not self.thread.is_alive():
            return
        if self.edge._stop_event is not None and not self.finished.is_set():
            try:
                self.loop.call_soon_threadsafe(self.edge._stop_event.set)
            except RuntimeError:
                pass
        self.thread.join(10)

    def attach(self, link=None) -> "_Link":
        link = link or _Link()
        self.edge.attach_media(link)
        _wait_until(lambda: self.edge._link is link)
        return link


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    # A broker exported in the shell must not receive the edges' frames.
    monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", "in_memory")
    AKConfig._reset()
    yield
    AKConfig._reset()


@pytest.fixture
def make_edge():
    runs: list[_Run] = []

    def make(edge_cls=AttendeeEdgeAdapter, *, started=True, batch_bytes: int | None = None, **kwargs):
        client = kwargs.pop("client", _Client())
        edge = edge_cls(SESSION, client=client, bot_id=kwargs.pop("bot_id", "bot_1"), media_nonce=NONCE, **kwargs)
        if batch_bytes is not None:
            edge._input_batch_bytes = batch_bytes
        run = _Run(edge, _Producer())
        run.client = client
        runs.append(run)
        return run.start() if started else run

    yield make
    for run in runs:
        run.stop()


class TestAudioIn:
    def test_audio_is_batched_to_the_configured_size_and_staged_as_the_meeting(self, make_edge):
        run = make_edge(batch_bytes=2048)

        for _ in range(4):
            run.edge.on_media_message(_mixed_audio())
        _wait_until(lambda: len(run.producer.voice()) == 2)

        first = run.producer.voice()[0]
        assert len(base64.b64decode(first.requests[0].audio_data)) == 2048
        assert (first.user_id, first.namespace, first.session_id) == ("meeting", SESSION, SESSION)
        assert run.producer.calls[0]["adapter_name"] == "attendee"

    def test_with_batching_off_every_message_is_passed_through(self, make_edge):
        run = make_edge(batch_bytes=0)

        run.edge.on_media_message(_mixed_audio(PCM[:100]))
        run.edge.on_media_message(_mixed_audio(PCM[:200]))
        _wait_until(lambda: len(run.producer.voice()) == 2)

        assert [len(base64.b64decode(r.requests[0].audio_data)) for r in run.producer.voice()] == [100, 200]

    def test_the_batched_tail_is_flushed_when_the_socket_detaches(self, make_edge):
        run = make_edge(batch_bytes=4800)
        link = run.attach()

        run.edge.on_media_message(_mixed_audio(PCM[:100]))
        _wait_until(lambda: len(run.edge._batch) == 100)
        assert run.producer.voice() == []
        run.edge.detach_media(link)

        _wait_until(lambda: len(run.producer.voice()) == 1)
        assert len(base64.b64decode(run.producer.voice()[0].requests[0].audio_data)) == 100

    def test_a_wrong_sample_rate_is_dropped_with_one_warning(self, make_edge, caplog):
        run = make_edge(batch_bytes=0)

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            run.edge.on_media_message(_mixed_audio(sample_rate=16000))
            run.edge.on_media_message(_mixed_audio(sample_rate=16000))
            run.edge.on_media_message(_mixed_audio())
            _wait_until(lambda: len(run.producer.voice()) == 1)

        assert caplog.text.count("Dropping Attendee audio at 16000 Hz") == 1

    @pytest.mark.parametrize(
        "text", ["not json", "[1]", json.dumps({"trigger": "something.else", "data": {}}), json.dumps({"trigger": "realtime_audio.mixed"})]
    )
    def test_other_and_malformed_messages_are_skipped(self, make_edge, text):
        run = make_edge(batch_bytes=0)

        run.edge.on_media_message(text)
        run.edge.on_media_message(_mixed_audio())
        _wait_until(lambda: len(run.producer.voice()) == 1)

    def test_the_real_producer_turns_the_meeting_into_a_realtime_attendee_principal_a_grant_matches(self, make_edge, authorization):
        from agentkernel.core.model import Principal
        from agentkernel.identity.authz.factory import AuthorizerFactory
        from agentkernel.integration.adapter.producer import IntegrationProducer
        from agentkernel.pipeline.envelope import QueueName
        from agentkernel.pipeline.transport.in_memory import InMemoryTransport

        InMemoryTransport.reset()
        transport = InMemoryTransport()
        run = make_edge(batch_bytes=0, started=False)
        run.edge._init_producer = lambda: setattr(run.edge, "_producer", IntegrationProducer(transport))
        run.start()

        run.edge.on_media_message(_mixed_audio())
        messages = []
        _wait_until(lambda: messages.extend(transport.create_consumer(QueueName.INPUT).fetch(1, 0.1)) or messages)
        principal = Principal.model_validate(json.loads(messages[0].body)["principal"])

        assert (principal.provider, principal.subject, principal.namespace) == ("realtime:attendee", "meeting", SESSION)
        authorization(grants=[{"subjects": "provider:realtime:attendee", "agents": "*", "level": "read"}])
        assert asyncio.run(AuthorizerFactory.get().agent_level(principal, "any-agent")) is not None
        assert asyncio.run(AuthorizerFactory.get().agent_level(Principal.anonymous(), "any-agent")) is None
        # Stopped before the reset: stopping sends the end-of-session control, which must not stay queued for later tests.
        run.stop()
        InMemoryTransport.reset()


class TestChatIn:
    def test_a_chat_to_everyone_is_staged_as_typed_text_from_the_sender(self, make_edge):
        run = make_edge()
        message = _chat()

        run.edge.on_meeting_event(message["trigger"], message["data"], message["idempotency_key"])
        _wait_until(lambda: len(run.producer.text()) == 1)

        staged = run.producer.text()[0]
        assert staged.requests[0].prompt == "Hey Max, suggest a name for the project"
        assert (staged.user_id, staged.namespace) == (message["data"]["sender_uuid"], SESSION)
        assert staged.request_id == f"attendee-chat-{message['data']['id']}"

    def test_a_redelivered_chat_has_the_same_request_id_so_the_transport_can_drop_it(self, make_edge):
        run = make_edge()
        message = _chat()

        for key in ("delivery-1", "delivery-2"):
            run.edge.on_meeting_event(message["trigger"], message["data"], key)
        _wait_until(lambda: len(run.producer.text()) == 2)

        assert len({r.request_id for r in run.producer.text()}) == 1

    def test_a_chat_with_no_id_falls_back_to_the_delivery_id(self, make_edge):
        run = make_edge()
        data = {**_chat()["data"], "id": ""}

        run.edge.on_meeting_event("chat_messages.update", data, "delivery-9")
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].request_id == "attendee-chat-delivery-9"

    def test_the_edges_own_chat_post_is_skipped_if_attendee_echoes_it(self, make_edge):
        run = make_edge()
        message = _chat()

        asyncio.run(run.edge.send_chat(message["data"]["text"]))
        run.edge.on_meeting_event(message["trigger"], message["data"], "d1")
        run.edge.on_meeting_event(message["trigger"], {**message["data"], "text": "something else"}, "d2")
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].requests[0].prompt == "something else"

    def test_an_echo_is_skipped_once_so_a_participant_typing_the_same_text_is_still_heard(self, make_edge):
        run = make_edge()
        message = _chat(text="Yes")

        asyncio.run(run.edge.send_chat("Yes"))
        run.edge.on_meeting_event(message["trigger"], message["data"], "d1")  # Attendee's echo of the bot's post
        run.edge.on_meeting_event(message["trigger"], {**message["data"], "id": "msg_later"}, "d2")  # a participant's "Yes"
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].request_id == "attendee-chat-msg_later"

    def test_a_post_attendee_refuses_leaves_no_echo_marker_so_a_participant_typing_it_is_heard(self, make_edge):
        class _Refusing(_Client):
            async def send_chat(self, bot_id, text, to_user_uuid=None):
                request = httpx.Request("POST", "http://attendee:8000/api/v1/bots/bot_1/send_chat_message")
                raise httpx.HTTPStatusError("refused", request=request, response=httpx.Response(400, request=request))

        run = make_edge(client=_Refusing())
        message = _chat(text="Yes")

        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(run.edge.send_chat("Yes"))
        run.edge.on_meeting_event(message["trigger"], message["data"], "d1")  # a participant's "Yes", no echo came
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].requests[0].prompt == "Yes"

    def test_a_post_never_sent_for_a_blank_recipient_leaves_no_echo_marker(self, make_edge):
        class _Blank(_Client):
            async def send_chat(self, bot_id, text, to_user_uuid=None):
                raise ValueError("to_user_uuid is blank")

        run = make_edge(client=_Blank())
        message = _chat(text="Yes")

        with pytest.raises(ValueError):
            asyncio.run(run.edge.send_chat("Yes", to_user_uuid=""))
        run.edge.on_meeting_event(message["trigger"], message["data"], "d1")
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].requests[0].prompt == "Yes"

    def test_empty_chat_is_skipped(self, make_edge):
        run = make_edge()

        run.edge.on_meeting_event("chat_messages.update", {**_chat()["data"], "text": "  "}, "d")
        run.edge.on_meeting_event("chat_messages.update", _chat()["data"], "d")
        _wait_until(lambda: len(run.producer.text()) == 1)

    @pytest.mark.parametrize("to", ["only_bot", "something_new", None])
    def test_a_private_message_goes_to_the_hook_and_is_not_staged(self, make_edge, to):
        seen = []

        class _Edge(AttendeeEdgeAdapter):
            async def on_private_chat(self, message):
                seen.append(message)

        run = make_edge(_Edge)
        data = {**_chat_to_the_bot()["data"], "to": to}

        run.edge.on_meeting_event("chat_messages.update", data, "d")
        _wait_until(lambda: len(seen) == 1)
        time.sleep(0.1)

        assert seen == [data]
        assert run.producer.text() == []

    def test_a_full_staging_queue_drops_with_a_warning(self, make_edge, monkeypatch, caplog):
        monkeypatch.setattr(attendee_adapter, "MAX_PENDING_REQUESTS", 2)
        run = make_edge(batch_bytes=0, started=False)
        run.producer.gate = threading.Event()
        run.start()

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            for _ in range(8):
                run.edge.on_media_message(_mixed_audio())
            _wait_until(lambda: "queue is full" in caplog.text)
        run.producer.gate.set()

        assert f"Realtime input queue is full for session {SESSION}; dropping a frame" in caplog.text


class TestOpening:
    def test_the_opening_is_staged_once_on_the_first_attach_as_the_meeting(self, make_edge):
        run = make_edge()
        run.attach()
        _wait_until(lambda: len(run.producer.text()) == 1)

        run.attach()  # a reconnect
        time.sleep(0.1)

        (opening,) = run.producer.text()
        assert opening.requests[0].prompt == "You just joined the meeting. Say a very short hello."
        assert (opening.user_id, opening.namespace) == ("meeting", SESSION)

    def test_a_recovered_edge_does_not_open_the_call_again(self, make_edge):
        run = make_edge(recovered=True)
        run.attach()
        time.sleep(0.1)

        assert run.producer.text() == []

    def test_nothing_is_staged_before_a_socket_connects(self, make_edge):
        run = make_edge()
        time.sleep(0.1)

        assert run.producer.calls == []

    def test_none_sends_nothing(self, make_edge):
        class _Silent(AttendeeEdgeAdapter):
            def opening_prompt(self, participant_identity):
                return None

        run = make_edge(_Silent)
        run.attach()
        time.sleep(0.1)

        assert run.producer.text() == []

    def test_the_opening_can_be_changed(self, make_edge):
        class _Greeter(AttendeeEdgeAdapter):
            def opening_prompt(self, participant_identity):
                return f"Greet the {participant_identity}"

        run = make_edge(_Greeter)
        run.attach()
        _wait_until(lambda: len(run.producer.text()) == 1)

        assert run.producer.text()[0].requests[0].prompt == "Greet the meeting"


class TestAudioOut:
    def test_an_audio_delta_becomes_one_bot_output_message(self, make_edge):
        run = make_edge()
        link = run.attach()
        encoded = base64.b64encode(b"\x01" * 4800).decode()  # one whole 100 ms piece

        asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "audio_delta", "message_id": "m", "content": encoded}), {}))

        # The shape of docs/realtime_audio.md, "Incoming Audio" (what Agent Kernel sends the bot).
        assert [json.loads(m) for m in link.sent] == [{"trigger": "realtime_audio.bot_output", "data": {"chunk": encoded, "sample_rate": 24000}}]

    def test_audio_with_no_socket_is_dropped_without_an_error(self, make_edge):
        run = make_edge()
        encoded = base64.b64encode(b"\x01" * 4800).decode()  # one whole 100 ms piece, so it reaches the send, not the carry

        asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "audio_delta", "message_id": "m", "content": encoded}), {}))

        assert not run.edge._audio_carry

    def test_an_interrupt_clears_the_outbox_and_the_turn_posts_nothing(self, make_edge):
        run = make_edge()
        link = run.attach()

        async def turn():
            await run.edge.deliver_chunk(StreamChunk(event={"type": "text_delta", "message_id": "m", "content": "Hello"}), {})
            await run.edge.deliver_chunk(StreamChunk(event={"type": "interrupt"}), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})

        asyncio.run(turn())
        time.sleep(0.2)

        assert link.clears >= 2
        assert run.client.chats == []

    def test_a_finished_turn_posts_its_text_to_the_chat_once(self, make_edge):
        run = make_edge()

        async def turn():
            await run.edge.deliver_chunk(StreamChunk(event={"type": "text_delta", "message_id": "m", "content": "How about "}), {})
            await run.edge.deliver_chunk(StreamChunk(event={"type": "text_delta", "message_id": "m", "content": "Nova?"}), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})

        asyncio.run(turn())

        _wait_until(lambda: run.client.chats)
        time.sleep(0.1)
        assert run.client.chats == [("bot_1", "How about Nova?", None)]

    def test_the_chat_post_never_blocks_deliver_chunk(self, make_edge):
        run = make_edge()
        run.client.block = threading.Event()
        on_edge_loop = []
        original = run.client.send_chat

        async def recording(*args, **kwargs):
            on_edge_loop.append(asyncio.get_running_loop() is run.loop)
            await original(*args, **kwargs)

        run.client.send_chat = recording

        async def turn():
            await run.edge.deliver_chunk(StreamChunk(event={"type": "text_delta", "message_id": "m", "content": "Hi"}), {})
            started = time.monotonic()
            await run.edge.deliver_chunk(StreamChunk(done=True), {})
            return time.monotonic() - started

        assert asyncio.run(turn()) < 1.0  # the post is still waiting on `block`
        _wait_until(lambda: on_edge_loop)
        run.client.block.set()
        _wait_until(lambda: run.client.chats)

        assert on_edge_loop == [True]

    def test_an_overridden_publish_transcript_posts_nothing(self, make_edge):
        class _Quiet(AttendeeEdgeAdapter):
            async def publish_transcript(self, text):
                return None

        run = make_edge(_Quiet)

        async def turn():
            await run.edge.deliver_chunk(StreamChunk(event={"type": "text_delta", "message_id": "m", "content": "Hi"}), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})
            await run.edge.deliver(AgentReplyText(response="reply", prompt=""), {})
            await run.edge.deliver_error("boom", {})

        asyncio.run(turn())
        time.sleep(0.2)

        assert run.client.chats == []

    def test_a_reply_is_posted_and_an_error_chunk_posts_only_the_generic_message_and_logs_no_raw_text(self, make_edge, caplog):
        run = make_edge()

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            asyncio.run(run.edge.deliver(AgentReplyText(response="the reply", prompt=""), {}))
            asyncio.run(run.edge.deliver_chunk(StreamChunk(error="boom: provider said sk-secret-ish detail"), {}))
            _wait_until(lambda: len(run.client.chats) == 2)

        assert sorted(text for _, text, _ in run.client.chats) == sorted(["the reply", AttendeeEdgeAdapter.ERROR_MESSAGE])
        assert "sk-secret-ish" not in " ".join(text for _, text, _ in run.client.chats)
        # The realtime connection logs the raw error where it happened; the edge repeats it nowhere.
        assert "sk-secret-ish" not in caplog.text
        assert f"Realtime error in session {SESSION}" in caplog.text

    def test_a_failed_chat_post_is_logged_and_the_edge_keeps_running(self, make_edge, caplog):
        run = make_edge()
        run.client.fail = True

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            asyncio.run(run.edge.deliver_error("boom", {}))
            _wait_until(lambda: "Could not post to the meeting chat" in caplog.text)

        assert "attendee unreachable" not in caplog.text  # the exception type is logged, not its message
        assert not run.edge.ending

    def test_a_handoff_is_logged_only(self, make_edge):
        run = make_edge()
        link = run.attach()

        asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "agent_changed", "agent": "second"}), {}))

        assert link.sent == []


PIECE = 4800  # 100 ms of PCM16 mono at 24 kHz: Attendee v1.105.3's piece size


def delta(nbytes: int, fill: int = 1) -> StreamChunk:
    content = base64.b64encode(bytes([fill]) * nbytes).decode()
    return StreamChunk(event={"type": "audio_delta", "message_id": "m", "content": content})


def sent_audio(link) -> list[bytes]:
    return [base64.b64decode(json.loads(m)["data"]["chunk"]) for m in link.sent]


class TestAudioAlignment:
    """Attendee cuts audio into 100 ms pieces and drops a leftover when the next audio is >150 ms later: send whole pieces only."""

    def test_250_ms_deltas_are_sent_as_whole_pieces_and_nothing_is_lost(self, make_edge):
        run = make_edge()
        link = run.attach()
        delta_bytes = 12000  # 250 ms

        async def turn():
            for _ in range(8):
                await run.edge.deliver_chunk(delta(delta_bytes), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})

        asyncio.run(turn())

        pieces = sent_audio(link)
        assert all(len(p) % PIECE == 0 for p in pieces)
        assert sum(len(p) for p in pieces) == 8 * delta_bytes  # 2 s: a whole number of pieces, so no padding was needed
        assert b"".join(pieces) == b"\x01" * (8 * delta_bytes)

    def test_the_remainder_is_carried_into_the_next_delta_in_order(self, make_edge):
        run = make_edge()
        link = run.attach()

        async def turn():
            await run.edge.deliver_chunk(delta(7000, 1), {})  # 1 piece + 2200 carried
            await run.edge.deliver_chunk(delta(7000, 2), {})  # 2200 + 7000 = 9200 -> 1 piece + 4400 carried

        asyncio.run(turn())

        pieces = sent_audio(link)
        assert [len(p) for p in pieces] == [4800, 4800]
        assert pieces[0] == b"\x01" * 4800
        assert pieces[1] == b"\x01" * 2200 + b"\x02" * 2600
        assert run.edge._audio_carry == bytearray(b"\x02" * 4400)

    def test_a_delta_shorter_than_a_piece_sends_nothing_yet(self, make_edge):
        run = make_edge()
        link = run.attach()

        asyncio.run(run.edge.deliver_chunk(delta(1000), {}))

        assert link.sent == []

    def test_the_last_remainder_is_padded_with_silence_at_the_end_of_the_turn(self, make_edge):
        run = make_edge()
        link = run.attach()

        async def turn():
            await run.edge.deliver_chunk(delta(7000), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})

        asyncio.run(turn())

        pieces = sent_audio(link)
        assert [len(p) for p in pieces] == [4800, 4800]
        assert pieces[1] == b"\x01" * 2200 + b"\x00" * 2600
        assert run.edge._audio_carry == bytearray()

    def test_a_done_chunk_that_carries_the_last_delta_is_aligned_too(self, make_edge):
        run = make_edge()
        link = run.attach()

        asyncio.run(run.edge.deliver_chunk(delta(7000).model_copy(update={"done": True}), {}))

        assert [len(p) % PIECE for p in sent_audio(link)] == [0, 0]

    def test_an_interrupt_drops_the_carry_and_the_next_turn_starts_clean(self, make_edge):
        run = make_edge()
        link = run.attach()

        async def turns():
            await run.edge.deliver_chunk(delta(7000, 1), {})
            await run.edge.deliver_chunk(StreamChunk(event={"type": "interrupt"}), {})
            await run.edge.deliver_chunk(StreamChunk(done=True), {})
            await run.edge.deliver_chunk(delta(4800, 3), {})

        asyncio.run(turns())

        pieces = sent_audio(link)
        assert pieces == [b"\x01" * 4800, b"\x03" * 4800]  # the interrupted turn's 2200-byte remainder never reached the next turn

    def test_an_error_drops_the_carry(self, make_edge):
        run = make_edge()
        run.attach()

        async def turns():
            await run.edge.deliver_chunk(delta(7000), {})
            await run.edge.deliver_chunk(StreamChunk(error="boom"), {})

        asyncio.run(turns())

        assert run.edge._audio_carry == bytearray()

    def test_the_constants_name_attendees_numbers(self):
        assert (AttendeeEdgeAdapter.ATTENDEE_PIECE_MS, AttendeeEdgeAdapter.ATTENDEE_LEFTOVER_DISCARD_MS) == (100, 150)


class TestMediaLink:
    def test_a_full_outbox_drops_on_the_links_loop_with_one_warning_per_stall(self, caplog):
        class _Socket:
            def __init__(self):
                self.sent = []
                self.release = asyncio.Event()

            async def send_text(self, message):
                await self.release.wait()
                self.sent.append(message)

            async def close(self, code=1000):
                pass

            async def receive(self):
                await asyncio.sleep(3600)

        async def scenario():
            socket = _Socket()
            link = AttendeeEdgeAdapter._MediaLink(socket, 4)
            pump = asyncio.ensure_future(link.pump(lambda text: None))
            with caplog.at_level("WARNING", logger="ak.integration.attendee"):
                threads = [threading.Thread(target=link.send, args=(f"m{i}",)) for i in range(12)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                await asyncio.sleep(0.1)
                assert caplog.text.count("is not keeping up") == 1
                socket.release.set()
                await asyncio.sleep(0.2)
            link.close()
            await asyncio.wait_for(pump, 5)
            return socket, link

        socket, link = asyncio.run(scenario())

        assert caplog.text.count("is not keeping up") == 1
        assert "caught up after dropping" in caplog.text
        assert 0 < len(socket.sent) < 12

    def test_clear_empties_what_is_waiting(self):
        async def scenario():
            class _Socket:
                async def send_text(self, message):
                    await asyncio.sleep(3600)

                async def close(self, code=1000):
                    pass

                async def receive(self):
                    await asyncio.sleep(3600)

            link = AttendeeEdgeAdapter._MediaLink(_Socket(), 16)
            for i in range(5):
                link.send(f"m{i}")
            await asyncio.sleep(0.05)
            link.clear()
            await asyncio.sleep(0.05)
            return link._outbox.qsize()

        assert asyncio.run(scenario()) == 0


class _Recording(AttendeeEdgeAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.events = []
        self.raise_in = set()

    async def _record(self, name, value):
        self.events.append((name, value, asyncio.get_running_loop()))
        if name in self.raise_in:
            raise ValueError("user code failed")

    async def on_input_transcript(self, text):
        await self._record("transcript", text)

    async def on_participant_joined(self, participant):
        await self._record("joined", participant)

    async def on_participant_left(self, participant):
        await self._record("left", participant)

    async def on_speech_started(self, participant):
        await self._record("speech_started", participant)

    async def on_speech_stopped(self, participant):
        await self._record("speech_stopped", participant)


class TestMeetingEvents:
    @pytest.mark.parametrize(
        ("event_type", "hook"),
        [
            ("join", "joined"),
            ("leave", "left"),
            ("speech_start", "speech_started"),
            ("speech_stop", "speech_stopped"),
        ],
    )
    def test_each_event_reaches_its_hook_on_the_edges_loop(self, make_edge, event_type, hook):
        run = make_edge(_Recording)
        message = _participant_event(event_type)

        run.edge.on_meeting_event(message["trigger"], message["data"], message["idempotency_key"])
        _wait_until(lambda: run.edge.events)

        assert run.edge.events[0][:2] == (hook, message["data"])

    def test_a_re_sent_participant_event_runs_its_hook_once(self, make_edge):
        """Attendee retries a failed delivery with the same idempotency key; the hook must not see one join twice."""
        run = make_edge(_Recording)
        join, leave = _participant_event("join"), _participant_event("leave")

        run.edge.on_meeting_event(join["trigger"], join["data"], "delivery-1")
        run.edge.on_meeting_event(join["trigger"], join["data"], "delivery-1")
        run.edge.on_meeting_event(leave["trigger"], leave["data"], "delivery-2")  # handled after the re-send, in order
        _wait_until(lambda: [event[0] for event in run.edge.events] == ["joined", "left"])
        assert run.edge.events[0][2] is run.loop

    def test_a_raising_hook_is_logged_and_the_edge_keeps_running(self, make_edge, caplog):
        run = make_edge(_Recording)
        run.edge.raise_in = {"joined"}
        message = _participant_event("join")

        with caplog.at_level("ERROR", logger="ak.integration.attendee"):
            run.edge.on_meeting_event(message["trigger"], message["data"], "d")
            _wait_until(lambda: "on_participant_joined failed" in caplog.text)

        assert SESSION in caplog.text
        assert not run.edge.ending
        run.edge.on_meeting_event("participant_events.join_leave", _participant_event("leave")["data"], "d2")
        _wait_until(lambda: any(name == "left" for name, *_ in run.edge.events))

    def test_events_before_the_edge_started_are_dropped_at_debug(self, make_edge, caplog):
        run = make_edge(_Recording, started=False)

        with caplog.at_level("DEBUG", logger="ak.integration.attendee"):
            run.edge.on_meeting_event("participant_events.join_leave", _participant_event("join")["data"], "d")

        assert "the edge has not started" in caplog.text
        assert run.edge.events == []

    def test_unknown_event_types_do_nothing(self, make_edge):
        run = make_edge(_Recording)

        run.edge.on_meeting_event("participant_events.join_leave", {"event_type": "update"}, "d")
        run.edge.on_meeting_event("participant_events.join_leave", _participant_event("join")["data"], "d2")
        _wait_until(lambda: len(run.edge.events) == 1)


class TestWhatWasSaid:
    def test_an_input_transcript_reaches_the_hook_on_the_edges_loop_and_never_blocks_deliver_chunk(self, make_edge):
        gate = threading.Event()

        class _Slow(_Recording):
            async def on_input_transcript(self, text):
                await self._record("transcript", text)
                await asyncio.to_thread(gate.wait, 10)

        run = make_edge(_Slow)

        started = time.monotonic()
        asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "input_transcript", "message_id": "m", "content": "Hey Max, hello"}), {}))
        elapsed = time.monotonic() - started
        _wait_until(lambda: run.edge.events)
        gate.set()

        assert elapsed < 1.0
        assert run.edge.events[0][:2] == ("transcript", "Hey Max, hello")
        assert run.edge.events[0][2] is run.loop

    def test_a_raising_override_is_logged_against_the_session(self, make_edge, caplog):
        run = make_edge(_Recording)
        run.edge.raise_in = {"transcript"}

        with caplog.at_level("ERROR", logger="ak.integration.attendee"):
            asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "input_transcript", "message_id": "m", "content": "hi"}), {}))
            _wait_until(lambda: "on_input_transcript failed" in caplog.text)

        assert SESSION in caplog.text
        assert not run.edge.ending

    def test_by_default_it_does_nothing(self, make_edge):
        run = make_edge()

        asyncio.run(run.edge.deliver_chunk(StreamChunk(event={"type": "input_transcript", "message_id": "m", "content": "hi"}), {}))
        time.sleep(0.1)

        assert run.producer.calls == []


class TestPrompt:
    def test_prompt_from_another_thread_stages_typed_text_as_the_meeting(self, make_edge):
        run = make_edge()

        thread = threading.Thread(target=run.edge.prompt, args=("Answer briefly.",))
        thread.start()
        thread.join()
        _wait_until(lambda: len(run.producer.text()) == 1)

        staged = run.producer.text()[0]
        assert staged.requests[0].prompt == "Answer briefly."
        assert (staged.user_id, staged.namespace, staged.session_id) == ("meeting", SESSION, SESSION)

    def test_empty_text_is_ignored(self, make_edge):
        run = make_edge()

        run.edge.prompt("")
        run.edge.prompt("   ")
        time.sleep(0.1)

        assert run.producer.text() == []

    def test_before_the_edge_started_it_is_dropped_with_a_warning(self, make_edge, caplog):
        run = make_edge(started=False)

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            run.edge.prompt("Answer briefly.")

        assert "Dropped a prompt" in caplog.text

    def test_while_ending_it_is_dropped_with_a_warning(self, make_edge, caplog):
        run = make_edge()
        run.loop.call_soon_threadsafe(run.edge._stop_event.set)
        _wait_until(lambda: run.edge.ending)

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            run.edge.prompt("Answer briefly.")

        assert "Dropped a prompt" in caplog.text


class _NameCalledEdge(AttendeeEdgeAdapter):
    """The example's use case, on the two hook points: answer only when the agent's name is said."""

    NAME_CALLED = re.compile(r"\bmax\b", re.IGNORECASE)

    async def on_input_transcript(self, text: str) -> None:
        if self.NAME_CALLED.search(text):
            self.prompt(f'You were just addressed in the meeting: "{text}". Answer briefly.')


class TestNameCalledUseCase:
    def test_it_prompts_when_the_name_is_heard_and_not_otherwise(self, make_edge):
        run = make_edge(_NameCalledEdge)

        async def heard(text):
            await run.edge.deliver_chunk(StreamChunk(event={"type": "input_transcript", "message_id": "m", "content": text}), {})

        asyncio.run(heard("Let's talk about the roadmap"))
        asyncio.run(heard("Hey Max, suggest a name for the project"))
        _wait_until(lambda: len(run.producer.text()) == 1)
        time.sleep(0.1)

        (prompted,) = run.producer.text()
        assert "Hey Max, suggest a name for the project" in prompted.requests[0].prompt
        assert prompted.user_id == "meeting"


class TestEnd:
    def test_leave_from_another_thread_calls_attendee_stops_the_edge_and_sends_the_end_once(self, make_edge):
        run = make_edge()

        thread = threading.Thread(target=lambda: asyncio.run(run.edge.leave()))
        thread.start()
        thread.join()
        _wait_until(run.finished.is_set)

        assert run.client.leaves == ["bot_1"]
        assert len(run.producer.ends()) == 1

    def test_leave_stops_the_edge_even_when_attendee_is_unreachable(self, make_edge, caplog):
        run = make_edge()
        run.client.fail = True

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            asyncio.run(run.edge.leave())
            _wait_until(run.finished.is_set)

        assert "Could not make the Attendee bot leave" in caplog.text
        assert len(run.producer.ends()) == 1

    def test_without_a_bot_id_send_chat_and_leave_raise(self, make_edge):
        run = make_edge(bot_id=None)

        with pytest.raises(RuntimeError, match="bot id"):
            asyncio.run(run.edge.send_chat("hi"))
        with pytest.raises(RuntimeError, match="bot id"):
            asyncio.run(run.edge.leave())

    def test_stop_sends_the_end_of_session_control_once_behind_the_staged_input(self, make_edge):
        run = make_edge(batch_bytes=0)
        run.edge.on_media_message(_mixed_audio())
        _wait_until(lambda: len(run.producer.voice()) == 1)

        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
        _wait_until(run.finished.is_set)

        assert [bool(r.end_session) for r in run.producer.inbound] == [False, True]

    def test_a_stop_and_a_leave_at_once_share_one_release_and_the_end_never_passes_a_frame_being_sent(self, make_edge):
        """The host's stop() waits for a frame stuck in the broker while leave() sets the stop event, so start() releases too."""
        run = make_edge(batch_bytes=0)
        run.producer.gate = threading.Event()
        run.edge.on_media_message(_mixed_audio())
        assert run.producer.in_broker.wait(3)  # the sender holds the frame, blocked in the broker

        stopping = asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop)
        run.loop.call_soon_threadsafe(run.edge._stop_event.set)  # what leave() does
        time.sleep(0.2)
        run.producer.gate.set()
        stopping.result(5)
        _wait_until(run.finished.is_set)

        assert [bool(r.end_session) for r in run.producer.inbound] == [False, True]

    def test_a_send_stuck_in_the_broker_holds_the_edges_thread_until_it_finishes(self, monkeypatch):
        """The edge's runner ends only once its last send has: a new edge for the session starts after it, so a late
        end-of-session control from this join can never close the connection the next join of the meeting uses."""
        monkeypatch.setattr(AttendeeEdgeAdapter, "SESSION_END_TIMEOUT_SECONDS", 0.2)
        edge = AttendeeEdgeAdapter(SESSION, client=_Client(), bot_id="bot_1", media_nonce=NONCE)
        edge._input_batch_bytes = 0
        producer = _Producer()
        producer.gate = threading.Event()
        edge._init_producer = lambda: setattr(edge, "_producer", producer)
        ended = threading.Event()

        def run():
            asyncio.run(edge.start())
            ended.set()

        threading.Thread(target=run, daemon=True).start()
        try:
            _wait_until(lambda: edge.ready)
            edge.on_media_message(_mixed_audio())
            assert producer.in_broker.wait(3)
            edge._loop.call_soon_threadsafe(edge._stop_event.set)

            assert not ended.wait(0.6)  # the drain gave up, but the send is still in the broker
            producer.gate.set()
            assert ended.wait(3)
            assert producer.ends() == []  # the control would have passed the stuck frame
        finally:
            producer.gate.set()

    def test_stop_closes_the_media_link(self, make_edge):
        run = make_edge()
        link = run.attach()

        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
        _wait_until(run.finished.is_set)

        assert link.closed >= 1

    def test_the_watchdog_leaves_after_the_grace_with_no_socket(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.2)
        run = make_edge()

        _wait_until(run.finished.is_set)

        assert run.client.leaves == ["bot_1"]
        assert len(run.producer.ends()) == 1

    def test_a_socket_that_reattaches_in_time_keeps_the_call(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.4)
        run = make_edge()
        link = run.attach()
        run.edge.detach_media(link)
        _wait_until(lambda: run.edge._link is None)

        time.sleep(0.2)
        run.attach()
        time.sleep(0.6)

        assert not run.finished.is_set()
        assert run.client.leaves == []

    def test_the_watchdog_counts_from_each_detach(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.3)
        run = make_edge()
        link = run.attach()
        time.sleep(0.5)
        assert not run.finished.is_set()  # a socket is attached: no countdown

        run.edge.detach_media(link)
        _wait_until(run.finished.is_set)

        assert run.client.leaves == ["bot_1"]

    def test_a_socket_attaching_while_the_watchdog_leaves_does_not_cancel_the_leave(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.2)
        run = make_edge(started=False)
        run.client.leave_gate = threading.Event()
        run.start()
        assert run.client.leave_started.wait(5)

        run.attach()  # Attendee's last reconnect lands while the leave is in flight
        run.client.leave_gate.set()
        _wait_until(run.finished.is_set)

        assert run.client.leaves == ["bot_1"]

    def test_a_watchdog_with_no_bot_id_still_ends_the_edge(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.2)
        run = make_edge(bot_id=None)

        _wait_until(run.finished.is_set)

    def test_a_second_link_closes_the_first(self, make_edge):
        run = make_edge()
        first = run.attach()
        second = run.attach()

        assert first.closed == 1
        assert second.closed == 0
        assert run.edge._link is second

    def test_audio_read_from_a_replaced_link_is_dropped(self, make_edge):
        run = make_edge(batch_bytes=0)
        first = run.attach()
        second = run.attach()

        run.edge.on_media_message(_mixed_audio(), first)
        run.edge.on_media_message(_mixed_audio(), second)
        _wait_until(lambda: len(run.producer.voice()) >= 1)
        time.sleep(0.1)

        assert len(run.producer.voice()) == 1

    def test_audio_read_from_a_link_the_ending_edge_refused_is_dropped(self, make_edge):
        run = make_edge(batch_bytes=0)
        run.edge._stopping = True  # stop() has begun; the end control is not sent yet
        link = _Link()
        run.edge.attach_media(link)
        run.edge.on_media_message(_mixed_audio(), link)
        _wait_until(lambda: link.closed >= 1)
        time.sleep(0.1)

        assert run.producer.voice() == []

    def test_an_edge_built_with_no_join_recorded_ends_at_once(self):
        """The join's stop webhook came while the host was building this edge: it must not hold the session for the next join."""
        edge = AttendeeEdgeAdapter(SESSION, client=_Client(), bot_id=None, media_nonce=None)
        producer = _Producer()
        edge._init_producer = lambda: setattr(edge, "_producer", producer)

        asyncio.run(asyncio.wait_for(edge.start(), 2))

        assert producer.calls == []
        assert not edge.ready

    def test_a_late_detach_of_a_replaced_link_leaves_the_new_one(self, make_edge):
        run = make_edge()
        first = run.attach()
        second = run.attach()

        run.edge.detach_media(first)
        time.sleep(0.1)

        assert run.edge._link is second

    def test_a_link_attached_to_an_ending_edge_is_closed(self, make_edge):
        run = make_edge()
        run.loop.call_soon_threadsafe(run.edge._stop_event.set)
        _wait_until(lambda: run.edge.ending)
        link = _Link()

        run.edge.attach_media(link)

        _wait_until(lambda: link.closed == 1)


class _Utterances(AttendeeEdgeAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.utterances = []
        self.fail = False

    async def on_utterance(self, utterance):
        self.utterances.append((utterance, asyncio.get_running_loop()))
        if self.fail:
            raise ValueError("user code failed")


class TestOnUtterance:
    def test_the_payload_reaches_the_hook_as_sent_on_the_edges_loop(self, make_edge):
        run = make_edge(_Utterances)
        message = _utterance()

        run.edge.on_meeting_event(message["trigger"], message["data"], message["idempotency_key"])
        _wait_until(lambda: run.edge.utterances)

        utterance, loop = run.edge.utterances[0]
        assert utterance == message["data"]
        assert loop is run.loop
        assert utterance["speaker_name"] == "Dana Guest" and utterance["transcription"]["transcript"].startswith("Hey OAK")

    def test_a_resent_delivery_is_dropped_and_a_new_one_is_not(self, make_edge):
        run = make_edge(_Utterances)
        message = _utterance()

        for key in ("delivery-1", "delivery-1", "delivery-2"):
            run.edge.on_meeting_event(message["trigger"], message["data"], key)
        _wait_until(lambda: len(run.edge.utterances) == 2)
        time.sleep(0.1)

        assert len(run.edge.utterances) == 2

    def test_the_dedupe_memory_is_bounded(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "EVENT_DEDUP_MEMORY", 2)
        run = make_edge(_Utterances)
        data = _utterance()["data"]

        for key in ("a", "b", "c", "a"):  # "a" was forgotten by the time it comes again
            run.edge.on_meeting_event("transcript.update", data, key)
        _wait_until(lambda: len(run.edge.utterances) == 4)

    def test_a_null_transcription_still_calls_the_hook(self, make_edge):
        run = make_edge(_Utterances)
        data = {**_utterance()["data"], "transcription": None}

        run.edge.on_meeting_event("transcript.update", data, "d")
        _wait_until(lambda: run.edge.utterances)

        assert run.edge.utterances[0][0]["transcription"] is None

    def test_a_raising_override_is_logged_and_the_edge_keeps_running(self, make_edge, caplog):
        run = make_edge(_Utterances)
        run.edge.fail = True
        data = _utterance()["data"]

        with caplog.at_level("ERROR", logger="ak.integration.attendee"):
            run.edge.on_meeting_event("transcript.update", data, "d1")
            _wait_until(lambda: "on_utterance failed" in caplog.text)
        run.edge.on_meeting_event("transcript.update", data, "d2")
        _wait_until(lambda: len(run.edge.utterances) == 2)

        assert SESSION in caplog.text
        assert not run.edge.ending

    def test_by_default_it_does_nothing(self, make_edge):
        run = make_edge()
        data = _utterance()["data"]

        run.edge.on_meeting_event("transcript.update", data, "d")
        time.sleep(0.1)

        assert run.producer.calls == []


class _Ending(AttendeeEdgeAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ended = []
        self.snapshots = []
        self.fail = False
        self.sleep = 0.0

    async def on_meeting_ended(self, reason):
        # What was still in place when the hook ran: the link, and the end-of-session control.
        self.snapshots.append((self._link is not None, self._end_sent))
        self.ended.append(reason)
        if self.sleep:
            await asyncio.sleep(self.sleep)
        if self.fail:
            raise ValueError("user code failed")


class TestOnMeetingEnded:
    def test_a_stop_webhook_calls_it_once_with_the_reason_before_anything_is_released(self, make_edge):
        run = make_edge(_Ending)
        link = run.attach()

        run.edge.mark_meeting_over("meeting_ended")
        run.edge.mark_meeting_over("post_processing")  # the next stop-state webhook of the same end: first reason wins
        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["meeting_ended"]
        assert run.edge.snapshots == [(True, False)]  # link still attached, end-of-session control not yet sent
        assert link.closed >= 1
        assert len(run.producer.ends()) == 1

    def test_leave_calls_it_with_leave_requested(self, make_edge):
        run = make_edge(_Ending)

        asyncio.run(run.edge.leave())
        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["leave_requested"]
        assert run.client.leaves == ["bot_1"]

    def test_leave_calls_it_even_when_attendee_is_unreachable(self, make_edge):
        run = make_edge(_Ending)
        run.client.fail = True

        asyncio.run(run.edge.leave())
        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["leave_requested"]

    def test_the_watchdog_calls_it_with_media_lost(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.2)
        run = make_edge(_Ending)

        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["media_lost"]

    def test_the_watchdog_with_no_bot_id_still_calls_it(self, make_edge, monkeypatch):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEDIA_RECONNECT_GRACE_SECONDS", 0.2)
        run = make_edge(_Ending, bot_id=None)

        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["media_lost"]

    def test_a_plain_stop_is_a_process_shutdown_and_does_not_call_it(self, make_edge):
        run = make_edge(_Ending)

        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
        _wait_until(run.finished.is_set)

        assert run.edge.ended == []
        assert len(run.producer.ends()) == 1  # the release still happened

    def test_a_raising_hook_is_logged_and_the_release_goes_on(self, make_edge, caplog):
        run = make_edge(_Ending)
        run.edge.fail = True

        with caplog.at_level("ERROR", logger="ak.integration.attendee"):
            run.edge.mark_meeting_over("meeting_ended")
            asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
            _wait_until(run.finished.is_set)

        assert "on_meeting_ended failed" in caplog.text and SESSION in caplog.text
        assert len(run.producer.ends()) == 1

    def test_a_hook_past_the_timeout_is_cut_short_and_the_release_goes_on(self, make_edge, monkeypatch, caplog):
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEETING_ENDED_HOOK_TIMEOUT_SECONDS", 0.2)
        run = make_edge(_Ending)
        run.edge.sleep = 30

        with caplog.at_level("WARNING", logger="ak.integration.attendee"):
            run.edge.mark_meeting_over("meeting_ended")
            started = time.monotonic()
            asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
            _wait_until(run.finished.is_set)

        assert time.monotonic() - started < 3
        assert "on_meeting_ended took longer" in caplog.text
        assert len(run.producer.ends()) == 1

    def test_a_hook_that_works_on_as_it_is_cancelled_does_not_hold_the_release(self, make_edge, monkeypatch):
        """asyncio.wait_for would wait for the hook's own cleanup; the edge waits only for the bound."""
        monkeypatch.setattr(AttendeeEdgeAdapter, "MEETING_ENDED_HOOK_TIMEOUT_SECONDS", 0.2)

        class _Stubborn(AttendeeEdgeAdapter):
            async def on_meeting_ended(self, reason):
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    await asyncio.sleep(2)  # cleanup that outlasts the bound
                    raise

        run = make_edge(_Stubborn)
        run.edge.mark_meeting_over("meeting_ended")
        started = time.monotonic()
        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)

        assert time.monotonic() - started < 1.5
        assert len(run.producer.ends()) == 1

    def test_the_edge_is_ending_from_the_moment_stop_begins(self, make_edge):
        """While the hook runs the edge reports ending, so the host holds a later join's start instead of dropping it."""
        run = make_edge(_Ending)
        run.edge.sleep = 0.5
        run.edge.mark_meeting_over("meeting_ended")
        _wait_until(lambda: run.edge._meeting_over_reason == "meeting_ended")
        assert not run.edge.ending

        stopping = asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop)
        _wait_until(lambda: run.edge.ended)  # the hook is running

        assert run.edge.ending and not run.edge._end_sent
        stopping.result(5)

    def test_a_raising_hook_logs_its_stack_but_never_its_message_even_at_debug(self, make_edge, caplog):
        run = make_edge(_Ending)
        run.edge.fail = True

        with caplog.at_level("DEBUG", logger="ak.integration.attendee"):
            run.edge.mark_meeting_over("meeting_ended")
            asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
            _wait_until(run.finished.is_set)

        assert "on_meeting_ended failed" in caplog.text and "ValueError" in caplog.text
        assert "in on_meeting_ended" in caplog.text  # the stack is there for debugging
        assert "user code failed" not in caplog.text

    def test_stop_and_start_reaching_it_together_run_it_once_and_the_release_waits(self, make_edge):
        run = make_edge(_Ending)
        run.edge.sleep = 0.3
        run.edge.mark_meeting_over("meeting_ended")
        _wait_until(lambda: run.edge._meeting_over_reason == "meeting_ended")

        # leave() sets the stop event (start() reaches the hook) while the host's stop() reaches it too.
        async def both():
            await asyncio.gather(run.edge.leave(), run.edge.stop())

        asyncio.run_coroutine_threadsafe(both(), run.loop)  # start() ends first and the loop closes under stop(), as under asyncio.run
        _wait_until(run.finished.is_set)

        assert run.edge.ended == ["meeting_ended"]
        assert run.edge.snapshots == [(False, False)]  # no link was attached, and the control had not been sent yet

    def test_by_default_it_does_nothing(self, make_edge):
        run = make_edge()

        run.edge.mark_meeting_over("meeting_ended")
        asyncio.run_coroutine_threadsafe(run.edge.stop(), run.loop).result(5)
        _wait_until(run.finished.is_set)

        assert len(run.producer.ends()) == 1
