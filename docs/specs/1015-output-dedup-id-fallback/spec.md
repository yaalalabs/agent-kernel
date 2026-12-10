# #1015: Every reply on the output queue gets a dedup id — Implementation Spec

**In one line:** one small helper on `AgentRunner` builds every reply's dedup id from
`dedup_id or message_id`, and the SQS consumer logs when a FIFO message arrives without a dedup id.

The requirements are in [design.md](design.md). This document says how to build them.

> All line numbers below are from `origin/develop` at `5b7f1f5f`.

## What changes, at a glance

| File | Change |
|---|---|
| `ak-py/src/agentkernel/pipeline/agent_runner.py` | New `AgentRunner._reply_dedup_id`. `_send_to_output` and `RealtimeAgentRunner.on_permanent_failure` use it. |
| `ak-py/src/agentkernel/pipeline/transport/sqs.py` | Module logger. `SQSTransportConsumer.fetch` logs a WARNING for a FIFO message with no dedup id. |
| `ak-py/tests/test_pipeline_agent_runner.py` | Two new tests. |
| `ak-py/tests/test_pipeline_protocol_routing.py` | One new realtime test. |
| `ak-py/tests/test_pipeline_sqs_transport.py` | Three new tests. |
| `changelog.d/1015.fixed.md` | New fragment. |
| Docs and skills | Two one-line wording updates (see the plan). |

Nothing else changes: no config, no Terraform, no public API.

## Design

### 1. The dedup id helper

The rule lives in one place, so the two callers cannot drift apart again.

```python
class AgentRunner:
    @staticmethod
    def _reply_dedup_id(source: QueueMessage, suffix: str | None = None) -> str | None:
        """The dedup id of a reply to ``source``: its dedup id, else its broker message id, plus the suffix.

        SQS FIFO rejects a send with no dedup id, and every transport sets ``message_id`` on what
        it receives, stable across redeliveries (#1015).
        """
        base = source.dedup_id or source.message_id
        return f"{base}-{suffix}" if base and suffix else base
```

Rules:

1. **Same output as today when the input has a dedup id.** `base` is `source.dedup_id`, and the
   expression is the one at `agent_runner.py:381-383`, written as one line.
2. **`message_id` only when `dedup_id` is empty.** `or` treats `""` as missing, which matches
   today's `if dedup_id` check.
3. **Neither set → `None`.** Today's behaviour. No uuid, because a random id would stop a
   redelivered plain reply from being dropped as a duplicate (design, Decisions).
4. **A static method, not a module function.** It belongs to the runner's reply rule, and subclasses
   can override it.

### 2. Callers

**`AgentRunner._send_to_output`** (`agent_runner.py:376-392`):

- Replace lines 381-383 with `dedup_id = self._reply_dedup_id(source, dedup_suffix)`.
- Everything else in the method stays as it is.
- This one change covers every caller listed in design.md: plain replies (`:127`); AG-UI chunks,
  state and errors (`:165`, `:179`, `:185`, `:189`, `:207`, `:209`); stream chunks and the final
  error chunk (`:439`, `:464`). None of those call sites change.

**`RealtimeAgentRunner.on_permanent_failure`** (`agent_runner.py:503-523`):

- Replace line 518 with
  `dedup_id = self._reply_dedup_id(message, f"{message.receive_count}-error")`.
- `RealtimeConnectionPool.send_permanent_failure` already takes the id as an argument, so it does
  not change.

### 3. The WARNING in the SQS consumer

**Where:** `SQSTransportConsumer.fetch` (`sqs.py:228-236`).

- `_to_envelope` (`sqs.py:244-254`) stays a `@staticmethod`, because it has no queue URL. `fetch`
  has one, so the check goes there.
- Add a module logger, as the other transports do (`kafka.py:41`, `nats.py:40`):
  `_log = logging.getLogger("ak.pipeline.transport.sqs")`.

**Sketch:**

```python
def fetch(self, batch_size: int, wait_seconds: float) -> list[QueueMessage]:
    response = self._client.receive_message(...)  # unchanged
    messages = [self._to_envelope(record) for record in response.get("Messages", [])]
    if self._queue_url.endswith(".fifo"):
        for message in messages:
            if not message.dedup_id:
                _log.warning(
                    f"FIFO message {message.message_id} on {self._queue_url} arrived without a "
                    "MessageDeduplicationId; replies fall back to its MessageId (#1015)"
                )
    return messages
```

Rules:

1. **Only FIFO queues.** AWS requires FIFO queue names to end in `.fifo`, so the URL check is
   reliable. A standard queue never returns a dedup id, so warning there would be noise.
2. **One line per message received.** A redelivered message logs again. That is fine: each line
   is a delivery of a message that should not exist.
3. **Logs no message content.** Only the `MessageId` and the queue URL.
4. **No new behaviour.** It only logs. The message is processed exactly as before.

## Config changes

None. No new fields, no Terraform changes, and existing YAML and `AK_*` variables are unaffected.

## Behavioural changes

1. **A reply to an input with no dedup id now carries `<message_id>` or
   `<message_id>-<suffix>`.** Before, it carried no id at all. Intentional: this is the fix.
   - SQS FIFO: sends that SQS rejected with `InvalidParameterValue` now succeed.
   - Kafka, NATS, Pub/Sub, Service Bus, in-memory: these replies now go through each broker's
     dedup, as replies to inputs that have an id already do. A redelivered plain reply is dropped
     instead of sent twice. Chunks are not affected, because their suffix holds `receive_count`.
