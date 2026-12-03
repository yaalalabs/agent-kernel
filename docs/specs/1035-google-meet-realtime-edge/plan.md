# #1035: Realtime agent that joins Google Meet (and Zoom, Teams) through Attendee — Implementation Plan

Builds `spec.md` in seven iterations. Each leaves the branch green: `cd ak-py && uv run pytest` and `make lint-check-all`.

## Iteration 1: Shared host hook

- **Goal:** an `EdgeLifecycleAdapter` can mount extra routes; LiveKit unchanged.
- **Files:** `ak-py/src/agentkernel/integration/adapter/base.py`, `integration/adapter/lifecycle.py`,
  `ak-py/tests/test_integration_edge_lifecycle.py`.
- **Steps:**
  1. Add the no-op `extend_router(router)` with the `TYPE_CHECKING` import of `APIRouter` (spec §1, rule 1).
  2. Call it in `EdgeLifecycleRESTRequestHandler.get_router` after the webhook route (spec §1, rule 2).
  3. Tests: the default router has only the webhook route; an override is mounted once, after it; new
     `tests/test_integration_adapter_base_imports.py` proving `base.py` loads no FastAPI.
- **Verify:** `uv run pytest tests/test_integration_edge_lifecycle.py tests/test_integration_adapter_base_imports.py
  tests/test_livekit_lifecycle_adapter.py tests/test_livekit_edge_adapter.py`.

## Iteration 2: Config block and extra

- **Goal:** `AKConfig.attendee` and the `attendee` extra exist; nothing reads them yet.
- **Files:** `ak-py/src/agentkernel/core/config.py`, `ak-py/pyproject.toml`, `ak-py/uv.lock`,
  `ak-py/tests/test_config.py`, `ak-py/tests/test_packaging_extras.py`.
- **Steps:**
  1. Add `_AttendeeConfig` after `_LiveKitConfig` and the `attendee` field beside `livekit` (spec §7).
  2. Add the `attendee` extra (`httpx`, `fastapi`) and refresh the lock.
  3. Tests: defaults, YAML and `AK_ATTENDEE__*` binding; the extra's contents.
- **Verify:** `uv run pytest tests/test_config.py tests/test_packaging_extras.py`.

## Iteration 3: `AttendeeClient` and `AttendeeLifecycleAdapter`

- **Goal:** Attendee's REST API has one home; signed webhooks start and stop edges, in-call events reach the live
  edge, `join()` creates a bot.
- **Files:** `ak-py/src/agentkernel/integration/attendee/__init__.py`, `integration/attendee/client.py`,
  `integration/attendee/adapter.py`, `ak-py/tests/test_attendee_client.py`,
  `ak-py/tests/test_attendee_lifecycle_adapter.py`, `ak-py/tests/test_secret_consumers.py`.
- **Steps:**
  1. Package skeleton: constants, direct `httpx`/`fastapi` imports, exports (spec §2).
  2. Test messages: private builders inside each test file, shaped after Attendee v1.105.3's payload builders and citing
     the commit once (spec Testing); no fixtures folder, no shared harness.
  3. `AttendeeClient` and its tests (spec §3).
  4. Lifecycle construction with config and `SecretManager` fallbacks, the derived media key, its `ValueError`s
     (spec §4, Construction).
  5. `parse`: canonical-JSON signature, session id from `bot_metadata` only, state mapping recording bot id and nonce
     (a start without a nonce ignored), event forwarding with the delivery id (spec §4).
  6. `join` (fresh nonce, body, through the client), `session_id_for`, `media_token`, reserved options (spec §4).
  7. `create_edge` against a stub `AttendeeEdgeAdapter` with the §5 constructor; media route left to iteration 4.
  8. Tests: `tests/test_attendee_client.py`, the `tests/test_attendee_lifecycle_adapter.py` list in spec Testing
     minus the media-socket cases, and `tests/test_secret_consumers.py` rows for `attendee.api_key` and
     `attendee.webhook_secret` beside LiveKit's (`:179-191`).
