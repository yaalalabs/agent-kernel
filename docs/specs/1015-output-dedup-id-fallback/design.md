# #1015: Every reply on the output queue gets a dedup id

**In one line:** when the input message has no dedup id, the agent runner uses the input's
`message_id` instead, so replies and stream chunks never reach SQS without one.

> All line numbers below are from `origin/develop` at `5b7f1f5f`.

## The picture

```
Today
  input message ──► agent runner ──► output queue (SQS FIFO)
  dedup_id = None    reply id = None    ✗ rejected: "MessageDeduplicationId required"

After this change
  input message ──► agent runner ──────────────► output queue (SQS FIFO)
  dedup_id = None    reply id = <message_id>         ✓ accepted
  message_id = m1    chunk id = m1-<try>-<chunk>     ✓ each chunk distinct
```

## Why this is needed

### What goes wrong

- The runner builds a reply's dedup id only from the input's dedup id.
  - `dedup_id = source.dedup_id`, plus a suffix when there is one
    (`ak-py/src/agentkernel/pipeline/agent_runner.py:381-383`).
  - No input id means no reply id.
- SQS sends `None` as "no id at all".
  - `_sqs_dedup_id` returns `None` unchanged (`pipeline/transport/sqs.py:141`).
- The ECS output queue cannot take a message with no id.
  - It is FIFO with content-based dedup off
    (`ak-deployment/ak-aws/containerized/modules/queues/main.tf:45-46`).
  - SQS rejects the send with `InvalidParameterValue`. In the issue, every SSE chunk failed this way.

### Why not just turn on content-based dedup

- It silently loses text.
  - SQS then dedups on a hash of the body.
  - Two chunks that both say `" the"` hash the same, so the second is dropped.
  - The issue shows a reply with `and`, `the`, `were`, `water` missing.
- So the queue setting stays as it is.

### Who is affected

- Every message the runner sends through `_send_to_output`, not only SSE chunks:
  - plain replies (`agent_runner.py:127`)
  - AG-UI chunks, state and errors (`agent_runner.py:165`, `:179`, `:185`, `:189`, `:207`, `:209`)
  - stream chunks and the final error chunk (`agent_runner.py:439`, `:464`)
- The realtime runner has its own copy of the same rule.
  - Its error id is `None` when the input has no id (`agent_runner.py:518`).

### What we can fall back to

- Every transport fills in `message_id` on the messages it receives:

  | Transport | Where `message_id` comes from | Code |
  |---|---|---|
  | SQS | `MessageId` | `transport/sqs.py:252` |
  | Kafka | `topic:partition:offset` | `transport/kafka.py:262`, `:281` |
  | NATS | `stream:sequence` | `transport/nats.py:199` |
  | Pub/Sub | the Pub/Sub message id | `transport/pubsub.py:124` |
  | Service Bus | the sequence number | `transport/servicebus.py:195` |
  | In-memory | a uuid set at send time | `transport/in_memory.py:54-55` |

- Each of these stays the same when the broker redelivers the same message.
  - So a retried run produces the same reply id, which keeps today's "send the reply once" behaviour.

### What is still a mystery

- Every input sender we ship sets a dedup id:
  - `RequestProducer` defaults it to the request id (`pipeline/producer.py:48`).
  - The ECS WebSocket path sets it to the request id
    (`deployment/aws/containerized/core/api/websocket_api.py:382`).
- The SQS consumer asks for all attributes (`sqs.py:233`) and reads the id back (`sqs.py:250`).
- The same code passed in CI minutes earlier.
- So why the id was missing is not known. This change makes the runner cope with it and leaves a
  log line to catch it next time (see Decisions).

## What changes

### 1. The fallback

- In `AgentRunner._send_to_output`, the base id becomes `source.dedup_id or source.message_id`.
  - Input has a dedup id → same ids as today (`<dedup_id>`, `<dedup_id>-<suffix>`).
  - Input has only a `message_id` → `<message_id>` and `<message_id>-<suffix>`.
  - Input has neither → `None`, as today. No transport does this, so no uuid is needed.
- The change lives in `_send_to_output` only.
  - All the callers listed above get it for free. None of them change.