2. **The realtime permanent-failure chunk follows the same rule.** It now carries
   `<message_id>-<receive_count>-error` instead of no id.
3. **A new WARNING log line** on `ak.pipeline.transport.sqs` for a FIFO message with no dedup id.
   Intentional: it gathers evidence for the root-cause follow-up.

**Non-changes:**

- Every reply id for an input that has a dedup id is byte-for-byte the same.
- `QueueMessage`, `SQSTransport.send`, `_sqs_dedup_id` and every transport's envelope mapping are
  unchanged.
- The serverless Lambda runner (`deployment/aws/serverless/akagentrunner.py:338-339`) is unchanged.
- No public export, signature or data layout changes. Nothing is stored differently.

## Error handling

- **No new failure paths.** The helper is pure string handling and cannot raise.
- **Long ids:** `<message_id>-<suffix>` can be longer than 128 characters (a Kafka
  `topic:partition:offset` plus suffix). `_sqs_dedup_id` already hashes any id SQS would reject
  (`sqs.py:130-143`). Other brokers have no such limit.
- **Logging cannot fail the fetch:** standard `logging` does not raise into the caller.

## Concurrency and cost

- **Thread safety:** the helper keeps no state. Each `SQSTransportConsumer` belongs to one thread
  (`sqs.py:215`), and the logger is thread-safe.
- **Cost per message:** one `or`, one f-string, and on SQS one `endswith` per fetched message.
  Negligible next to an agent run.

## Testing

### New tests

**`ak-py/tests/test_pipeline_agent_runner.py`** (in-memory transport, the existing `_input_msg`
helper, which already sets `message_id="m1"`):

1. `TestStreamAgentRunner.test_chunks_fall_back_to_the_message_id_without_a_dedup_id`
   - `_input_msg(dedup_id=None)` through `StreamAgentRunner.process`, two chunks.
   - Assert the output ids are `m1-1-0` and `m1-1-1`.
2. `TestAgentRunner.test_a_reply_falls_back_to_the_message_id_without_a_dedup_id`
   - `_input_msg(dedup_id=None)` through `AgentRunner.process`.
   - Assert the output id is `m1`.

**`ak-py/tests/test_pipeline_protocol_routing.py`** (`TestRealtimeAgentRunner`, existing `pool`
fixture):

3. `test_an_untagged_permanent_failure_falls_back_to_the_message_id`
   - An untagged input with `dedup_id=None`, `message_id="m1"`, `receive_count=4`.
   - Assert `pool.send_permanent_failure` got the dedup id `m1-4-error`.

**`ak-py/tests/test_pipeline_sqs_transport.py`** (next to the #870 test at `:158`):

4. `TestConsumer.test_reply_to_a_record_without_a_dedup_id_carries_its_message_id`
   - `_record()` with `MessageDeduplicationId` deleted, fetched from `INPUT_URL`.
   - `runner._send_to_output(message, {"result": "ok"}, 200)` and with `dedup_suffix="2-0"`.
   - Assert `send_message` got `MessageDeduplicationId` values `["mid-1", "mid-1-2-0"]`. This is
     the regression test for the issue.
5. `TestConsumer.test_a_fifo_record_without_a_dedup_id_is_logged`
   - Same record on `INPUT_URL` (ends in `.fifo`), `caplog` on `ak.pipeline.transport.sqs`.
   - Assert one WARNING naming `mid-1` and the queue URL.
6. `TestConsumer.test_a_standard_queue_record_is_not_logged`
   - Same record on `https://sqs.test/input` (no `.fifo`).
   - Assert no WARNING.

**`ak-py/tests/test_pipeline_agent_runner.py`**, rule 3 of the helper:

7. `TestAgentRunner.test_an_input_with_neither_id_gets_a_reply_with_no_dedup_id`
   - `AgentRunner._reply_dedup_id(QueueMessage(body="{}"))`, with and without a suffix.
   - Assert both are `None`.

### Existing tests that must pass unchanged

- `test_reply_sent_from_a_fetched_record_carries_its_dedup_id` (`test_pipeline_sqs_transport.py:158`):
  `["r1", "r1-2-0"]`.
- `test_fans_out_chunks_with_dedup_suffix` (`test_pipeline_agent_runner.py:244`): `d1-1-0`, `d1-1-1`.
- `test_permanent_failure_sends_error_chunk` (`test_pipeline_agent_runner.py:288`): `d1-4-error`.
- `test_fetch_without_a_dedup_id_maps_to_none` (`test_pipeline_sqs_transport.py:147`): the envelope
  still maps a missing id to `None`. The fallback happens when a reply is sent, not when a message
  is read.

No patch targets move.

### Command

```bash
cd ak-py && uv run pytest tests/test_pipeline_agent_runner.py tests/test_pipeline_protocol_routing.py tests/test_pipeline_sqs_transport.py
```

Then the whole suite: `cd ak-py && uv run pytest`.

## Requirement traceability

| design.md requirement | Covered by |
|---|---|
| Base id is `dedup_id or message_id`, same ids when `dedup_id` is set | Design §1, tests 1, 2, 4, existing tests |
| Neither set → `None` | Design §1 rule 3, test 7 |
| Deterministic ids, stable across redelivery | Design §1, Behavioural change 1 |
| Fallback in `_send_to_output` only, callers unchanged | Design §2 |
| Realtime permanent-failure path uses the same rule | Design §2, test 3 |
| WARNING for a FIFO message with no dedup id, not for standard | Design §3, tests 5, 6 |
| No configuration or Terraform change | Config changes |