- **Verify:** `uv run pytest tests/test_attendee_client.py tests/test_attendee_lifecycle_adapter.py`.

## Iteration 4: `AttendeeEdgeAdapter` and the media socket

- **Goal:** a live edge hears the meeting, speaks back, handles chat and meeting events, and ends cleanly.
- **Files:** `integration/attendee/adapter.py`, `ak-py/tests/test_attendee_edge_adapter.py`,
  `ak-py/tests/test_attendee_lifecycle_adapter.py`.
- **Steps:**
  1. Copy the LiveKit plumbing with the same names and signatures (spec §5, Copied plumbing table).
  2. `start` / `stop` / `ending`, the watchdog that calls `leave()` (spec §5, End).
  3. Audio in as the `meeting` speaker; chat in with the own-chat filter, the private-chat hook (`to` `only_bot`)
     and the chat message id as request id; meeting events to the hook methods.
  4. `_MediaLink` (its outbox-full warning on its own loop), `attach_media` (replace and close, opening on first attach) / `detach_media`; `extend_router` and
     `_serve_media` with the token, the early-socket wait and the nonce check on the lifecycle adapter.
  5. `deliver_chunk` / `deliver` / `deliver_error`, chat posts in the background on the edge's loop,
     `publish_transcript`, `send_chat`, a thread-safe `leave` (spec §5).
  6. The two use-case hook points: `on_input_transcript` fed from `input_transcript` chunks on the edge's loop, and
     the thread-safe `prompt(text)`; `edge_args` on the lifecycle adapter for an overriding `create_edge`
     (spec §5, What was said / Ask the agent to speak).
  7. Tests: the `tests/test_attendee_edge_adapter.py` list in spec Testing, and the media-socket cases of the
     lifecycle file.
- **Verify:** `uv run pytest tests/test_attendee_edge_adapter.py tests/test_attendee_lifecycle_adapter.py`.

## Iteration 5: Example and live check

- **Goal:** a runnable stack that joins a real Google Meet, laid out like the LiveKit example.
- **Files:** `examples/api/attendee-voice/google-meet/`, nested like the LiveKit example so a Teams/Zoom variant can sit beside it (`README.md`,
  `docker-compose.yaml` for Attendee v1.105.3 + Postgres + Redis, `join.py`, `.gitignore`, `server.py`, `config.yaml`,
  `build.sh`, `pyproject.toml`), with `server.py` shaped like `examples/api/livekit-voice/openai/in_memory/server.py`; `ak-py/src/agentkernel/integration/attendee/log_filter.py` (`MediaTokenLogFilter`).
