# AG-UI Integration (`ak-py/src/agentkernel/integration/agui/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

The [AG-UI protocol](https://github.com/ag-ui-protocol/ag-ui) surface for streaming an agent run to a
compliant frontend (public alias `agentkernel.agui`, requires the `agui` extra —
`ag-ui-protocol>=0.1.16`). Packaged as an **integration** the same way conversation threads are:
**mounting a handler is what enables it** — `AGUIRequestHandler` (direct) or
`AGUIPipelineRequestHandler` (queue), one per execution topology, the pair conversation threads
already has — the `agui` config block only parameterizes it, and `core/`/`api/` contain no AG-UI code. It exists because OAK's runner streaming contract was widened
from plain text deltas to typed `StreamEvent`s (`core/event.py`, carried on `StreamChunk.event`,
`core/model.py:187`) specifically so tool-call, step and reasoning information the framework adapters
already receive survives to a frontend instead of being discarded at the text-only boundary.

- **`AGUIRequestHandler`** (`handler.py`): extends `AuthorisedRESTRequestHandler`. Refuses to
  construct without an `identity` block (the `AuthorisedRESTRequestHandler` rule: AG-UI runs agents on a caller's behalf and has
  no anonymous mode, so a request nothing authenticated is a 401) or without the `ag_ui.core` import (raises `ValueError` naming the `agui` extra).
  Routes: `GET {agui.prefix}/agents` (names only — never `get_description()`, which would leak a
  system prompt), `POST {agui.prefix}/{agent_name}`, and `POST {agui.prefix}` when
  `agui.default_agent` is set. `serves_hosted_agents_only` (a class attribute, `True` here) says the
  handler lists, resolves and accepts as default only the agents its own process hosts, since it
  runs them in process; the queue-mode handler clears it and serves everything the registry knows.
  `_resolve_agent` returns the agent's `AgentDescriptor`, read once through `_descriptor`: the
  hosted agent's own, else (queue-mode only) the registry's record, a store read, which is why
  `_resolve_run_inputs` runs it through `asyncio.to_thread`. It 404s indistinguishably for an
  unknown, unserved or unexposed agent name and 400s when the descriptor's `supports_streaming` is
  `False`. `_run` does everything that can
  still become an HTTP status (auth, agent resolution, body parse, `AGUIRunInput.to_requests`) before
  the session is written, then hands off to `_events`, an `AsyncGenerator` that always yields
  `RunStartedEvent` first and **one of three terminal shapes** last — every failure
  after the stream starts is reported as `RunErrorEvent` since the HTTP status is already sent
- **`AGUIPipelineRequestHandler`** (`queue_handler.py`, #710): the queue-mode counterpart, mounted as
  `IOHandler.run(handlers=[AGUIPipelineRequestHandler(...)])` — AG-UI owns `agui.prefix`, so unlike
  `ThreadRequestHandler` it joins the pipeline's routes rather than replacing one, and `IOHandler`
  needs no change. It subclasses the direct handler and shares its edge half verbatim
  (`_resolve_run_inputs`: authorise, resolve agent, parse, `to_requests`), then offloads attachments
  (`AttachmentStorageManager.offload` — bytes must not ride the queue), enqueues with the `agui`
  marker and `group_id = thread_id`, and drains `store.stream(request_id)` back onto the socket it
  never let go of. `requires_pipeline = True`. **It creates no session**: the client's `state`,
  `forwardedProps` and `context` travel in a typed `AGUIRunEnvelope` on the body, because
  `forwardedProps`/`context` are volatile and no session store persists them, and a cached session
  store would hand the edge back its own copy anyway. The runner applies the envelope, owns the
  before/after state comparison, and emits the snapshot as one extra chunk *before* the terminal one
  (`stream()` returns at the first `done`). `__init__` raises `AKConfigError` on four counts: when the
  response store cannot stream chunks, when it is process-local on a broker transport, when
  `session.type` is the literal `in_memory` there, and when `multimodal.enabled` is set with an
  attachment store that is not shared there (the reference the edge enqueues would be unresolvable in
  the runner).
- **A pause is the third terminal shape** (#606): `RunFinishedEvent(outcome=RunFinishedInterruptOutcome(interrupts=[...]))`,
  with any `StateSnapshot` emitted **before** it so a client resuming from the snapshot has it in
  hand. It is an *outcome* of the run, not an event during it — so `to_agui` still returns `None`
  for `RunPaused` and nothing is dropped. **Both handlers carry it**, and a queue-mode handler that
  only mapped events would finish the run silently: `_events` holds the pause back from the live
  stream, `_events_from_store` from the chunk the runner wrote, and both end on the shared
  `_interrupt_outcome`. `PausedInterruption.kind` passes through as `Interrupt.reason`
  **untranslated**, because `reason` is a free-form `str`; what the protocol has no field for
  (`tool_name`, `arguments`, the question payload) rides in `Interrupt.metadata` rather than being
  forced into `response_schema`, which means a JSON Schema
- **`AGUIMapper.to_agui`** (`mapping.py`): translates one OAK `StreamEvent` to its AG-UI event
  (`message_start`/`text_delta`/`message_end` → `TextMessage*`, `tool_call_*` → `ToolCall*`,
  `step_start`/`step_end` → `Step*`, `reasoning_*` → `ReasoningMessage*`); returns `None` for event
  types AG-UI has no equivalent for, so unmapped OAK event types are silently dropped rather than
  breaking the stream
- **Resuming over AG-UI** (#606): `RunAgentInput.resume` is a list of `ResumeEntry`
  (`interrupt_id`, `status`, `payload`) with **no run id** — the run is resolved from the interruption
  ids, which is why `AgentResumeRequestAny.run_id` is optional and why those ids must be unique across
  a session's records. The **agent comes from the route** (`POST {prefix}/{agent_name}`), not the body.
  Two protocol limits are accepted rather than papered over: `status` carries two values where OAK
  carries three (so approve/deny is a boolean `payload`, and a bare boolean is consumed as the verdict
  rather than forwarded as an answer), and there is **no field for a refusal's wording or for a prompt
  sent beside a decision** — on a resume the replayed `messages` are history and no prompt is derived
  from them. Where the protocol cannot express something, OAK does not invent a private encoding; the
  REST surface carries both
- **`AGUIRunInput`** (`run_input.py`): parses the `RunAgentInput` request body, maps its messages to
  `AgentRequest`s (`threadId` is OAK's `session_id`; only the final `user` message is read since history
  is rebuilt from the session store), rejects audio/video content with 400 (no OAK request type covers
  them), and writes `state`/`forwardedProps`/`context` onto the session
- **`AGUIState`** (`state.py`): reads/snapshots/diffs the AG-UI shared state stored under a reserved
  session key in the **non-volatile** cache (survives beyond one run, unlike `forwardedProps`/`context`
  which live in the volatile cache); a `StateSnapshotEvent` is emitted only when the state actually
  changed during the run
- **System tools** (`core/tool.py`, `SystemToolFactory`): `get_agui_state`/`update_agui_state` (gated by
  `agui.state.enabled`) and the read-only `get_forwarded_props`/`get_agui_context` (gated by
  `agui.client_context.enabled`) are attached per-agent via the same `agents` allow-list pattern as
  other system tools (`_agent_allowed`). When a request carries a field but its gating block is
  disabled for that agent, `AGUIRequestHandler._warn_if_unreadable` logs a warning naming the config
  key to set — the value is still stored on the session, just unreachable by any tool

### Configuration (`_AGUIConfig` in `core/config/surfaces.py`)

```yaml
agui:
  prefix: "/agui"
  default_agent: "planner"   # must be registered and exposed on agui when the handler is built
  state:
    enabled: true
    agents: ["planner"]      # omitted = every agent
  client_context:
    enabled: true
    agents: ["planner"]      # omitted = every agent
```

All built-in runners declare `supports_streaming = True`; an adapter that has no native streaming
surface overrides it to `False` and raises `NotImplementedError` from `stream()`, so its agents 400
rather than appearing at `GET /agui/agents`. See
`examples/api/agui` for a full demo (OpenAI Agents SDK agent + React/Vite frontend against
`@ag-ui/core`).