- `RealtimeAgentRunner.on_permanent_failure` uses the same rule for its
  `-<receive_count>-error` id (`agent_runner.py:518`).
- The ids stay predictable.
  - Same input → same reply id, so a redelivered plain reply is still dropped as a duplicate.
  - Chunks still differ across retries, because the suffix already holds `receive_count`.
- Long ids are already handled.
  - `_sqs_dedup_id` hashes anything SQS would reject (`sqs.py:130-143`).

### 2. A log line to find the root cause

- When the SQS consumer reads a message from a FIFO queue (URL ends in `.fifo`) that has no
  `MessageDeduplicationId`, it logs one WARNING.
  - The WARNING names the queue URL and the `MessageId`.
  - It says replies will fall back to the `MessageId`.
- Standard (non-FIFO) queues never return a dedup id, so they do not log.

### 3. Configuration

- None. No new fields, no Terraform change.
- `content_based_deduplication = false` stays on the output queue.

### 4. Tests

- `ak-py/tests/test_pipeline_sqs_transport.py`: a new regression test next to the #870 one
  (`:158`).
  - A fetched SQS record with no `MessageDeduplicationId` and `MessageId` `mid-1`.
  - `send_message` must get `mid-1` for a plain reply and `mid-1-2-0` for a chunk.
- `ak-py/tests/test_pipeline_agent_runner.py`: a new `StreamAgentRunner` test next to
  `test_fans_out_chunks_with_dedup_suffix` (`:244`).
  - Input with `dedup_id=None`, `message_id="m1"` → chunk ids `m1-1-0`, `m1-1-1`, …
- The WARNING: fires for a `.fifo` queue URL, stays quiet for a standard one.
- Existing tests must pass unchanged, including the ids `r1`, `r1-2-0`, `d1-1-0` and `d1-4-error`.

## Behaviour changes

- Output messages from an input with no dedup id now carry an id. Before, they carried none.
  - SQS FIFO: sends that failed now succeed. This is the fix.
  - Kafka, NATS, Pub/Sub, Service Bus, in-memory: these replies now take part in each broker's
    dedup, the same way replies to inputs with an id already do. A redelivered plain reply is
    dropped instead of sent twice.

## Not in this change

- **Finding why the input id went missing.** This change tolerates it and logs it.
- **The serverless Lambda runner's copy** (`deployment/aws/serverless/akagentrunner.py:338-339`).
  - Serverless queues can be standard (`fifo_queue` is a Terraform variable there).
  - A standard queue rejects any dedup id, so the same fallback would break it.
- **SQS standard queues behind `SQSTransport`.** Not a new risk: `RequestProducer` already sends a
  dedup id with every input, which a standard queue rejects today.
- **Output senders that do not use the input's id.** Realtime connection chunks use a fresh uuid
  (`realtime/connection.py:760`). The sandbox broker uses its task id
  (`sandbox/broker/queue_worker.py:277`).
- **The `BLPOP` read-deadline bug** that hid this error behind a socket traceback. Filed separately.

## Decisions

- **Root cause of the missing input id: fix now, track the cause in a follow-up issue.**
  - This change ships the fallback and the WARNING. #1015 closes with it.
  - The follow-up issue lists the leads, none checked yet:
    - Scheduled triggers. EventBridge Scheduler sends them with no dedup id
      (`schedule/provider/eventbridge.py:174`) and relies on content-based dedup on the input
      queue (`ak-deployment/ak-aws/containerized/queue_mode.tf:12-15`). The SQS docs do not say
      whether such a message comes back with an id on receive.
    - A different boto3/botocore in the hand-built image.
    - A second producer writing to the same input queue.
- **Serverless runner: not in this change.**
  - It has the same rule (`deployment/aws/serverless/akagentrunner.py:338-339`), but its queues
    can be standard, and a standard queue rejects any dedup id.
  - The follow-up issue notes it. If fixed there, the fallback applies only when the output queue
    URL ends in `.fifo`.
- **Fallback id: `message_id`.**
  - Every transport sets it, and it stays the same on redelivery.
  - Not `request_id`: it is not resolved on every path (`on_permanent_failure` never resolves it).
  - Not a random uuid: a redelivered plain reply would be sent twice.

## Open questions

- None. All three are settled above.