- **Steps:**
  1. `server.py`: the LiveKit example's `general` agent and `get_weather`, `IOHandler.run(handlers=[EdgeLifecycleRESTRequestHandler(
     AttendeeLifecycleAdapter())])`, and one line attaching `MediaTokenLogFilter` to `uvicorn.error`.
  2. `join.py`: builds the lifecycle adapter from the same `AK_ATTENDEE__*` variables and calls `join`; no join route, no
     identity block.
  3. READMEs: the tunnel for `public_url`, Attendee's keys, what to say and look for; the name-called pattern lives in the docs
     page (automatic replies off, `on_input_transcript`, `prompt`), not the example.
  4. Run the live check in spec Testing; record the open items (bot's own voice in the mix, own chat echo) in
     `research/meeting-bot-landscape.md` and adjust the own-chat filter if Attendee gives the bot a uuid.
- **Verify:** the live check passes on Google Meet; `make lint-check-all`.

## Iteration 6: Tests sweep, docs, skills, changelog

- **Goal:** full suite green and every surface describes the new edge.
- **Steps:**
  1. Full suite: `cd ak-py && uv run pytest`; `make lint-check-all`.
  2. Docs:
     - new `docs/docs/integrations/attendee.md` ("Attendee Voice Integration", the LiveKit page's shape), marked
       **experimental** at the top ("Google Meet: tested. Zoom and Teams: not tested."), naming the tested Attendee
       version (v1.105.3) and its Elastic License 2.0, and covering the log filter, the shared grant, and media on
       the API server's loop; its entry after `integrations/livekit` in `docs/sidebars.js:120`;
     - `docs/docs/integrations/overview.md:19`: a line after LiveKit;
     - `docs/docs/core-concepts/configuration.md`: the `attendee` block; `:1010` names Attendee beside LiveKit;
     - `docs/docs/advanced/secrets.md:271`: rows for `AK_ATTENDEE__API_KEY` and `AK_ATTENDEE__WEBHOOK_SECRET`;
     - `docs/docs/advanced/identity-and-access.md:551-552`, `:787`: the `realtime:attendee` principal and grant.
  3. Dev skill `.agents/skills/ak-dev-architecture/SKILL.md`: the Realtime Voice section (`:686-697`) gains the
     Attendee edge, `extend_router`, and its tests; `:812` lists `attendee` `api_key`/`webhook_secret` among the
     `SecretManager` fallbacks.
  4. Bundled skills: `ak-py/src/agentkernel/skills/ak-add-capabilities/SKILL.md:1749-1750` (the grant) and
     `ak-cloud-deploy/SKILL.md:324` (the secrets list).
  5. Changelog: `changelog.d/1035.added.md`, one to three sentences for users that say the edge is experimental
     (written with `ak-dev-sync-changelog-from-branch`). No `breaking` or `changed` fragment: `extend_router` is additive.
  6. Confirm with `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` that nothing else needs an
     update.
- **Verify:** `uv run pytest`; `make lint-check-all`; the docs site builds.

## Iteration 7: Hook points for use cases: utterances and meeting end

Added after the live check (design §7, spec §9). Builds on iterations 3 and 4; the branch is green before and after.

- **Goal:** `AttendeeEdgeAdapter` has overridable `on_utterance(utterance)` and `on_meeting_ended(reason)`, the second called once, and
  never on process shutdown.
- **Files:** `ak-py/src/agentkernel/integration/attendee/adapter.py`, `ak-py/tests/test_attendee_log_filter.py` (new), `ak-py/tests/test_attendee_lifecycle_adapter.py`, `ak-py/tests/test_attendee_edge_adapter.py`,
  `.agents/skills/ak-dev-architecture/SKILL.md` (the Attendee bullet, `:696`), `docs/docs/integrations/attendee.md` (the hook table and
  "Operating notes"), `changelog.d/1035.added.md` (a sentence on the two hooks; the fragment is still pending).
- **Steps:**
  1. Test builders for the two new messages, shaped after Attendee v1.105.3's payload builders (spec §9, Testing).
  2. `transcript.update` in `WEBHOOK_TRIGGERS`; forward it; `on_utterance` with the delivery-id dedupe (spec §9, Edge changes).
  3. `mark_meeting_over`, `_leave(reason)`, `_notify_meeting_ended` in `stop()` and `start()`; the lifecycle adapter tells the edge in the
     `STOP_STATES` branch before returning the stop event.
  4. Tests from spec §9 Testing; update the existing join-body test for the new trigger.
  5. Dev skill and docs page; confirm with `ak-dev-sync-docs-from-branch` and `ak-dev-sync-skills-from-branch` that nothing else names
     the trigger list (the example README and the docs page list the hooks).
- **Verify:** `cd ak-py && uv run pytest tests/test_attendee_lifecycle_adapter.py tests/test_attendee_edge_adapter.py
  tests/test_integration_edge_lifecycle.py`, then the full `uv run pytest` and `make lint-check-all`.

## Later change: one module, two public classes

After review, `client.py` and `log_filter.py` were folded into `adapter.py` so the package matches every other integration
(one `adapter.py`, two public classes, private helpers beside them): `AttendeeClient` became the private `_AttendeeClient`,
`MediaTokenLogFilter` the private `_MediaTokenLogFilter` installed by `AttendeeLifecycleAdapter.mask_media_token(logger)`,
and `edge_args` now carries the `client` too. Their tests moved into `tests/test_attendee_lifecycle_adapter.py`. The
iterations above keep their original file lists as a record.
