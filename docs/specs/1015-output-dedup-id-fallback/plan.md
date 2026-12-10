# #1015: Every reply on the output queue gets a dedup id — Implementation Plan

Four short iterations. Each one leaves the branch green.

## Iteration 1: The fallback

- **Goal:** a reply to an input with no dedup id carries `<message_id>` or `<message_id>-<suffix>`.
- **Files:** `ak-py/src/agentkernel/pipeline/agent_runner.py`
- **Steps:**
  1. Add `AgentRunner._reply_dedup_id` (spec §1).
  2. Use it in `_send_to_output` (spec §2).
  3. Use it in `RealtimeAgentRunner.on_permanent_failure` (spec §2).
- **Verify:** `cd ak-py && uv run pytest tests/test_pipeline_agent_runner.py tests/test_pipeline_protocol_routing.py tests/test_pipeline_sqs_transport.py`.
  Every existing test passes unchanged.

## Iteration 2: The WARNING

- **Goal:** a FIFO message with no dedup id leaves one log line naming the queue and the `MessageId`.
- **Files:** `ak-py/src/agentkernel/pipeline/transport/sqs.py`
- **Steps:**
  1. Add `import logging` and `_log = logging.getLogger("ak.pipeline.transport.sqs")`.
  2. Add the `.fifo` check to `SQSTransportConsumer.fetch` (spec §3).
- **Verify:** `cd ak-py && uv run pytest tests/test_pipeline_sqs_transport.py`.

## Iteration 3: Tests

- **Goal:** the seven new tests from spec "Testing" exist and pass.
- **Files:**
  - `ak-py/tests/test_pipeline_agent_runner.py` (tests 1, 2, 7)
  - `ak-py/tests/test_pipeline_protocol_routing.py` (test 3)
  - `ak-py/tests/test_pipeline_sqs_transport.py` (tests 4, 5, 6)
- **Verify:** `cd ak-py && uv run pytest`, then `make lint-check`.

## Iteration 4: Sync docs, skills and changelog

- **Changelog:** add `changelog.d/1015.fixed.md`. Users could hit this bug: SSE and other queued
  replies failed on SQS FIFO when the input message had no dedup id. One to three sentences, written
  with `ak-dev-sync-changelog-from-branch`.
- **Docs:** `docs/docs/deployment/aws-queue-mode-scalability.md:144` shows the chunk id as
  `{dedup}-{receive_count}-{i}`. Add that `{dedup}` is the input's dedup id, or its message id when
  it has none.
- **Skills:**
  - `.agents/skills/ak-dev-architecture/references/pipeline.md` (the `agent_runner.py` row) says
    "per-chunk dedup suffixes `{dedup}-{receive_count}-{i}`". Add the same fallback note.
  - `.agents/skills/ak-dev-testing-conventions/test-files.md`: the `test_pipeline_agent_runner.py` and
    `test_pipeline_sqs_transport.py` rows gain "the `message_id` fallback for an input with no dedup
    id (#1015)".
- **No update needed** (checked): `docs/docs/architecture/execution-flow.md:352` speaks of dedup ids
  in general and stays true. `ak-dev-new-queue-transport` describes transport dedup, which does not
  change.
- **Confirm** with `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` before merge.
- **Follow-up issue:** open the root-cause issue named in design.md Decisions (scheduler lead,
  including the local provider, boto3 version, second producer, serverless runner) and link it in
  the PR description before merge.
