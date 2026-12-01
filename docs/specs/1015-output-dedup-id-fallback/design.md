# #1015: Output messages always carry a dedup id, even when the input message has none

When the agent runner sends a reply or a stream chunk to the output queue, it builds the
deduplication id from the input message's id. If the input message has no id, the reply goes out
with none, and the SQS FIFO output queue rejects it. This change makes the runner fall back to the
input message's broker `message_id`, which every transport sets, so a reply always has an id.

## Motivation

- **How the id is built today.** `AgentRunner._send_to_output` takes `source.dedup_id` and adds a
  per-chunk suffix only when it is set (`ak-py/src/agentkernel/pipeline/agent_runner.py:376-378`).
  With no input id, `dedup_id` stays `None`.
- **SQS passes `None` straight through.** `_sqs_dedup_id` returns `None` unchanged
  (`pipeline/transport/sqs.py:141`), so `send_message` goes out without `MessageDeduplicationId`.
- **The output queue cannot accept that.** The ECS output queue is FIFO with content-based
  dedup off (`ak-deployment/ak-aws/containerized/modules/queues/main.tf:45-46`). SQS rejects every
  such send with `InvalidParameterValue`.
- **Turning content-based dedup on is not a fix.** It drops repeated chunks: two `" the"` chunks
  have the same body hash, so SQS discards the second (see the lossy reply in the issue). The
  queue setting stays as is.
- **More than SSE chunks are hit.** Every `_send_to_output` call builds its id the same way:
  - plain replies, sent with no suffix (`agent_runner.py:122`)
  - AG-UI chunks and errors (`agent_runner.py:160`, `:174`, `:180`, `:184`, `:202`, `:204`)
  - stream chunks and the permanent-failure chunk (`agent_runner.py:430`, `:452`)
- **The realtime runner has its own copy of this logic.** Its permanent-failure path uses the same
  `if message.dedup_id else None` pattern (`agent_runner.py:506`).
- **Every transport already sets `message_id` on what it receives.** SQS uses `MessageId`
  (`sqs.py:252`); Kafka, NATS, Pub/Sub, Service Bus and in-memory set their own
  (`kafka.py:281`, `nats.py:199`, `pubsub.py:124`, `servicebus.py:195`, `in_memory.py:54-55`).
  The id is stable across redeliveries of the same message.
- **The happy path is already tested.** `test_reply_sent_from_a_fetched_record_carries_its_dedup_id`
  (`ak-py/tests/test_pipeline_sqs_transport.py:158`, from #870) covers an input that has an id.
  No test covers an input without one.
- **Why the input arrived without an id is unknown.** The producer always sets one
  (`pipeline/producer.py:48`, which defaults it to `request_id`), and the consumer asks for all
  system attributes (`sqs.py:233`). The same code and queue config passed in CI. See Open questions.

## Requirements

### Dedup id fallback in `_send_to_output`

- The base id is `source.dedup_id or source.message_id`.
  - If `source.dedup_id` is set, the output id must be the same as today: `<dedup_id>` or
    `<dedup_id>-<suffix>`. The existing assertions (`"r1"`, `"r1-2-0"`, `"d1-1-0"`, `"d1-4-error"`)
    must still pass.
  - If only `message_id` is set, the output id is `<message_id>` or `<message_id>-<suffix>`.
  - If both are missing, the id stays `None`. No transport leaves `message_id` empty today, so
    this keeps current behaviour and needs no uuid.
- The fallback must be deterministic: the same input message always produces the same output
  ids. That keeps today's guarantee that a redelivered run's plain reply dedups against the first
  one. Chunks stay distinct across retries because of the existing `receive_count` suffix.
- The fallback goes in `_send_to_output` only, so every caller listed in Motivation gets it from
  one place. Callers do not change.
- Length is not a concern: `_sqs_dedup_id` already hashes any id longer than 128 characters
  (`sqs.py:130-143`).

### Realtime permanent-failure path

- `RealtimeAgentRunner.on_permanent_failure` uses the same base id rule
  (`message.dedup_id or message.message_id`) for its `-<receive_count>-error` id
  (`agent_runner.py:506`).

### Leave evidence for the root cause

- `SQSTransportConsumer` logs one WARNING when a message from a FIFO queue (URL ends in `.fifo`)
  arrives without `MessageDeduplicationId`.
  - The log names the queue URL and `MessageId`, and says replies will fall back to the `MessageId`.
  - The next time this happens, the logs record which queue and which message, so the open
    question below can be answered.

### Configuration

- No new configuration. No queue or Terraform change: `content_based_deduplication = false`
  stays on the output queue.

### Tests

- In `ak-py/tests/test_pipeline_sqs_transport.py`, add a regression test next to the #870 test. A
  fetched record with no `MessageDeduplicationId` must produce `send_message` calls that carry
  `<MessageId>` for a plain reply and `<MessageId>-<suffix>` for a chunk.
- In `ak-py/tests/test_pipeline_agent_runner.py`, add a `StreamAgentRunner` test: an input with
  `dedup_id=None` and `message_id="m1"` produces chunk ids `m1-1-0`, `m1-1-1`, and so on.
- Add a test that the WARNING fires for a `.fifo` queue URL and does not fire for a standard queue.

## Non-goals

- **Finding the root cause of the missing input id.** This change makes the runner tolerate it and
  logs when it happens. The cause is tracked as an open question.
- **The serverless Lambda runner's copy of this logic** (`deployment/aws/serverless/akagentrunner.py:332-333`).
  Serverless queues can be standard (`fifo_queue` is a variable there), and a standard queue
  returns no dedup id but does return a `MessageId`. Applying the same fallback would send a dedup
  id to a standard queue, which SQS rejects. See Open questions.
- **Other output senders.** Realtime connection chunks use a fresh uuid
  (`realtime/connection.py:760`), and the sandbox broker uses `task_id`
  (`sandbox/broker/queue_worker.py:277`). Neither depends on the input id.
- **The `BLPOP` read-deadline issue** that hid the real error behind a socket traceback. It is filed
  separately.
- **Switching output dedup to content-based or to uuids.** Content-based dedup drops repeated
  chunks. A random uuid would lose the redelivery dedup on plain replies.

## Open questions

- **Why did the input message reach `_to_envelope` without `MessageDeduplicationId`?** The input
  queue matched CI (FIFO, content dedup off), and the enqueue succeeded, so an id was set. Things
  worth checking when it happens again, none verified:
  - a different boto3/botocore version in the manually built image (`AttributeNames` is the older
    name for `MessageSystemAttributeNames` on `receive_message`);
  - a second producer writing to the same input queue.
  - Proposal: ship the fallback and the WARNING now, and keep #1015 open, or open a follow-up,
    until the WARNING has been seen and explained.
- **Should the serverless runner get the same fix?** Recommended: not in this change. If it is
  wanted, only apply the fallback when the output queue URL ends in `.fifo`.
- **Is `message_id` the right fallback, or should it be `request_id`?** Recommended: `message_id`.
  Every transport sets it on every received message. `request_id` is not resolved on every path,
  e.g. `on_permanent_failure` never calls `_resolve_request_metadata`.
