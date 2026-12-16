# #603: Identity layer, RBAC and agent registry: Implementation Plan

Builds `spec.md` in 31 iterations (1 to 29, with 17a and 17b between 17 and 18) grouped into
eight phases. Every iteration is one theme a
reviewer can read as a single diff and is expected to leave the branch green; within a phase only
the suites an iteration's Verify names are run, and the full suite (`cd ak-py && uv run --no-sync
pytest`) runs once at the end of each phase. The phase order is set by two dependencies: nothing above the
identity fix is worth building on a forgeable subject, and the omnichannel work (#243) needs the
identity interfaces frozen early and live principals on every surface soon after. Phase A freezes
the interfaces; phase B is the point after which every surface carries a real `Principal`.

## Parallel work: omnichannel

Omnichannel (#243, "Omnichannel: Functional Requirements") consumes identity and nothing else in
this change. Two branch points:

- **After iteration 3** (end of phase A, interfaces frozen) omnichannel can start its models,
  mapping store and tools against: `Principal` (`subject`, `provider`, `namespace`, `claims`), the
  `provider` prefix convention (`messaging:<platform>`, `realtime:<gateway>`, anything else is the
  shared direct channel), `BaseChatRequest.principal` as the body field every queue message
  carries, `InboundRequest.namespace` and `claims`, `Session.get_principal()` and
  `ToolContext.principal`, `SessionOwner`, and `ScheduledTask.principal`. These do not change in
  later iterations.
- **After iteration 12** (end of phase B, every surface establishes the principal) omnichannel
  can run end to end: its identity-sessions recording, link operations and fact tools see live
  principals on REST, AG-UI, WebSocket and every messaging integration.

Phases C to H (registry, authorization, tool gates, credentials, docs, the identity examples)
touch nothing omnichannel reads.
The one shared file after phase B is `core/tool.py` (`ToolContext.access_level` goes live in
iteration 18 and `credentials` lands in iteration 25, both additive).

## Reading the iterations

- Each iteration has a **Goal** (what is true of the branch once it lands), **Files** (every
  source file the diff touches, so the reviewer knows the diff's extent before opening it),
  **Steps** (in commit order, with the spec section each one implements) and **Verify** (the
  suites to run after the iteration; new files and changed files by name).
- Test cadence: after an iteration, run only the suites its Verify names. The full `ak-py` suite
  runs once at the end of each phase (after iterations 3, 12, 16, 20, 23, 25, 28 and 29) and
  `make lint-check` with it; that phase-end run is what confirms the branch is green.
- Size rule: an iteration touches at most about ten source files beside its tests and has one
  kind of change. Phases C, D, E and F split along the component boundary: contract and config
  first, backends second, consumers third, so each diff is either new code with no caller or
  call-site changes against code already reviewed.
- Four transient states are deliberate and called out where they occur: iteration 1 adds types
  nothing reads yet; `BaseChatRequest.user_id` survives beside `principal` through iteration 2
  and leaves in 3; from iteration 2 every run is anonymous until its surface sets a principal in
  iterations 6 to 11 (threads and schedules answer 403 to every caller in that window, and a
  principal a client puts in a body is overwritten by the surface); the
  example suites that send `user_id` are red from iteration 3, the thread, a2ui and schedule
  examples from iteration 10 (their handlers take no `authoriser` and require an identity
  block), the AG-UI, HITL and k8s gateway examples from iteration 7 (the AG-UI handlers and the
  WebSocket gateway refuse to build without one), and those importing `agentkernel.auth` from
  iteration 11, until iteration 12 migrates them. The branch-green criterion is the `ak-py` suite, which does not run the examples.
- Test stubs: the `FakeCfg` objects in `tests/test_module.py:80-84`, `tests/test_runtime.py:79-155`,
  `tests/test_agui_handler.py:122-134`, `tests/test_pipeline_ws.py:54-74`,
  `tests/test_schedule_tools.py:92` and `tests/test_ecs_websocket_routes.py:19-27` gain
  `identity = None` in iteration 4, `registry = None` in 15 and `authorization = None` in 17, each
  with the iteration that adds the config read.

## Phase A: Identity contract (iterations 1 to 3)

### Iteration 1: Identity models

- **Goal:** the types every later iteration and omnichannel build on exist, exported from
  `agentkernel.core`, with no consumer; behaviour is unchanged.
- **Files:** `core/model.py`, `core/__init__.py`, `core/chat_service.py`,
  `integration/adapter/base.py`.
- **Steps:**
  1. `AccessLevel`, `Principal` (`anonymous()`, `is_anonymous`, `with_actor`,
     `with_credential_ref`), `SessionOwner`, `ToolFilter` (`allows`, `reason`),
     `AgentSkillDescriptor`, `AgentIdentitySpec`, `AgentDescriptor` (`exposed_on`);
     `SystemTool.tier` with its default (spec 2). The declared tiers on the system tools come
     with the gate in iteration 18.
  2. `BaseChatRequest.principal: Optional[Principal] = None` beside `user_id`, which stays until
     iteration 3 (spec 2); `RequestBuilder._attach_additional_context` adds `"principal"` to
     `known_fields` in the same step, since the builder turns every unknown field into an
     `AgentRequestAny` (spec 8.1).
  3. `InboundRequest.namespace` and `claims` with their defaults; the adapters fill them in
     iteration 9 (spec 8.4).
  4. Exports.
- **Verify:** new `tests/test_identity_models.py` (including the principal never reaching the
  agent as context); `test_model`, `test_hitl_chat_service`, `test_thread_pipeline_recording`
  (the suites that exercise the request builder).

### Iteration 2: The principal replaces the acting user

- **Goal:** `Runtime` publishes the principal into the session and records the owner, and
  everything that read the acting-user cache key reads `Session.get_principal()`;
  `ACTING_USER_CACHE_KEY` is gone. No surface sets a principal yet, so every run is anonymous
  and the schedule tools refuse.
- **Files:** `core/util/key_value_cache.py`, `core/base.py`, `core/paused_run.py`,
  `core/runtime.py`, `core/tool.py`, `core/service.py`, `core/chat_service.py`,
  `core/__init__.py`, `core/model.py` (`Principal.is_shared_channel`, the prefix rule's one
  home), `integration/agui/handler.py`, `pipeline/agent_runner.py`, `schedule/tools.py`.
- **Steps:**
  1. `KeyValueCache`: `RESERVED_PREFIX = "ak."`, `_set_reserved`, `_delete_reserved`,
     `_clear_all`; `clear()` keeps reserved entries (spec 3).
  2. `Session.Keys.OWNER`; `get_principal()`, `get_tool_filter()` (always `None` until
     iteration 18), `get_owner()`; `_publish_run`, `_unpublish_run`, `_record_owner`; the two
     private cache-key constants (spec 3).
  3. `PausedRun` gains `subject`, `provider`, `namespace`; `PausedRunState` writes through the
     reserved path and records them from `get_principal()` (spec 2, 3).
  4. `Runtime.run`/`stream`: `acting_user_id` becomes `principal=`; publish before the pre-hooks,
     record the owner (prefix rule), the actor chain (the agent subject is `agent.name` until the
     descriptor lands in 13), the eighth resume check (`PermissionError`);
     `ACTING_USER_CACHE_KEY` deleted with its export. The gate steps are left as no-ops until
     iteration 18 (spec 3).
  5. `ToolContext.principal` and `access_level` (reads `get_tool_filter`, so `None` for now)
     (spec 3).
  6. `AgentService.run_multi`/`stream_multi`, `AgentHandler.run_*` and `ChatService.execute*`
     pass `req.principal`; the AG-UI handler and `AgentRunner._process_agui` call sites renamed
     (spec 8.1, 8.3, 8.5).
  7. `ScheduleToolUtil.acting_user()` returns the principal's subject; `_NO_IDENTITY` reads
     "scheduling requires an authenticated principal" (spec 8.11).
- **Verify:** `grep -rn "acting_user_id\|ACTING_USER_CACHE_KEY" ak-py/src/agentkernel` returns
  nothing; new `tests/test_session_identity.py` and `tests/test_runtime_principal.py`
  (publication, owner, resume check; the gate cases come in 18); changed `test_runtime`,
  `test_runtime_resume` and `test_paused_run_state` (tests that seed `ak.paused_runs` write it
  through `_set_reserved`; the "clearing discards decisions" pin flips), `test_chat_service_core`,
  `test_chat_service_streaming`, `test_schedule_tools`, `test_agui_queue_handler`,
  `test_agui_handler` (the authoriser-to-acting-user test is removed; iteration 7 adds the
  principal one), `test_agui_resume`, `test_hitl_*`, `test_tool`, `test_session`, `test_key_value_cache` (the `clear()` log line).

### Iteration 3: `user_id` leaves the request models

- **Goal:** no request body carries a user id, a body or envelope with one is refused, and
  threads and schedules key on `req.principal`.
- **Files:** `core/model.py`, `core/chat_service.py`, `schedule/model.py`, `schedule/manager.py`,
  `schedule/tools.py`, `integration/thread/recorder.py`, `integration/thread/thread_chat.py`
  (its own multipart form field, the 403 mapping and the chat routes), the chat routes in
  `api/handler.py` and `pipeline/request_handler.py`, the three queue runners whose routing
  attribute falls back to the body (`pipeline/agent_runner.py`,
  `deployment/aws/{containerized,serverless}/akagentrunner.py`), `integration/agui/handler.py`,
  and the six constructor sites that pass `user_id=` today: `api/handler.py:130`,
  `pipeline/request_handler.py:508`, `thread_chat.py:98`, `integration/adapter/producer.py:79`,
  `integration/agui/queue_handler.py:143`, `deployment/aws/serverless/core/router/rest_lambda.py:151`.
  (`pipeline/realtime_pool.py:545` is the dispatch parameter, not a body field; it moves in 9.)
- **Steps:**
  1. Remove `BaseChatRequest.user_id`; `from_payload` drops the envelope propagation, raises
     `ValueError` on a `user_id` key and drops a `principal` key from a client payload (spec 2).
  2. `ChatService.reject_unprocessable` (the public name of `_reject_ambiguous`) rejects the
     `user_id` extra ahead of scheduling and trigger recording, and the thread and pipeline
     edges run it before their first write or enqueue; `known_fields` drops `user_id`;
     `_record_trigger` forwards `req.principal`; the presentation wrappers map `PermissionError`
     to 403 (pulled forward from 19, so a schedule block without a principal is a 403 and not a
     500 in the meantime) (spec 8.1).
  3. `ScheduledTask.principal`; `ScheduleManager.create(principal, ...)` with the anonymous
     `PermissionError`, storing the owner without the creating run's actor or credential handle;
     `create_from_request`; `_build_trigger_body` carrying `principal`;
     `record_trigger(task_id, principal, ...)` and `_owns_occurrence` comparing the frozen owner's
     namespace and subject; `update` refusing a task created before principal ownership; the
     `create_schedule` tool passes the principal object (spec 8.11). The `error=` keyword and the
     store's `last_error` come with the fire-time skip in iteration 19.
  4. `ThreadRecorder.pre_run` reads `req.principal` and raises `PermissionError` when it is
     missing or anonymous; the thread handlers map it to 403 (pulled forward from 10, so an
     anonymous thread request is a 403 and not a 500 in the meantime) (spec 8.10).
  5. The chat routes that bind a client body (`AgentRESTRequestHandler.run`, pipeline
     `RequestHandler.run_chat` and `RestHandler.enqueue_and_wait`, the thread handlers' overrides,
     and the multipart routes for symmetry) take `request: Request` and assign `body.principal`
     from `request.state` (`None` until the identity dependency of 6 sets it), so a principal a
     client sends is overwritten (spec 8.2, 8.3); the REST route maps `PermissionError` to 403
     on its SSE branch; the Lambda REST router maps `ValueError` to 400; the AG-UI `_events`
     loses its unused `user_id` parameter.
  6. The six constructor sites stop passing `user_id=` (the multipart form fields go with it,
     and a form still carrying one is a 400 through `_reject_user_id_form`); each gets its
     principal in phase B. `Runtime` records a shared-channel principal as the owner too (Q17
     refined); `Session.clear()` keeps the run publication. The three queue runners' body fallback for the routing
     attribute reads `Principal.subject_of(body.principal)` (spec 8.3).
- **Verify:** `grep -rn "\.user_id\|\"user_id\"" ak-py/src/agentkernel` shows only
  `InboundRequest.user_id`, `Thread.user_id`, `ScheduledTask.user_id`, the WebSocket routing
  attribute (`ATTR_USER_ID`, the connection stores, `response_handler.py`) and ADK's native
  session `user_id`; changed `test_chat_service_core` (refusal of `user_id`),
  `test_serverless_request_handle` (`from_payload` refusals), `test_api_multipart_fields`,
  `test_chat_service_schedule`, `test_schedule_manager`, `test_schedule_tools`,
  `test_schedule_router`, `test_schedule_model`, `test_thread_integration` and
  `test_thread_pipeline_recording` (a test-side handler subclass sets `request.state.principal`
  the way the identity dependency will in 6; a principal in the body is a 403 like an anonymous
  request), `test_pipeline_request_handler` and `test_api_multipart_fields` (a client-sent
  principal never reaches the queue or the service), `test_integration_producer`,
  `test_agui_queue_handler`, the three `*_agent_runner_schedule` suites, `test_ws_lambda_stream`,
  `test_serverless_status_propagation` (a `user_id` body is a 400 on the Lambda REST router),
  `test_pipeline_ws` (a frame carrying `user_id` is a `FAILED` frame; one carrying `principal` is
  enqueued without it).
  PR #918 review follow-up (2026-11-11): the Lambda REST router's direct route
  (`_handle_agent_chat`, served when no input queue is configured) parsed on its own path and
  answered a refused `user_id` with the generic 500; it now answers the parser's `ValueError` with
  400 and the reason, as the queued routes do, while a failure inside the chat service keeps the
  500 (`test_serverless_status_propagation`, `TestDirectChatRouteRefusesAUserId`).

## Phase B: Providers and surfaces (iterations 4 to 12)

### Iteration 4: Identity config, provider contract, static provider and role mapper

- **Goal:** an `identity.provider` block parses, a `static` provider authenticates a token and
  the role mapper produces `Principal.roles`; no surface calls it yet.
- **Files:** `core/config.py`, `identity/__init__.py`, `identity/errors.py`,
  `identity/provider/base.py`, `identity/provider/factory.py`, `identity/provider/static.py`,
  `identity/provider/roles.py`, `identity/provider/testing.py`.
- **Steps:**
  1. `_ClaimPathsConfig`, the provider blocks, `_IdentityProviderConfig`, `_RoleMapperConfig`,
     `_IdentityConfig` with its validator; `AKConfig.identity: Optional = None` (spec Config
     changes). The `credentials` block comes in iteration 24.
  2. `identity/errors.py`; `RequestContext`; the `IdentityProvider` ABC (`authenticate`,
     `security_scheme()`, `close()`); `IdentityProviderFactory` with the `static` branch and the
     dotted-path branch; the OIDC-family names arrive with their classes in 5 (spec 4).
  3. `StaticIdentityProvider`: secret-resolved credentials, `hmac.compare_digest`, namespace
     `"static"` (spec 4).
  4. `RoleMapper`, `MappingRoleMapper` (`pass_through`), `RoleMapperFactory`,
     `MappedIdentityProvider` (spec 4).
  5. `IdentityProviderContract` and `RoleMapperContract`.
- **Verify:** new `tests/test_identity_providers.py` (static contract, mapper contract, factory
  built-in, dotted and unknown); `test_config` identity cases; the `FakeCfg` stubs gain
  `identity = None`.

### Iteration 5: OIDC provider family

- **Goal:** bearer JWTs from any OIDC issuer, Cognito, Entra and Firebase authenticate.
- **Files:** `identity/provider/oidc.py`, `identity/provider/cognito.py`,
  `identity/provider/entra.py`, `identity/provider/firebase.py`, `identity/provider/factory.py`,
  `ak-py/pyproject.toml`.
- **Steps:**
  1. The `auth` extra: PyJWT, `cryptography>=42.0`, `httpx>=0.27.0`; `require_extra` around the
     imports in the factory branches (spec Config changes).
  2. `JWKSCache` fetching discovery and the JWK set through httpx and selecting the key from
     `PyJWKSet.from_dict` (design refinement 6, which dropped `PyJWKClient`), one refresh on an
     unknown `kid` with a 30 s cooldown (spec 4). Since the PR #937 review the cache is
     loop-agnostic: loads run on a worker thread through a short-lived `httpx.Client`, and a
     failed first load waits out a 5 s failure cooldown.
  3. `OIDCIdentityProvider` (namespace = `iss`, claim paths read as one claim name first and then
     dotted, a trailing slash on the issuer tolerated either way, so Auth0 is an `oidc`
     configuration) and the Cognito, Entra and Firebase subclasses (Firebase groups claim path
     defaults to `roles`) (spec 4).
  4. The four factory branches.
- **Verify:** `IdentityProviderContract` subclasses for the four providers over RSA and EC keys
  and a local JWKS on `httpx.MockTransport`; discovery cached; unknown `kid` refreshed once;
  cooldown; the missing-extra error.

### Iteration 6: REST and the pipeline chat route

- **Goal:** a request on the REST surface or the pipeline chat route carries the authenticated
  principal.
- **Files:** `identity/provider/request.py`, `api/http.py`, `api/handler.py`,
  `pipeline/request_handler.py`.
- **Steps:**
  1. `RequestAuthenticator`: `from_config`, `authenticate_bearer`, `authenticate_token`,
     `dependency()`, the `current()` contextvar, `release()` (a no-op until iteration 25)
     (spec 4).
  2. `RESTAPI._get_router_dependencies` appends the identity dependency after the legacy
     validators; `add_auth_handlers` and `_auth_token_validators` stay until 11, which removes
     them with `agentkernel.auth` and their last callers (`ecs_io_handler.py:78`,
     `gcp/akauthorizer.py:29`); the `request.state.principal` read that
     `AgentRESTRequestHandler.run`/`run_multipart` have carried since 3 now finds the dependency's
     principal (spec 8.2). `AuthorisedRESTRequestHandler` changes in 10 together with the thread
     and schedule routers that subclass it.
  3. Likewise pipeline `RequestHandler.run_chat` and `RestHandler.enqueue_and_wait`;
     `RestHandler.request` requires the caller's principal; the precheck slot before
     `_enqueue_request` is filled in 19 (spec 8.3).
- **Verify:** the authenticator cases in `test_identity_providers` (bearer parsing, anonymous
  rules, 401 details, contextvar); changed `test_api_http` (dependency assertions replace the
  validator ones), `test_api_multipart_fields`, `test_pipeline_request_handler`.

### Iteration 7: WebSocket, AG-UI and CLI

- **Goal:** the WebSocket gateway keys connections by the authenticated subject, AG-UI carries
  the principal, and the CLI sends a token.
- **Files:** `pipeline/ws/handler.py`, `pipeline/ws/gateway.py`, `pipeline/io_handler.py`,
  `integration/agui/handler.py`, `integration/agui/queue_handler.py`, `cli/cli.py`.
- **Steps:**
  1. `PipelineWebSocketHandler` loses `auth_validator`, authenticates through
     `authenticate_token`, registers by `principal.subject`, sets `body.principal`, refuses a
     `user_id` frame with the `FAILED` frame, passes `{"message", "principal"}` to custom routes,
     acks with `subject` (spec 8.3).
  2. `WebSocketGateway.run()` takes no arguments; `IOHandler.run()` loses `auth_validator`;
     both require the identity block with the spec's `AKConfigError` messages (spec 8.3).
  3. AG-UI handlers lose `authoriser`/`auth_validator`, require the identity block at
     construction and carry the principal; until 10 moves `AuthorisedRESTRequestHandler` to the
     provider, `AGUIRequestHandler._resolve_principal(request)` reads the dependency's
     `request.state.principal` and answers 401 for the anonymous principal (spec 8.5).
  4. CLI `--token` / `AK_CLI_TOKEN` (spec 8.8).
- **Verify:** changed `test_pipeline_ws`, `test_pipeline_io_handler`, `test_agui_handler`,
  `test_agui_queue_handler`, `test_agui_resume`; new `tests/test_cli_token.py`.

### Iteration 8: MCP and A2A

- **Goal:** both protocol surfaces authenticate and put the principal on the executor's body.
- **Files:** `api/mcp/akmcp.py`, `api/mcp/auth.py` (new: `AKAccessToken`, `AKTokenVerifier`,
  `AKMCPAuthProvider`), `api/a2a/a2a.py`, `api/a2a/handler.py` (`AKCallContextBuilder`).
- **Steps:**
  1. MCP: `AKTokenVerifier`, `AKAccessToken` (`principal`), `AKMCPAuthProvider.from_config`
     (`RemoteAuthProvider` for OIDC), `auth=` on `FastMCP`, the principal from
     `get_access_token()` on the executor's body (spec 8.6). The per-tool `AuthCheck` comes in
     20.
  2. A2A: `AKCallContextBuilder` on `create_rest_routes`, the principal on the executor's body
     (spec 8.7). The card's security schemes come in 14.
- **Verify:** new `tests/test_api_mcp_auth.py` and `tests/test_api_a2a_auth.py`; changed
  `test_api_mcp`, `test_api_a2a`, `test_cross_surface_parity`,
  `test_protocol_pipeline_roundtrip`.

### Iteration 9: Messaging and realtime principals

- **Goal:** every messaging delivery and LiveKit participant runs as a `messaging:` or
  `realtime:` principal with the platform's namespace.
- **Files:** `integration/adapter/producer.py`, the seven `integration/<platform>/adapter.py`,
  `integration/livekit/adapter.py`, `integration/adapter/base.py` (`StatefulEdgeAdapter._enqueue`),
  `pipeline/realtime_pool.py`.
- **Steps:**
  1. `IntegrationProducer.enqueue(adapter_name, request, source=Source.WEBHOOK)` builds the
     principal from the source's prefix, or anonymous when the delivery has no sender (spec 8.4,
     design refinement 3). The producer cannot see the adapter, so the stateful edge passes
     `self.source`; the webhook host and the poller keep the default.
  2. Each adapter fills `namespace` (Slack the event's `team`, else `auth_test`'s `team_id`;
     Teams tenant; Gmail the inbox address from the account profile, resolved once, since no
     config field names it; WhatsApp `phone_number_id`; Messenger and Instagram the delivery's
     `recipient.id`; Telegram the bot id, the token's prefix before the colon); Gmail records the
     `Authentication-Results` claim (spec 8.4). The contract suite gains
     `test_parse_names_the_platform_scope`.
  3. LiveKit passes the participant identity and the API key id as namespace (spec 8.4):
     `_stage_request(request, participant_identity=None)`, `_process_incoming_audio(track,
     participant_identity=None)`, `StatefulEdgeAdapter._enqueue(request, user_id=None,
     namespace=None)`.
  4. `RealtimeConnectionPool.dispatch` stores `body.principal` on the connection on every input;
     `_execute_tool_and_reply` publishes it through `Runtime._publish` around `execute_tool` and
     unpublishes in a `finally` (the tool check comes in 23) (spec 8.4). The `user_id` parameter
     stays: it is the WebSocket routing marker the output is stamped with, not an identity.
     Amended at the develop merge of #845 (2026-11-12): the native session runs the tools, so
     `dispatch` calls `RealtimeConnection.publish_principal`, which publishes on the session ahead
     of the input and `close()` unpublishes (spec 8.4).
- **Verify:** new `tests/test_principal_messaging.py`; changed `test_integration_producer`, the
  per-platform adapter suites (namespace), `test_integration_adapter_contract`, the realtime
  pool tests, `test_livekit_gateway`.

### Iteration 10: Threads, schedules and the sandbox resolver

- **Goal:** the thread and schedule routes authenticate through the principal and enforce
  ownership on it; the default sandbox resolver reads the run principal.
- **Files:** `api/handler.py`, `integration/agui/handler.py`, `integration/thread/manager.py`,
  `integration/thread/thread_chat.py`, `schedule/handler.py`, `sandbox/principal.py`.
- **Steps:**
  1. `AuthorisedRESTRequestHandler` loses `authoriser`, requires the identity block and
     resolves `_resolve_user -> Principal` (absorbing `AGUIRequestHandler._resolve_principal`
     from 7, whose own identity check and method are deleted); `ThreadRESTRequestHandler` and
     `ScheduleRESTRequestHandler` follow, keeping their 403 and 404 rules on the principal's
     subject; both listing routes drop their `user_id` query parameter, since every listing is
     the caller's own (spec 8.2, 8.10, 8.11).
  2. `ConversationThreadManager.get_or_create_thread` raises `PermissionError` on a foreign
     thread (spec 8.10).
  3. `AgentThreadRequestHandler` and `ThreadRequestHandler` lose `authoriser`, require the
     identity block and map an anonymous principal to 401: their chat routes assign
     `body.principal` from the composed read handler's `_resolve_user`, ahead of
     `reject_unprocessable` and the recorder (the 403 mapping landed in 3 and now covers the
     foreign-thread refusal) (spec 8.10).
  4. The schedule handler passes `principal.subject` to `get_task`, `list_tasks`, `update`,
     `cancel` (spec 8.11).
  5. `AgentPrincipalResolver.resolve` returns the user-mode principal for a non-anonymous run
     (spec 8.12).
- **Verify:** changed `test_thread_pipeline_recording`, `test_thread_integration`,
  `test_thread_router`, `test_schedule_router` (a fake provider behind the identity dependency
  on the test app, bearer tokens per test user), `test_thread_manager` (the foreign-thread
  refusal), the sandbox resolver cases in `test_sandbox`, the three `*_agent_runner_schedule`
  suites and the AG-UI suites (unchanged, re-run for the `_resolve_principal` fold); new
  `tests/test_schedule_principal.py` (ownership over `RESTAPI.build_app` with the real `static`
  provider; the fire-time skip is added in 19).

### Iteration 11: Deployment adapters; delete `agentkernel.auth`

- **Goal:** the ECS, Lambda, GCP and Azure entry points authenticate through the configured
  provider; the last importers of the auth package have moved and the package is deleted.
- **Files:** `api/http.py`, `deployment/aws/containerized/ecs_io_handler.py`,
  `deployment/aws/containerized/core/api/websocket_api.py`,
  `deployment/aws/core/websocket_service.py`,
  `deployment/aws/serverless/core/router/ws_lambda.py`,
  `deployment/aws/serverless/core/router/rest_lambda.py`,
  `deployment/aws/serverless/akauthorizer.py`, `deployment/aws/serverless/akwsconnectionhandler.py`,
  `deployment/gcp/akauthorizer.py` (delete), `deployment/gcp/__init__.py`,
  `deployment/azure/akfunction.py`, `auth/` (delete), `auth.py` (delete); `tests/conftest.py` gains
  the shared `static_identity` fixture.
- **Steps:**
  1. ECS: `ECSIOHandler.run(handlers=None)`; `set_auth_handler` and `_ws_auth_validator` go;
     `ECSWebSocketSystemRequestHandler()` raises `AKConfigError` without an identity block and
     `$connect` authenticates through `authenticate_token`; the AWS `WebSocketConnectionStore`
     gains the `principal` attribute and `get_principal`, `AWSWebSocketHandler.on_connect` takes
     the principal; `build_route_context` resolves the stored principal, `_handle_chat` sets
     `body.principal` from it and custom routes receive `{"message", "principal"}` (spec 8.9).
  2. Lambda: `ConnectionRoutesHandler()` and `WebsocketConnectionHandler` the same way, the sync
     handlers bridging `authenticate_token` with `run_async_sync`; `_parse_event_to_wsmessage`
     resolves the stored principal onto the body for every chat route;
     `APIGatewayAuthorizer(bypass=None)` requires the identity block, returns `principalId` and the
     `principal` context string, and denies a header without the `Bearer` scheme; the REST router's
     `_parse_body` rebuilds the principal from the authorizer context (spec 8.9).
  3. `GCPAuthorizer` deleted; `AzureFunctions.handler` runs `authenticate_bearer` before reading
     the body and answers 401 on `AuthenticationError` (spec 8.9).
  4. Delete the `auth` package and the `auth.py` shadow module, and with them
     `RESTAPI.add_auth_handlers` and `_auth_token_validators` (kept since 6 for the adapters
     above); `_get_router_dependencies` returns the identity dependency alone.
- **Verify:** new `tests/test_deployment_identity.py`; changed `test_ecs_io_handler`,
  `test_ecs_websocket_routes`, `test_ws_lambda_stream`, `test_akauthorizer`,
  `test_authorizer_webhook_bypass`, `test_api_http` (the legacy validator cases become the
  identity-dependency-alone case; the `IOHandler.run` stubs drop `auth_validator`),
  `test_thread_router` (the hierarchy assertion from the deleted suite); deleted
  `test_auth_handler.py` and `test_authoriser_shared.py`; re-run `test_lambda_router`,
  `test_serverless_status_propagation`, `test_serverless_integration_delivery`,
  `test_identity_providers`, `test_pipeline_ws`, `test_pipeline_io_handler` and
  `test_aws_lazy_exports` (the Lambda packages must stay free of FastAPI, which
  `RequestAuthenticator` therefore imports lazily);
  `python -c "import agentkernel.auth"` fails with `ModuleNotFoundError`;
  `grep -rn "AuthValidator\|Authoriser\b" ak-py/src --include="*.py"` returns nothing (the bundled
  skills name it only in their evals' `must_not_contain` entries, since the phase B docs and skills
  pass rewrote them).

### Iteration 12: Examples

- **Goal:** every example runs on `identity.provider`; this is the omnichannel branch point for
  live principals.
- **Files:** the examples listed in the spec's "Documentation, skills and examples" section
  except the three configs naming `mcp.agents`/`a2a.agents`, which move in 16; plus
  `deployment/aws/serverless/aklambda.py` (`Lambda.principal`) and
  `core/router/rest_lambda.py` (`principal_from_event` public).
- **Steps:**
  1. `identity.provider.static` blocks with credential values through the `secret` capability:
     `ALICE_TOKEN`/`BOB_TOKEN` (two-user API demos), `DEMO_TOKEN` (single-user API demos),
     `DEMO_AUTH_TOKEN` (AWS and k8s, from a sensitive `demo_auth_token` Terraform variable or the
     k8s `demo-credentials` Secret through the chart's `extraEnv`), each passed to the process
     that builds the provider.
  2. Bodies, tests, READMEs and the a2ui frontend (`App.tsx`) and the k8s `ws_client.py` without
     `user_id`; the `auth`-based examples (`crewai-auth`, `openai-auth`, the WebSocket connection
     handlers, `slack-openai`) on the provider; the ECS WebSocket custom routes on
     `{"message", "principal"}`; `aws-serverless/schedule-openai` gains an authorizer Lambda and
     its custom routes read the owner with `Lambda.principal(event)` (the accessor added here,
     test first in `test_deployment_identity`).
  3. `examples/sandbox/identity` keeps its resolver and gains the note.
  4. Auth0 appears as a supported provider (decided 2026-11-10): `aws-serverless/openai-auth`
     carries an Auth0 configuration in its README beside the static one, as an
     `identity.provider` block of `type: oidc` with the tenant issuer (trailing slash included),
     the API identifier as `audience` and the namespaced roles claim as `claims.groups`, with the
     token acquired through the tenant's `/oauth/token` endpoint in its `lambda_test.py` notes;
     every other example README that carries an `identity` block points at it or at the identity
     page (`api/multimodal/thread-openai` through `api/thread-openai`; the `api/hitl`,
     `aws-serverless/slack-openai` and `k8s/openai-queue-mode` pointers were added at the PR #937
     review).
- **Verify:** `examples/api/agui`, `examples/api/thread-openai`,
  `examples/api/multimodal/thread-openai`, `examples/api/schedule-openai` and
  `examples/api/a2ui-openai` `app_test.py` pass against a `static` provider (CI's e2e job with an
  OpenAI key; locally, each app started from the branch source answers 401 without a token, 401
  for a refused one, 200 with the demo credential and 400 for a `user_id` in the body, and the
  schedule suite passes without an LLM); `aws-containerized/openai-websocket` has no `app_test.py`,
  its handshake is covered by `test_deployment_identity`; `make lint-check-all`;
  `grep -rn "AuthValidator\|Authoriser\|agentkernel.auth\|auth_validator" examples` returns
  nothing, and `grep -rn "user_id" examples` returns only `examples/sandbox/identity`, the Gmail
  API's `userId="me"`, the thread and schedule response fields (`thread["user_id"]`,
  `task["user_id"]`) and the 400 notes in the tests and READMEs, ADK's native run option in
  `examples/cli/adk-run-options`, and the connections-table key note in the ECS WebSocket READMEs.
  The full `ak-py` suite and `make lint-check-all` ran green here on 2026-11-10 (iteration 12
  end; the phase-end run after the follow-ups is restated in "Phase B as shipped" below).

### Phase B as shipped

What changed in phase B after iteration 12, by the iteration each change amends. Each is recorded
in the spec section it changes; the files are the ones the iterations above list, plus those named
here.

- **Before the PR (2026-11-10).** Iteration 5: `ak-py/pyproject.toml` and `uv.lock` rebuilt from
  develop's pinned versions (#919) plus the `auth` extra's `cryptography` and `httpx` with bounds,
  so a merge with develop resolves by taking the branch's two files (black 26.10.1). Iteration 12:
  the chart kind smoke (`.github/workflows/chart-test.yaml`) creates the `demo-credentials` Secret
  and sends the credential, and `examples/k8s/openai-queue-mode/protocol_client.py` sends it as
  the bearer token on A2A and MCP (MCP answers 401 to a token-less call once an identity block
  exists).
- **Copilot review (2026-11-11, c3e4970a7).** Iteration 5: the OIDC family keeps the groups claim
  in `claims` (spec 4). Iteration 6: a header with no provider is ignored unparsed (spec 4), and
  `RESTRequestHandler.authenticates_itself` mounts `WebhookRESTRequestHandler` without the identity
  dependency (spec 8.2; `api/handler.py`, `api/http.py`, `integration/adapter/webhook.py`).
  Iteration 10: the sandbox manager holds a resolved principal to the profile's mode and the
  default resolver tolerates no session (spec 8.12; `sandbox/manager.py`). Iteration 12: the
  weekly integration workflow (`.github/workflows/integration-test-weekly.yaml`) generates a
  per-run `TF_VAR_demo_auth_token` and `AK_TEST_TOKEN`; `ws_client.py` percent-encodes the token;
  the GCP guides say the gateway forwards the caller as `X-Forwarded-Authorization`.
- **Develop merged forward (2026-11-11, 7dc749e18 into #918, 17939b6f1 here).** Develop's #827
  thread tests ported to `principal=U1`; `test_identity_oidc` expects #904's `uv add` hint;
  `examples/api/thread-openai`'s approval-gated tool and pause walkthrough ported to bearer tokens.
- **Phase B review (2026-11-12).** Iteration 4: the built-in role mapper looks up the groups and
  only the claim paths in `role_mapper.claims`; an empty `static.principals` is a startup error;
  `_IdentityProviderConfig` and `_RoleMapperConfig` allow extra keys for a dotted-path type
  (spec 4; `identity/provider/roles.py`, `identity/provider/static.py`, `core/config.py`).
  Iteration 5: `JWKSCache` is loop-agnostic (worker-thread loads, lock-free key reads, a failure
  cooldown, any fetch failure a 401); `algorithms` and Cognito's `token_use` are validated at
  construction; Entra's overage marker concerns only the configured groups claim; the forged-token
  cases join the family contract (spec 4, design refinement 6; `oidc.py`, `cognito.py`,
  `entra.py`). Iteration 6: the identity dependency takes `HTTPConnection` (a WebSocket route on a
  guarded router is served, a refused credential closes 1008) and its 401s carry
  `WWW-Authenticate: Bearer` (spec 4, 8.2; `identity/provider/request.py`, `api/handler.py`).
  Iteration 7: the co-hosted `PipelineWebSocketHandler` and `PushEndpointHandler` declare
  `authenticates_itself` (spec 8.2; `pipeline/ws/handler.py`, `pipeline/ws/endpoint.py`); the CLI
  parses `--token` with `allow_abbrev=False` (spec 8.8; `cli/cli.py`). Iteration 8: the new
  `mcp.url` is the RFC 9728 resource, served at the app root (spec 8.6; `api/mcp/auth.py`,
  `api/http.py`, `core/config.py`). Iteration 9: an unverifiable webhook delivery runs anonymous,
  and the Gmail sender is the bare lowercased address (spec 8.4; `integration/adapter/webhook.py`,
  `integration/gmail/adapter.py`). Iteration 10: a shared-channel principal stays in agent mode
  for the sandbox, and thread ownership is checked before attachments are written (spec 8.10,
  8.12; `sandbox/principal.py`, `integration/thread/recorder.py`). Iteration 11: the API Gateway
  authorizer reads the header whatever its case, logs only the request line and the decision, and
  answers a refused token with 401 by raising `Unauthorized` (decided 2026-11-12);
  WebSocket custom routes get the connection's principal through `Lambda.principal(event)` and their
  frame unparsed (develop's #765 validation had refused `{"route": ..., "data": ...}` with a 500); the
  Azure adapter logs and passes only the URL path (spec 8.9;
  `deployment/aws/serverless/akauthorizer.py`,
  `deployment/aws/serverless/core/router/ws_lambda.py`, `deployment/azure/akfunction.py`).
  Iteration 12: the `auth` dependency groups of `aws-serverless/openai-auth`, `streaming-openai`
  and `websocket-openai` carry `httpx`, `schedule-openai`'s lock records its `authorizer` extra,
  and the k8s example delivers the demo credential through the io and gateway tiers' own
  `extraEnv`; the docs, READMEs and skills follow every change above.
- **Phase-end run (2026-11-12):** after the phase B review changes the full `ak-py` suite passes
  (6150 passed, 111 skipped), `make lint-check-all` is clean, and the docs site builds (its one
  broken-anchor warning, `/docs/advanced/traceability#fetching-spans-back` on `/`, comes from
  develop's #812).

## Phase C: Agent entity and registry (iterations 13 to 16)

### Iteration 13: Registry contract and in-memory backend

- **Goal:** `Runtime` keeps its agents in an `AgentRegistry`; every agent has a descriptor;
  behaviour is unchanged.
- **Files:** `core/registry.py` (new), `core/runtime.py`, `core/base.py`, `core/module.py`,
  `core/__init__.py`.
- **Steps:**
  1. `AgentRegistry` ABC, `InMemoryAgentRegistry`, `AgentRegistryFactory` (in-memory branch
     only, no config read), `AgentDescriptorPage`, `AgentRegistrationError` (spec 6).
  2. `Runtime` delegates `register`, `deregister` and `agents()` (spec 6).
  3. `Agent.descriptor`; the default `get_tool_names()` and `ungated_tool_names()` (`[]`);
     `Module.describe` with the descriptor sources and later-wins (spec 6, 9).
- **Verify:** new `tests/test_agent_registry.py` (in-memory cases); changed `test_runtime`,
  `test_module`.

### Iteration 14: Adapter descriptors and A2A cards

- **Goal:** each adapter reports its tools, A2A cards and MCP agent tools are built from the
  registry's descriptors (cards with the provider's security scheme), and `get_a2a_card` is gone
  from the adapter contract.
- **Files:** the eight `framework/<name>/<name>.py`, `core/base.py`, `core/builder.py`,
  `api/a2a/a2a.py`, `api/mcp/akmcp.py`; `examples/cli/session-context/hooks_test.py` (its stub
  agent's unused method).
- **Steps:**
  1. `get_tool_names()` and `_tool_descriptions()` per adapter from the spec 9 table (the
     LangGraph `ToolNode` walk replaces the `node_data.tools` read that always produced empty
     skills); `_build_descriptor` fills each skill's description from them (spec 6, 9).
  2. `A2ACardBuilder.build(descriptor)` with security schemes from `security_scheme()` (spec 6,
     design refinement 5).
  3. `A2A._build` builds one card per descriptor from `Runtime.current().registry.descriptors()`
     and warns for an empty description. The `a2a.agents` allow-list still selects the agents,
     by `descriptor.id`, until 16 replaces it (spec 6, design refinement 8).
  4. `get_a2a_card` is deleted from `Agent`, the eight adapters and the example stub; the "has no
     A2A card" branch goes with it (spec 6).
  5. `MCP._build` registers one tool per descriptor from the same registry read, named by the id
     and described by the descriptor's description, or by the neutral text with a warning when
     there is none. The `mcp.agents` allow-list stays, by `descriptor.id`, until 16 (spec 8.6).
- **Verify:** the descriptor cases (tools, skill descriptions) in the eight `test_tool_<adapter>`
  suites; the card assertions in `test_api_a2a_surface` (the card built from the registered
  descriptor, the empty-description warning, an ADK agent, a descriptor the process hosts no
  agent for) and `test_api_a2a_auth`; `test_protocol_pipeline_roundtrip`; `test_base` and
  `test_maf_runner` lose their `get_a2a_card` cases. The test agents elsewhere that define the
  method keep it unused. `TestAgentTools` in `test_api_mcp` (a tool for an agent the process does
  not host, the catalog text and never the instructions, the neutral text and its warning, id
  order, the allow-list).
- **Behaviour to expect:** a card's description is empty until `Module.describe` or (from 15) the
  overlay sets one, where six adapters published the agent's instructions or backstory; an MCP
  tool's text is the declared description or a neutral sentence, where it was the instructions
  (spec behavioural changes 31 and 33).

### Iteration 15: Registry config and store backends

- **Goal:** the registry is pluggable and store-backed; an instance reads descriptors another
  instance registered.
- **Files:** `core/config.py`, `core/registry.py` (the factory reads the block and applies the
  overlay), `identity/registry/base.py`, `identity/registry/redis_like.py`,
  `identity/registry/redis.py`, `identity/registry/valkey.py`, `identity/registry/dynamodb.py`,
  `identity/registry/testing.py`, `pipeline/io_handler.py`.
- **Steps:**
  1. `_RegistryConfig`, the defaults-only `_Registry*Config` subclasses,
     `_RegistryAgentOverlayConfig` (unknown keys refused); `AKConfig.registry: Optional = None`
     (spec Config changes).
  2. `StoreBackedAgentRegistry` (the hosted agents in process, the descriptors in a store),
     `_RedisLikeAgentRegistry`, the Redis, Valkey and DynamoDB backends over it, and
     `AgentRegistryContract`, which the in-memory registry's cases move into (spec 6).
  3. The factory's store branches, the dotted-path branch and the overlay: a wrapper over any
     backend whose `register` applies the entry and sets the final descriptor back on the agent,
     so the hosting process holds one record (spec 6, descriptor source 3).
  4. `IOHandler._warn_if_no_agents` (`pipeline/io_handler.py`) asks the registry for descriptors
     where it asked the runtime for hosted agents, and its advice names the shared registry
     beside loading the agent modules (spec 6, A2A card).
- **Verify:** `test_agent_registry` (all backends over fake drivers, factory, overlay,
  cross-instance read; the overlay on `agent.descriptor`, the run's actor subject following an
  overlaid `identity`); an overlaid description and version on the A2A card in
  `test_api_a2a_surface`; `test_config` registry cases; the no-agents warning in
  `test_pipeline_io_handler`; the `FakeCfg` stubs gain `registry = None`.

### Iteration 16: Catalog and exposure

- **Goal:** the catalog route serves descriptors, the protocol surfaces expose agents from
  `descriptor.exposed_on`, and the three removed config lists fail loudly.
- **Files:** `core/config.py` (the `_SurfaceConfig` base and its `mode="before"` validator under
  `_A2AConfig`, `_MCPConfig`, `_AGUIConfig`), `core/service.py`, `core/registry.py`
  (`AgentDescriptorPage.of`), `api/handler.py`, `api/mcp/akmcp.py`, `api/a2a/a2a.py`,
  `integration/agui/handler.py`, `integration/agui/queue_handler.py`; the example configs
  `aws-containerized/mcp/multi` and `k8s/openai-queue-mode/config.{kafka,nats}.yaml`.
- **Steps:**
  1. `ensure_agent_available` resolves through the registry, the hosted agents first; an unknown
     agent stays `ValueError("No agent available")` until 19 gives it the hidden agent's 404
     (spec 6).
  2. `GET /api/v1/agents?cursor=&limit=&tags=` over the agents exposed on `rest`, paged by
     `AgentDescriptorPage.of` (spec 6); filtering by caller is added in 19.
  3. MCP tool registration, A2A cards and AG-UI exposure read `exposed_on`; AG-UI resolves and
     lists from the descriptor, so the queue-mode handler serves an agent its process does not
     host; the removed-list validator; the example configs move to
     `registry.agents.<id>.surfaces` (spec 8.5 to 8.7, Config changes).
- **Verify:** new `tests/test_api_catalog.py`; `TestAvailability` in `test_agent_registry`;
  `test_config` cases for the removed lists; changed `test_api_mcp`, `test_api_a2a_surface`
  (exposure from `exposed_on`; a card and its routes for a descriptor the process hosts no agent
  for, now that availability resolves through the registry), `test_agui_handler`,
  `test_agui_queue_handler`, `test_pipeline_request_handler`.
- **Phase-end run (2026-11-18):** the full `ak-py` suite passes but for one local-only case
  (6699 passed, 127 skipped; `test_the_auth_package_is_gone` fails on a leftover untracked
  `auth/__pycache__` in this checkout), and isort, black and ruff are clean over `src` and
  `tests`. The CrewAI suites are among the skipped ones here (the extra conflicts with `test`);
  they last ran in iteration 14.

### Phase C as shipped

What changed in phase C after iteration 16, before it merged (2026-11-18). Each is recorded in
the spec section it changes.

- **Unknown agents (decision).** A request naming an agent the registry does not know will answer
  like a hidden one, a 404 `AgentNotFoundError`, from iteration 17a (spec 6, design refinement 9). It
  was planned as the first two steps of iteration 19 and moved ahead of iteration 18 on
  2026-11-19: see iteration 17a.
- **Empty surface warning.** `A2A._build` and `MCP._build` warn once when agents are known and
  none is exposed on the surface; the surface was otherwise mounted empty and silent (spec 6,
  8.6; `api/a2a/a2a.py`, `api/mcp/akmcp.py`).
- **Catalog entries.** `GET /api/v1/agents` returns each descriptor without its `identity`
  (`AgentDescriptor.catalog_entry`, `AgentDescriptorPage.catalog`); the registry still stores it
  (spec 2, 6; `core/model.py`, `core/registry.py`, `api/handler.py`).
- **Examples.** The four examples that expose agents over A2A or MCP declare a description for
  each agent: `api/mcp/multi`, `aws-containerized/mcp/multi` and `api/a2a/multi` with
  `Module.describe`, `k8s/openai-queue-mode` through `registry.agents` in both configs, since
  its two processes share the file.
- **Docs and skills.** The phase C part of iterations 27 and 28 landed here: the docs site
  (`api/a2a-server.md`, `api/mcp-server.md`, `api/agui-server.md`, `api/rest-api.md`,
  `integrations/agui.md`, `core-concepts/configuration.md`, `core-concepts/module.md`,
  `advanced/queue-mode-guide.md`), `ak-py/README.md`, the dev skills `ak-dev-architecture`,
  `ak-dev-new-framework-integration` and `ak-dev-testing-conventions`, and the user skill
  `ak-add-capabilities` with its evals.
- **Landing and feature pages.** An "Agent Registry & Catalog" card on the landing page's Connect
  tab (`FeatureExplorer/data.tsx`) and under Core Capabilities on the features page
  (`features.tsx`), both linking to the unreleased `configuration#agent-registry` section; the
  Redis, Valkey and DynamoDB marquee tiles name the agent registry among the stores they back;
  the MCP and A2A cards say where a tool's text and a card come from; and the What's New tip in
  `docs/docs/intro.md` and the Features list in `ak-py/README.md` each carry an Agent Registry
  entry. The tip was also cut down to its two current entries, Agent Registry and Identity and
  Access, on purpose (confirmed 2026-11-19); merging develop keeps the pruned list over the
  Human in the Loop entry #860 edited there. The `WhatsNewBanner` in `index.tsx`, the persona
  pages and the root `README.md` were left as they were.
- **Review follow-ups (PR #983, 2026-11-19).** Fixed from the review, each with a test:
  - The overlay is applied on read as well as at registration, and matches an id in another
    case (design refinement 12; `core/registry.py`).
  - The registry takes no TTL: the backends lost the parameter and a `ttl` under a store block
    is refused at load (design refinement 11; `core/config.py`, `identity/registry/`).
  - Store correctness: the redis-like document and index membership change in one transaction;
    `deregister` removes the store record before the local entry; DynamoDB listings scan with
    `ConsistentRead`; `AgentRegistry.is_empty()` answers an unnamed request and the startup
    check without a listing.
  - `ensure_agent_available(name, *, hosted=False)`: the direct thread handler asks for a
    hosted agent, so nothing is recorded for an agent only the registry knows; the queue-mode
    thread precheck and AG-UI's resolution run off the event loop, and AG-UI reads the
    descriptor once, from the hosted agent when there is one.
  - `Module.describe` refuses `tools`, `runner`, `supports_streaming` and `updated_at`, and
    restores the agent's descriptor when the registry refuses the registration. The overlay
    merges `identity` field by field, so an entry naming only its `subject` keeps the client
    credential the code declared.
  - An A2A card and its skills carry a neutral sentence when no description is declared, since
    the SDK drops an empty required field from the served JSON.
  - `_RegistryConfig` refuses unknown keys; the catalog decides a malformed cursor before it
    reads the registry; `IOHandler._warn_if_no_agents` cannot end the process.
  - `Agent.get_description()` is concrete and unread; an adapter that still defines
    `get_a2a_card` is warned once; the 22 test doubles that carried the dead method lost it.
  - The shared Redis-like driver no longer logs connection credentials at DEBUG (outside this
    change's diff, found by the review).
  - The duplicate-id rule is recorded as design refinement 10; `design.md` sections 4 and 10
    are in step with refinements 8 to 12.
- **Decided from the second review pass (2026-11-19).**
  - The direct `AGUIRequestHandler` lists, resolves and accepts as `default_agent` only the
    agents its process hosts (`serves_hosted_agents_only`); the queue-mode handler serves
    everything the registry knows. An agent the direct handler cannot run is a 404, where it
    was listed and then answered with a "could not be selected" 500 (spec 8.5).
  - An A2A card keeps naming the provider's scheme as its one security requirement, with no
    empty alternative, although an uncredentialed call still runs anonymous until
    authorization refuses it (spec 6, A2A card). The A2A page says what the server does.
  - `surfaces` without `rest` will refuse a chat request that enters by the REST API, not only
    hide the agent from the catalog: iteration 17b (design refinement 13). Until it lands the
    docs say what `rest` governs today.
  - The descriptor's description defaults to the description a framework keeps for the agent
    apart from its instructions (`Agent._native_description()`: OpenAI `handoff_description`;
    the `description` of an ADK, Pydantic AI, MAF, Claude or smolagents agent; nothing for
    CrewAI and LangGraph). A declared description replaces it and an empty declared one
    withholds it. Implemented with phase C, with a case per adapter on real SDK objects
    (design refinement 14).
- **Third review pass (2026-11-19).** Fixed, each with a test:
  - `Module.describe` writes the registry before the agent takes the descriptor, so a run during
    a slow store write never acts as described ahead of the record; after a registration error
    the store's record is the old one or the new one until the agent is described again (spec
    6, descriptor source 2).
  - `Module.load` rolls a failed load back agent by agent: the load's own error is raised, a
    cleanup failure is logged, and what could not be deregistered stays in the module for
    `unload()` to finish.
  - `AgentHandler.initialize` and, on the in-memory transport, `ScheduleManager.create` need the
    agent hosted, as the direct thread handler does.
  - The redis-like `is_empty` counts only index members that have a document; the contract
    round-trips a non-empty `surfaces`; an overlay set through the environment for a mixed-case
    id is tested from the variable.
  - The driver logs a fixed placeholder for a connection URL that does not parse.
  - Docs: a new agent with no `surfaces` is on every surface, since there is no allow-list any
    more; the bring-your-own contract example isolates its store per test; an undescribed
    agent's catalog entry is empty while its card and tool carry the neutral sentence.
  Declined: a server-side check of the index key's type before a registration (it guards a
  keyspace something else wrote into, where every registration fails loudly anyway), and
  reporting the Claude adapter's tools under `mcp__ak__<name>` (a policy names a tool as the
  application declared it; the prefix is the adapter's own serving detail, spec 9).
- **Deferred by the review.**
  - A runnable example of the shared registry (an IO process that does not import the agents):
    `examples/k8s/openai-queue-mode` still loads them in both processes. It needs the kind
    smoke to change with it, so it is left for iteration 29's examples pass.
  - Tool-reporting gaps per adapter, which matter once phase E gates on `descriptor.tools`:
    see Phase E.

## Phase D: Authorization (iterations 17, 17a, 17b and 18 to 20)

### Iteration 17: Authorizer

- **Goal:** an `authorization` block parses and the static authorizer answers every decision;
  nothing consults it yet.
- **Files:** `core/config.py`, `identity/__init__.py` (the lazy exports), `identity/authz/base.py`,
  `identity/authz/factory.py`, `identity/authz/static.py`, `identity/authz/testing.py`.
- **Steps:**
  1. `_AuthorizationConfig` (`type` and one section per built-in backend), the static section
     `_StaticAuthorizerConfig` with `_GrantConfig` and `_ToolPolicyConfig`, each refusing a key it
     does not take (the block itself only for a built-in type, so a bring-your-own authorizer
     keeps its own settings); the static type refused without its section;
     `AKConfig.authorization: Optional = None` (spec Config changes).
  2. `Decision`, `AuthorizerCapabilities`, the `Authorizer` ABC (spec 7).
  3. `StaticAuthorizer` with `GrantTable`, `ToolPolicyTable` and `SubjectMatcher` (the six
     subject forms, `tag:<name>`, `tiers`/`allow`/`deny`), the reason strings (spec 7).
  4. `AuthorizerFactory`, building every backend from the block alone, with the reserved engine
     names raising `AKConfigError`; `StaticAuthorizer.from_config` supplying the two lookups the
     static backend takes (the current runtime's registry, the tiers the system tools of an agent
     declare); `AuthorizerContract` (spec 7).
- **Verify:** new `tests/test_authorizer_static.py`; `test_config` authorization cases; the
  `FakeCfg` stubs gain `authorization = None`.
- **As built (2026-11-19):** settled along the way and written into spec 7 and the config
  section: the system tool tiers reach the static backend as a per-agent lookup handed over by
  the factory, not by the gate; `user:` never matches the anonymous principal; a `tag:` entry
  reads the registry only for a principal one of whose grants selects by tag, off the event
  loop, and once per question or listing (since 2026-11-25 not at all for a hosted agent,
  spec refinement 19); a second tool policy for one agent is refused. The
  gate of iteration 18 takes its authorizer from `AuthorizerFactory.get()` and lists through
  `authorizer.visible_agents`. No user documentation yet: the block does nothing until the gate
  consults it.
- **Amended (2026-11-23):** the static authorizer became one backend among several (spec
  refinement 15), before anything consults the block. Its policy moved from the block's own keys
  to a section named after it, `authorization.static.grants` and `authorization.static.tools`;
  `AuthorizerFactory.create` takes the block and nothing else, and the lookups moved from the
  factory into `StaticAuthorizer.from_config` as its defaults; a block of type `static` with no
  section is refused at load. The decisions themselves (subject forms, levels, tiers, allow and
  deny, the reasons) are unchanged. A `static` section left under another type is not refused,
  as an unselected provider's section is not; whether an engine should refuse it is a question
  for the iteration that ships the first engine.

### Iteration 17a: An unknown agent answers 404

Moved ahead of iteration 18 on 2026-11-19 (these were steps 1 and 2 of iteration 19). Iteration
18 wires the gate into `ensure_agent_available`, and the gate raises `LookupError` for an agent
the caller may not see. With no surface mapping that error yet, a hidden agent would answer 500
on REST chat, threads and schedules from iteration 18 until iteration 19. Landing the error and
its mapping first, for the one case that needs no gate (an agent that does not exist), means the
gate's `LookupError` is already a 404 the day it is wired in. It depends on nothing in iteration
17 and can land before it.

- **Goal:** a request naming an agent the registry does not know is a 404 `Agent '<name>' not
  found` on every HTTP route, where it was a 400 `No agent available`; a request naming no agent
  while none exists stays a 400.
- **Files:** `core/service.py`, `core/chat_service.py`, `api/handler.py`,
  `integration/thread/thread_chat.py`, `schedule/handler.py`.
- **Steps:**
  1. `ensure_agent_available` raises `LookupError(f"Agent '{name}' not found")` for a named
     agent the registry does not know, and in its `hosted=True` form for one this process does
     not host; a request naming none while none exists keeps its `ValueError` (spec 6, design
     refinement 9; settled 2026-11-18).
  2. `LookupError` maps to 404 with that text wherever the availability check is answered:
     `ChatService`'s presentation wrappers (the `PermissionError` to 403 branch landed in 3) and
     the chat route's SSE branch, the thread routes before any write, and the schedule routes'
     `_as_http_error` after its `KeyError` branch (spec 6, 8.1). AG-UI already answers 404 with
     this text from its own lookup and does not call the check, so it needs no change. The
     schedule tools carry the text in their `error`; MCP keeps `ToolError("Agent not
     available")`.
- **Verify:** the cases that pinned the unknown named agent as a 400 or a `ValueError`, now a
  404 and a `LookupError`, in `test_agent_registry` (`TestAvailability`),
  `test_chat_service_core`, `test_schedule_manager`, `test_schedule_tools` and
  `test_thread_integration` (the unknown agent and the one another process hosts); an unknown
  agent answering 404 on the chat route, JSON and SSE, in `test_api_http`.
- **As built (2026-11-23):** three things settled along the way, each written into spec 6 and
  refinement 9.
  - The error is `AgentNotFoundError` (`core/registry.py`, exported from `agentkernel.core`), a
    `LookupError` subclass carrying the one text, and every surface maps that class and not
    `LookupError`. The wrappers and the thread handlers catch around the whole run, where the
    `KeyError` a strict session load or a thread store raises, or one out of a hook, is a
    `LookupError` too: mapped by the base class those would have turned from a 500 into a 404
    reading as a missing agent. The gate of iteration 18 raises the same class.
  - `schedule/handler.py` is unchanged, against this entry's file list. No schedule route
    reaches the check: a task is created by a chat request, which the chat mapping answers
    (404), and an amendment cannot change a task's agent. A branch in `_as_http_error` would
    have been code no route runs.
  - Mapped beyond the list in step 2: the multipart chat route's SSE branch and the direct
    thread handler's two SSE branches, which raise before the stream opens like the chat
    route's; and the queue-mode thread edge (`_record_user_message`). The queue pipeline's
    runner and the deployment adapters answer through the wrappers and needed nothing: a
    queued request for an unknown agent makes the round trip and comes back 404, until the
    precheck of iteration 19 stops it at the edge.
  The user-facing change is in `rest-api.md` (Error Handling), `scheduling.md` and the
  `ak-py` README's status list.

### Iteration 17b: An agent off `rest` is not served over REST

Decided 2026-11-19 from the phase C review (design refinement 13). It builds on 17a, whose
`AgentNotFoundError` and 404 mapping it reuses, and lands before the gate so that iteration 18
adds the caller to a check that already knows the surface.

- **Goal:** a chat request that enters by the REST API and names an agent whose `surfaces`
  leaves out `rest` is answered like one for an unknown agent, and a request naming no agent
  runs the first agent that is on `rest`. Requests from A2A, MCP, AG-UI, the messaging
  integrations, the CLI and scheduled occurrences behave as before.
- **Files:** `core/model.py`, `core/service.py`, `core/chat_service.py`, `api/handler.py`,
  `pipeline/request_handler.py`, `pipeline/ws/handler.py`,
  `integration/thread/thread_chat.py`, `schedule/manager.py`, and the deployment entry points
  that set the principal on a chat body (the Lambda routers and the ECS WebSocket API; the Azure
  Functions handler this list named was removed by #984).
- **Steps:**
  1. `BaseChatRequest.surface: Optional[AgentSurface] = None`: the surface a request entered
     by. Set by the entry point where it sets `principal`, overwritten when a client sends one
     and kept out of the public schema like the other internal fields, and carried in the queued
     body to the runner.
  2. `ensure_agent_available(name, *, hosted, surface)` raises the unknown-agent `AgentNotFoundError`
     for a named agent not exposed on the surface; `AgentService.select(..., surface=)` defaults
     an unnamed request to the first hosted agent exposed on it, and the check raises
     `ValueError("No agent available")` when there is none. `ChatService.execute*` and
     `prepare_agent_handler` pass `req.surface`.
  3. Every REST-family entry point sets `surface="rest"`: the chat and multipart routes, the
     queue-mode chat route, the thread handlers, the WebSocket chat frames and the deployment
     routers. The A2A and MCP executors and AG-UI set their own, which their routes already
     enforce. Messaging, the CLI and a scheduled occurrence set none; `ScheduleManager.create`
     checks the task's agent against the surface of the request that creates it.
- **Verify:** `test_api_http` and `test_pipeline_request_handler` (an agent off `rest` is a 404
  with the unknown agent's body, named over chat, multipart and the queued route; the unnamed
  default skips it; a client-sent `surface` is overwritten); `test_thread_integration` (no
  thread written); `test_schedule_manager`; `test_api_a2a` and `test_api_mcp` (an agent on
  `a2a` or `mcp` only still runs when the request comes from that surface, queued and direct);
  `test_integration_roundtrip` and `test_cli_token` (unaffected). `rest-api.md` and
  `configuration.md` drop the sentence saying a named agent off `rest` is still served.
- **As built (2026-11-23):** the mechanism is the one above. What was settled along the way is
  written into spec 6 (Availability, Catalog) and refinement 13.
  - A client that sends `surface` is refused, not overwritten: the field joined
    `ChatRunRequest.INTERNAL_FIELDS`, so it is a 422 on the FastAPI chat routes and is left out
    of the published schema by the mechanism the other internal fields use. A chat body may
    carry any extra key as context for the pre-hooks and `surface` is a likely one; dropping it
    in silence would have changed what an agent sees. The entry points still assign it
    unconditionally.
  - `AgentService.select` applies the surface to a named agent as well as to the default, so it
    cannot select what the check would refuse. The unnamed request in the registry-wide form
    (the queue-mode thread edge) still asks only `is_empty()`: the default is the runner's to
    pick, and a per-request listing of the store was ruled out in phase C.
  - Files beyond the list: `pipeline/agent_runner.py` (the AG-UI branch prepares the handler
    itself and hands the body's surface on), `api/a2a/a2a.py`, `api/mcp/akmcp.py` and both
    AG-UI handlers (each names its own surface). `realtime/pool.py` is unchanged: a realtime
    edge names no surface. The Lambda runners needed nothing, since they answer through the
    wrappers.
  - The check runs where the agent runs. For a queued request that is the runner, judging by
    the descriptor the runner holds, so a `surfaces` overlay set only in the process that
    accepts requests narrows the catalog and the thread route but not a queued REST chat
    request, until the edge precheck of iteration 19. For A2A, MCP and AG-UI the runner's check
    is added to the edge's: an overlay at the edge can narrow what the hosting process declares
    and no longer widen it. The docs tell operators to declare a restriction in code or in
    configuration both processes read.
  - A queued streaming request for an agent kept off `rest` fails as one for an unknown agent
    does today: retries, then an error chunk. The edge precheck of iteration 19 turns both into
    a 404.
  - Open, for iteration 19: a task that names no agent, created by a REST request, runs the
    firing process's default whatever its `surfaces`, because an occurrence carries no surface.
    Keeping the creating surface on the task record would close it.
  - Tests: two shared fixtures (`surface_agent`, `kept_off_rest`) carry the cases across the
    suites; `test_chat_internal_fields` runs the client refusal over the five chat handlers.
    The CLI needed no new case: it selects with no surface, which `TestSelectionOnASurface`
    pins. User docs: `rest-api.md`, `configuration.md`, `module.md`, `scheduling.md`, the
    `ak-py` README and the `ak-add-capabilities` skill.

### Iteration 18: Access gate and Runtime enforcement

- **Goal:** a configured `authorization` block gates every run: agent level, session ownership,
  resume identity and the published tool filter; `ToolContext.access_level` is live.
- **Files:** `identity/authz/gate.py`, `core/runtime.py`, `core/module.py`, `core/service.py`.
- **Steps:**
  1. `AccessGate` with its sync and async twins: `authorize_agent` (`PermissionError`,
     `AgentNotFoundError`), `visible`, `visible_agents`, `tool_filter`, `authorize_session`,
     `validate_configuration` (the Q12 check reads `ungated_tool_names`, empty until phase E)
     (spec 7).
  2. `Runtime` gate sequence before the pre-hooks, the tool filter publication,
     `authorize_session` on the recorded owner, the resume identity check against the gate
     (spec 3).
  3. `Module.load` calls `validate_configuration`; `ensure_agent_available(name, principal)`
     gains the principal and the gate (spec 6, 7).
  4. The declared tiers on the system tools: sandbox and schedule tools, `write_kb` and
     `update_agui_state` at `WRITE`, the rest at the `READ` default (spec 2).
- **Verify:** new `tests/test_access_gate.py`; the gate cases in `test_runtime_principal`;
  changed `test_module`, `test_schedule_tools`, `test_sandbox_tools`.
- **As built (2026-11-23):** the four steps, with what was settled along the way written into
  spec 3, 6 and 7 and gathered as refinement 16.
  - **The caller's principal reaches the availability check in this iteration.** Step 3 gives
    `ensure_agent_available` the principal and the gate, and a missing principal is read as the
    anonymous one (it fails closed). With only the signature changed, every request through
    `ChatService` would have been checked as nobody and an authorized caller refused until
    iteration 19. So the callers pass it now: `AgentHandler.initialize` and
    `ChatService.prepare_agent_handler` take `principal`, `execute*` pass `req.principal`, and
    the thread handlers, `ScheduleManager.create`, the AG-UI handler, the queue runner's AG-UI
    branch and the realtime pool pass theirs. Files beyond the list: `core/chat_service.py`,
    `integration/thread/thread_chat.py`, `schedule/manager.py`, `integration/agui/handler.py`,
    `pipeline/agent_runner.py`, `realtime/pool.py`. What stays for 19 and 20 is each surface's
    own handling: the pipeline precheck, the catalog, AG-UI's and MCP's and A2A's listings and
    refusals. Until iteration 20 an AG-UI run the gate refuses surfaces as a 500 from
    `prepare_agent_handler`, since that route maps no refusal yet.
  - **The policy checks are the backend's** (`Authorizer.validate`, a no-op by default); the gate
    keeps the ungated-tools refusal, which it makes for any agent that reports ungated tools
    and not by runner class. The static backend learns whether roles are mapped through a third
    lookup, `roles_mapped`, filled from the `identity` block in `from_config`.
  - **`Module.load` validates with `registry_wide=False`.** The warnings about a grant naming an
    agent or a tag nothing carries need every module loaded; they are made by the
    `get_router()` call of iteration 19. A failed validation rolls the load back.
  - **A shared-channel session is matched on provider and namespace alone**, where the outline
    tried namespace and subject first for every owner.
  - **A request naming no agent** is decided for the default agent in the `hosted` form of the
    check; a default the caller may not see is `No agent available` (400), so the answer does
    not name an agent the request did not. The default is not chosen per caller.
  - **The gate's synchronous forms answer inside a coroutine** by running the question on a
    thread of their own (the check is synchronous under `ChatService.execute`). `Runtime`
    awaits the `async` forms. A remote engine therefore holds the event loop for the pre-run
    question on the direct async path; an authorizer may be awaited on more than one loop.
  - **`Runtime`** asks through `_admit`, with the descriptor of the agent in hand, so a run does
    not depend on the agent being registered in the current runtime; a stream the gate refuses
    is one error chunk for `AgentNotFoundError` as for `PermissionError`.
  - **Cost to revisit with the first engine:** building a run's filter asks the authorizer for
    the level, the allowed list and then once per denied tool for its reason. Over the static
    backend each is cheap, but a policy with `tag:` grants lists the registry for each.
    Amended 2026-11-25 (spec refinement 19): not for a run, whose agent is hosted and
    answers from its own descriptor. The listing per question remains for an agent hosted
    elsewhere; see Phase D as shipped.
  - **Tiers:** every sandbox tool and all five schedule tools are `write`, the reading ones
    included; `write_kb` and `update_agui_state` are `write`; the rest keep `read`.
  - No user documentation yet. The block now gates runs, but the catalog, the pipeline edge and
    the protocol surfaces do not consult it until iterations 19 and 20; the page is written in
    iteration 27 against the finished phase. `test_sandbox_tools` in the verify line is
    `test_sandbox.py`, and `test_module` needed no change (the load cases sit in
    `test_access_gate.py`).

### Iteration 19: Service, pipeline and schedule enforcement

- **Goal:** an unauthorized request is a 403 or 404 before anything is enqueued or run, a hidden
  agent answers exactly like the unknown one of iteration 17a, the catalog shows only visible
  agents, and a scheduled task whose owner lost access is skipped and recorded.
- **Files:** `core/chat_service.py`, `pipeline/request_handler.py`, `api/handler.py`,
  `schedule/handler.py`, `schedule/manager.py`, `schedule/store/*`. The unknown-agent 404 that
  was planned here landed in iteration 17a, which brought this iteration back under the size
  rule.
- **Steps:**
  1. The scheduled-trigger skip: `record_trigger(..., error=)`, the store's `last_error`, the
     403 reply and the warning (spec 8.1, 8.11).
  2. The pipeline precheck before `_enqueue_request` and in `RestHandler.request` (spec 8.3). It
     passes the request's surface, so the edge's own view of `surfaces` holds for a queued REST
     chat request (left to the runner by iteration 17b), and decides whether a task keeps the
     surface of the request that created it (the unnamed scheduled request, 17b's open point).
  3. The catalog filtered by `visible_agents`, each entry's `tools` and tool-backed `skills`
     narrowed to the caller; `get_router()` calls `validate_configuration` (spec 6, 7), with the
     hosted agents and the default `registry_wide=True`: this is the call that makes the
     warnings about grants `Module.load` leaves out (iteration 18).
  The caller's principal already reaches `ensure_agent_available` through `ChatService`, the
  thread handlers and `ScheduleManager.create` (iteration 18), so the direct routes answer 403
  and 404 before a session loads; what this iteration adds on the request path is the edge
  precheck of step 2 and the fire-time skip of step 1.
- **Verify:** 403/404 cases in `test_api_http`, with the parity case (an unknown agent and a
  hidden one answer with one status and body); `test_agui_handler`;
  `test_pipeline_request_handler` (the riskiest consumer: the precheck on a store-backed
  registry with no local agents); the fire-time skip in `test_schedule_principal`; visibility
  and the `tools` and `skills` narrowing in `test_api_catalog`.
- **As built (2026-11-23):** the three steps, with what was settled along the way written into
  spec 6, 7, 8.1, 8.3 and 8.11 and gathered as refinement 17.
  - **A task keeps the surface of the request that created it** (step 2's decision, 17b's open
    point): `ScheduledTask.surface`, carried by the trigger body when set. An occurrence is
    served the agents the creating request would have been, so a task naming no agent no longer
    reaches an agent kept off `rest`, and a named agent taken off the surface later is skipped
    at fire time. A schedule tool's task has no surface, as before.
  - **The precheck is not made by an accepting process whose registry knows no agent.** Such a
    process (no agent module loaded, no shared registry: `examples/aws-containerized/
    openai-dynamodb-scalable` is one) enqueued every request before, and would have answered
    every one 404. It leaves the answer to the runner. The precheck covers a named agent only;
    a request naming none is the runner's as well. One registry read per request, off the event
    loop. The producers outside `RestHandler` (WebSocket chat frames, the messaging and realtime
    edges, the deployment adapters' entry points) enqueue as before and are refused by the
    runner.
  - **A refusal on the protocol path is a reply, not an error.** `RestHandler.request` returns
    the `QueuedReply` the runner would have stored (404 or 403 with `{"error", "session_id"}`),
    which the A2A and MCP executors already read through `is_error`. How each protocol words it
    is iteration 20.
  - **The skip follows the availability check, with or without an `authorization` block.** A
    task whose agent was removed, or taken off the task's surface, was recorded as fired and
    answered 404; it is now skipped, recorded with `last_error` and answered 403, like one whose
    owner lost its level. A task naming no agent with none to default to keeps its 400, with
    the reason recorded. `_record_trigger` makes the check before it records, so a scheduled
    run is asked twice (there and in `AgentHandler.initialize`); a stream is one error chunk,
    since a raised refusal would be redelivered by the queue and recorded each time.
  - **`last_error` is the last occurrence's**, cleared by the next one that runs. The manager
    hands `error` to the store only when there is one, so a bring-your-own store written before
    the keyword keeps recording every occurrence that runs.
  - **The catalog** narrows each entry over the tools its descriptor records
    (`AccessGate.narrow`, by `filter_tools`), hosted or not, and only the entries of the page.
    `list_agents` takes the request. The three chat routers validate the policy at mount
    (`_validate_access`), which is where the registry-wide warnings are made; a registry that
    cannot be read then stops the mount.
  - Files beyond the list: `schedule/model.py` (the two fields), `identity/authz/gate.py`
    (`narrow`), `integration/thread/thread_chat.py` (the thread queue route asks once, not
    twice). `schedule/handler.py` needed no change (a task is returned whole, `last_error`
    included). `test_agui_handler` in the verify line needed no change: the AG-UI handler was
    handed the principal in iteration 18 and its own listing and refusals are iteration 20.
  - User documentation: the changes to documented behaviour are in the scheduling page (the
    kept surface, `last_error`, skipped occurrences), the configuration page (both processes
    of a split deployment decide), the README and the bundled skill. The `authorization` block
    itself, and what it does to the catalog, stay for iteration 27.

### Iteration 20: Protocol surface enforcement

- **Goal:** MCP, A2A, AG-UI and the realtime pool enforce agent access for the caller.
- **Files:** `api/mcp/akmcp.py`, `api/a2a/a2a.py`, `api/a2a/handler.py`,
  `integration/agui/handler.py`, `pipeline/realtime_pool.py`.
- **Steps:**
  1. MCP per-tool `AuthCheck` and list filtering (spec 8.6).
  2. A2A `get_cards(principal)` filtering, a served card's skills narrowed to the caller with
     `Vary: Authorization` and an ETag of the card as served, and the 403 (spec 8.7). The
     narrowing is `AccessGate.narrow` (iteration 19), which the catalog already uses.
  Since iteration 19 `RestHandler.request` refuses before the queue and returns the refusal as a
  `QueuedReply` (404 or 403), so both executors already stop an unauthorized call; what steps 1
  and 2 add on the call path is each protocol's own wording of it.
  3. AG-UI `/agents` narrowed by `visible_agents` and the 403 (spec 8.5). The handler already
     hands the caller's principal to `prepare_agent_handler` (iteration 18); its own check in
     `_resolve_agent` is what turns a refusal into a 403 or 404 where it is a 500 today.
  4. `RealtimeConnectionPool.dispatch` runs `ensure_agent_available(body.agent, body.principal)`
     on first connect (spec 8.4). The check is already made, through `prepare_agent_handler`
     with the input's principal (iteration 18); what remains is how a refusal reaches the edge.
- **Verify:** list filtering and `AuthCheck` in `test_api_mcp_auth`; card filtering and skill
  narrowing in `test_api_a2a_auth`; the 403 in `test_agui_handler`; the realtime pool tests.
- **As built (2026-11-25):** the four steps, with what was settled along the way written into
  spec 7, 8.4, 8.5, 8.6 and 8.7 and gathered as refinement 18.
  - **MCP.** Each agent tool carries an `async` check (`MCP._visible_to_the_caller`) that asks
    the gate at each request whether the caller may see the agent: FastMCP leaves the tool out
    of `tools/list` and answers a call to it as it answers an unknown tool. A call the precheck
    or the runner refuses (a 403 or 404 reply, since iteration 19 a reply and not an exception)
    is `ToolError("Agent not available")`.
  - **A2A.** `A2A` keeps the descriptors its cards were mounted with and decides from them, with
    no registry read per request. `get_cards(principal)` is the caller's catalog, narrowed by
    `AccessGate.narrow`; the card route is the SDK's with a `card_modifier`, so the ETag is the
    SDK's own, over the card as served; both answers say `Vary: Authorization`. Every protocol
    route carries a dependency that asks the gate before the SDK runs: a hidden agent is the
    bare 404 of a path that is not mounted, on all of its routes, and a visible agent the caller
    holds no level on is a 403. The a2a-sdk has no permission error, so the 403 could not come
    from the executor.
  - **AG-UI.** `_resolve_agent(agent_name, principal)` asks the gate with the descriptor it
    read, before the streaming check; `/agents` is `visible_agents` among what the handler
    serves; the bare route does not name a default the caller cannot have; `get_router()`
    validates the policy, for an app that mounts no chat router. Both handlers share it, so the
    queue-mode edge refuses before it enqueues.
  - **Realtime.** `dispatch` no longer raises the gate's refusal: `_refuse` sends the edge one
    terminal error chunk and holds the session back with the reconnect back-off. Raised, the
    refusal was retried by the queue for every audio frame of the call.
  - **Outside the file list:** `identity/authz/gate.py` (`visible_agents` takes the candidates
    to choose among) and `api/handler.py` (`_validate_access` moved to the handler base, so
    AG-UI can call it). `pipeline/realtime_pool.py` in the list is `realtime/pool.py` since the
    develop merge of #941.
  - **Changes with no `authorization` block:** the MCP wording of a 404 or 403 reply, the
    realtime refusal for an agent the runner does not host (told once, where each input was
    retried), and the bare AG-UI route's 404 for a default agent that has gone.
  - **Follow-up, 2026-11-25, after the commit:** what the router answered before any check ran.
    A2A routes are mounted per agent, so a method a route does not serve (405), a credential
    the provider refuses (401) and a trailing slash (a redirect) each told a mounted name from
    one that is not, the first and last for any caller; the iteration's own account named only
    the 401. `get_agent_routers()` now ends with one fallback route (`UnservedA2ARoute`), behind
    the identity dependency, which answers every request under `/a2a/<name>/` that no A2A route
    served with the 404 of an unmounted path. It stands aside without an `authorization` block.
    With the block, a wrong method on a real A2A route is a 404 where it was a 405 naming the
    method (refinement 18; `api/a2a/handler.py`, `test_api_a2a_auth`).
  - **Not covered, as after iteration 19:** WebSocket chat frames, the messaging edges and the
    deployment adapters' own entry points enqueue without an edge check; the runner refuses.
  - User documentation: the realtime internals page gains the refused call. The `authorization`
    block, and what it does on each surface, are still to be written (iteration 27's part for
    this phase), and the pages that say visibility is "not enforced yet" stand until then.
  - **Phase end:** the full `ak-py` suite ran with this iteration, as the test cadence asks at
    the end of a phase (7825 passed, 134 skipped; `test_the_auth_package_is_gone` fails on the
    leftover untracked `auth/__pycache__` of this checkout, as before), with the three checks of
    `make lint-check` (isort, black, ruff) run without syncing the environment, all clean, and
    the docs site built.

### Phase D as shipped

What changed in phase D after iteration 20, before it merged (2026-11-25). Each is recorded in
the spec section it changes.

- **The A2A fallback route.** A method a route does not serve, a credential the provider
  refuses and a trailing slash each told a mounted agent from a name that is not mounted. One
  route behind the agents' own (`UnservedA2ARoute`) answers them all alike; see the follow-up in
  iteration 20 and spec refinement 18.
- **Docs.** The phase D part of iteration 27 landed here, run with
  `ak-dev-sync-docs-from-branch`:
  - `advanced/identity-and-access.md` gains the Authorization section: the `authorization`
    block, grants (the six subject forms, agent ids, `*` and `tag:`), levels, visibility, what
    each surface answers, session ownership, scheduled tasks, the tool policy, the startup
    checks, split deployments and a bring-your-own authorizer.
  - The pages that said visibility is "not enforced yet" say what enforces it:
    `api/rest-api.md` (the caller's catalog, the 403), `api/a2a-server.md`, `api/mcp-server.md`,
    `api/agui-server.md`, `integrations/agui.md`, `core-concepts/configuration.md` (the block in
    the reference configuration, its environment form, the Visibility note) and
    `core-concepts/module.md`; `advanced/scheduling.md` says an occurrence is asked about its
    owner's level again when it fires. `architecture/execution-flow.md` gains the admission
    step, `advanced/queue-mode-guide.md` the block in both processes, and
    `integrations/overview.md` and `integrations/livekit.md` the grant a messaging sender or a
    realtime caller needs (`provider:messaging:<platform>`, `provider:realtime:livekit`).
  - Three leftovers of phase A that the iteration 27 check found, on `develop` as well: the
    human-in-the-loop, Slack and Telegram pages (and the bundled skill) still said the presser
    of an approval button reaches the run as `acting_user_id`. It is the run's principal.
  - `whats-new.md`, the tip in `intro.md`, an Authorization capability on the features page
    (linking into the unreleased docs, `/docs/next/`, until a release carries the section) and
    the Guard stage of the landing page; `ak-py/README.md` (the block's fields) and the root
    `README.md`. The landing page's announcement line is left on the released identity
    capability: it announces what a release carries.
  - The bundled user skill `ak-add-capabilities`, where it said visibility is not enforced.
- **From the review of the phase D pull request (#1011).**
  - A `tag:` grant listed the whole registry for each question, and on the direct chat path
    the first of them holds the server's event loop. `StaticAuthorizer` takes a
    `hosted_descriptor` lookup and asks it first, so a run reads the registry for no tag
    (spec refinement 19). `from_config` defaults it together with `descriptor_lookup`.
  - Still a cost: a process that hosts none of the agents it serves lists the registry once
    per agent it is asked about, for a caller holding a `tag:` grant (a narrowed catalog
    page, the A2A catalog, MCP `tools/list`).
  - `A2A.reset()` drops the cards, their descriptors, the executors and the client together.
    Five test fixtures reset the cards and left the descriptors of an earlier build behind,
    which a gate then listed with no card to show (`KeyError`).
  - Stale text: the two dev skills still said nothing consults the authorizer, the spec
    counted sixteen refinements, and the design's mirrors of refinements 16 to 18 were
    paragraphs. The mirrors are one point per decision now.
- **Changelog.** `develop` gained changelog fragments (#664) while the pull request was open, so
  phase D carries its own under `changelog.d/`, written with `ak-dev-sync-changelog-from-branch`
  against the last release (0.10.2, which holds phases A to C):
  - `603.added.md`: the `authorization` block, and that a tool policy does not stop a call yet.
  - `603.breaking.md`: the unknown agent's 404, `surfaces` governing the chat routes, the
    reserved `surface` key (spec behavioural changes 34, 38 and 39).
  - `603.breaking.1.md`: what code that extends OAK has to change (`AgentNotFoundError`,
    `list_agents`, `run_chat`, the `surface` argument; changes 34, 39 and 40).
  - `603.breaking.2.md`: the precheck at the accepting process, for a split deployment whose
    accepting process loads only some agent modules (change 40).
  - `603.changed.md`: skipped occurrences, `last_error` and a task's surface (change 41).
  - `603.changed.1.md`: MCP's `Agent not available` (change 42).
  - `603.fixed.md`: a realtime call for an agent the runner does not host (change 42).
  - No fragment: AG-UI's bare route (change 42) and the A2A answers of change 43, which exist
    only with the new block and are described on its page.
  - Phases E and F add their own fragments under the next free counter (`603.added.1.md`).
- **Stated in every one of those places:** a tool policy (`tiers`, `allow`, `deny`) is published
  for each run and narrows what the catalog and an A2A card list, and no framework adapter stops
  a call by it until phase E. Agent access, visibility and session ownership are enforced.
- **Not done here, left to iteration 28:** the `ak-dev-new-authorizer` dev skill, the evals of
  the bundled skills, and the user skills' own walk through an `authorization` block.

## Phase E: Framework tool gates (iterations 21 to 23)

Each adapter gate is one file plus one `tests/test_tool_gates_<adapter>.py`, grouped by
mechanism. Every suite asserts the native call keyword-for-keyword unchanged with no
`authorization` block.

A policy names tools by `descriptor.tools`, which an adapter fills with the tools declared on
its native agent (spec 6, descriptor sources). The phase C review found these gaps, to close or
to document as ungated in the iteration that gates the adapter, each with a case on real SDK
objects in `tests/test_tool_<adapter>.py`:

- Pydantic AI: a tool behind `toolset.prefixed(...)` or a `RenamedToolset` is reported under its
  inner name, not the name the model calls. The wrong name is worse than a missing one.
- LangGraph: tools in a compiled subgraph mounted as a node are not reported
  (`get_subgraphs(recurse=True)`).
- Google ADK: a `Workflow` nested in a `Workflow` is not walked, and a callable with no
  function name of its own is not reported under the name ADK's `FunctionTool` gives it: a
  callable instance (`Refund()` is served as `Refund`) and a `functools.partial` (served as
  `partial`) are both dropped.
- smolagents: managed agents the model can call are not reported, and the built-in
  `final_answer` is, so a deny-by-default policy would block every answer.
- OpenAI and MAF: tools of an MCP server, and of a handoff target, are not reported.

### Iteration 21: `ToolGate`, OpenAI, Pydantic AI, MAF and Claude

- **Goal:** the four adapters with a per-run hook hide denied tools at list time and refuse
  them at call time.
- **Files:** `core/tool.py` (`ToolGate`), `framework/openai/openai.py`,
  `framework/pydanticai/pydanticai.py`, `framework/maf/maf.py`, `framework/claude/claude.py`.
- **Steps:**
  1. `ToolGate.current(session)` and `deny_result(name, filter)` (spec 9).
  2. OpenAI: `is_enabled` as an AND with the AK check and the `ak_tool_gate` input guardrail at
     wrap time (spec 9, design refinement 4).
  3. Pydantic AI: `AKToolGateCapability` per run (`prepare_tools`, `before_tool_execute`)
     (spec 9, design refinement 2).
  4. MAF: `AKToolGateMiddleware` first in the per-run middleware list inside
     `_prepare_session` (spec 9).
  5. Claude: in `_native_options`, a denied `mcp__ak__<name>` leaves `allowed_tools` for
     `disallowed_tools`, and the HITL `PreToolUse` hook answers `deny` with the reason ahead of
     its approval branch (spec 9).
- **Verify:** `test_tool_gates_openai.py`, `test_tool_gates_pydanticai.py`,
  `test_tool_gates_maf.py`, `test_tool_gates_claude.py`.
- **As built (2026-11-25):** on `feature/603-tool-gates`. Settled along the way and written
  into spec 9 and refinement 20:
  - **`ToolGate.refusal(name, session=None)`** is the one question every hook asks, beside
    `current` and `deny_result`. It fails closed (`tool gate failed: <type>`) and gates nothing
    outside a run. New `tests/test_tool_gate.py`.
  - **A tool the filter never listed is refused**, so the undeclared tools the phase C review
    listed had to be closed here or refused:
    - OpenAI handoff targets and agents used as tools: closed. Their tools are declared under
      the agent the run starts with and gated (`OpenAIToolGate.reachable`).
    - OpenAI MCP servers, and a handoff that does not hold its agent: `ungated_tool_names`,
      so the agent does not load under `authorization`.
    - Pydantic AI prefixed and renamed toolsets: closed (`_served_tools`). A toolset listed
      only inside a run is left out of a gated run.
    - MAF: the functions of an MCP tool are refused. Not seen: the calls a nested agent makes
      inside a tool.
  - **OpenAI:** the gate goes on the native tools only when the block is configured, at wrap
    and in `attach_tool`; it is first among the tool's input guardrails.
  - **Pydantic AI:** step 3 named `before_tool_execute`; the call is answered through
    `wrap_tool_execute` with the reason as its result. A resumed approval of a tool denied by
    then becomes `ToolDenied(reason)`.
  - **Claude:** a denied tool the application approved by name leaves the run's
    `allowed_tools`; `_native_options` takes the session.
  - **Not run by a test:** an OpenAI call approved while paused and denied by the resume. The
    SDK runs a tool's input guardrails right before the function on every invocation
    (`run_internal/tool_execution.py`), which is where the gate answers.
  - **Left to iteration 23:** the warning for tools a provider runs (OpenAI hosted tools,
    Claude's built-in tools), and the realtime runners, which set no `ToolContext`, so the
    OpenAI gate stands aside on a realtime call.
  - **Docs and changelog, in step:** the Tool policy part of `advanced/identity-and-access.md`
    says which framework stops a denied tool and what is outside the gate; the short mentions
    in `core-concepts/configuration.md`, `ak-py/README.md` and the bundled
    `ak-add-capabilities` skill name the four frameworks. `changelog.d/603.added.md` (pending)
    is corrected the same way and `603.changed.2.md` records what the catalog now lists
    (spec behavioural change 44). Iterations 22 and 23 update both again.

### Iteration 22: ADK and CrewAI

- **Goal:** the two callback-driven adapters refuse denied tools through their native hook.
- **Files:** `framework/adk/adk.py`, `framework/crewai/crewai.py`.
- **Steps:**
  1. ADK: `before_tool_callback` AK-first on every reachable `LlmAgent`, returning
     `{"error": reason}` (spec 9).
  2. CrewAI: the process-wide `register_before_tool_call_hook` registered on first module load,
     returning `False` for a denied tool (spec 9).
- **Verify:** `test_tool_gates_adk.py`, `test_tool_gates_crewai.py`.
- **As built (2026-11-25):** both steps, with what was settled along the way written into spec
  9 and refinement 21:
  - **ADK:** `GoogleADKToolGate`. One walk (`agents`) serves the gate and `get_tool_names`:
    it adds agents used as tools and the nodes of a nested workflow, which closes the nested
    `Workflow` gap, and a bare callable is declared under the name ADK serves it by, which
    closes the callable-object and `partial` gap. The gate leaves ADK's transfer and
    structured-response tools alone.
  - **CrewAI:** `CrewAIToolGate`, a before hook and an after hook. Step 2 expected CrewAI's own
    blocked-by-hook line to reach the agent; the after hook puts the reason in its place. The
    delegation tools are left alone and an agent that may delegate declares its coworkers'
    tools. Registered with the public `register_*_hook` functions, so the application's hooks
    registered earlier run ahead of the gate: a refusal still holds, since any hook that
    blocks a call blocks it.
  - **Both** are put in place only when the block is configured, as the OpenAI gate is.
  - **Not covered:** a tool the model provider runs on ADK (Google Search, code execution),
    for which ADK calls no callback; a CrewAI tool not run through an executor; a
    hierarchical crew's manager, whose coworkers' tools are declared only under an agent that
    may delegate.
  - **Verified through the overlay only:** CrewAI is not installed beside the test extra, so
    `test_tool_gates_crewai.py` is skipped in the ordinary run and was run with
    `uv run --no-sync --with "crewai>=1.15.0,<2.0.0"`, against CrewAI 1.15.18.
  - **Docs and changelog, in step:** the table in `advanced/identity-and-access.md` gains the
    two frameworks and the points on agents a run can reach and on moves between agents; the
    short mentions and the pending `603.added.md` name six frameworks; `603.changed.2.md`
    covers spec behavioural change 46 as well.

### Iteration 23: LangGraph, smolagents and realtime; Q12 live

- **Goal:** the two wrap-time adapters gate the tools AK binds, report the ones it cannot, and
  refuse to start under `authorization` when any tool is ungated; the realtime pool checks the
  filter before `execute_tool`.
- **Files:** `framework/langgraph/langgraph.py`, `framework/smolagents/smolagents.py`,
  `pipeline/realtime_pool.py`.
- **Steps:**
  1. LangGraph: the bind-time wrapper with `metadata={"ak_gated": True}`;
     `ungated_tool_names` over unmarked `tools_by_name` entries (spec 9).
  2. smolagents: `forward` wrapped at wrap time with `__ak_gated__`; `ungated_tool_names` over
     unmarked tools (spec 9, design refinement 4).
  3. The realtime tool check: `_execute_tool_and_reply` is gone since #845 (the native session runs
     its own tools), so `ToolFilter.allows(name)` is checked inside each framework's native
     realtime session, the OpenAI and ADK realtime runners' own tool seams (spec 8.4, 9).
- **Verify:** `test_tool_gates_langgraph.py`, `test_tool_gates_smolagents.py`, the realtime
  gate cases; the Q12 refusal cases in `test_access_gate`; `test_cross_surface_parity`
  unchanged.
- **As built (2026-11-25):** the three steps, with what was settled along the way written into
  spec 9, 8.4 and refinement 22:
  - **LangGraph:** `LangGraphToolGate`, as step 1 has it. The walk includes compiled subgraphs,
    which closes the phase C gap. The `ToolNode` `wrap_tool_call` hook was considered and left:
    it is kept in a private attribute of a compiled graph.
  - **smolagents:** `SmolagentsToolGate`, as step 2 has it, installed only under the block.
    Managed agents' tools are declared and gated, `final_answer` and managed-agent calls are left
    alone (closing the phase C gap), and a code agent on a remote executor is ungated as a whole.
  - **Realtime:** step 3 needed no seam of its own. The OpenAI and ADK gates are already what the
    native sessions call; the connection now publishes a filter, the room's (the intersection of
    every speaker's), which settles the open point of spec 8.4. OpenAI's realtime session answers
    a denied tool `Tool <name> not found`.
  - **The warning left from iteration 21:** `Agent.provider_tool_names` on OpenAI, ADK and Claude,
    logged once per agent by `validate_configuration`. MAF's hosted tools are not reported: the
    adapter cannot name a hosted tool given as a dict.
  - **Q12 refusal cases:** on real agents in the LangGraph, smolagents and OpenAI gate suites, and
    with a stub in `test_access_gate.py`, which also holds the warning.
  - **`test_cross_surface_parity`:** unchanged and passing. One existing test changed:
    `test_realtime_pool.py`'s stub of `Runtime._publish` takes the filter.
  - **Docs and changelog, in step:** the framework table in `advanced/identity-and-access.md`
    covers all eight frameworks and realtime, the not-yet caution is gone, and the startup checks
    name the refusal and the warning; the short mentions and the pending `603.added.md` say every
    framework; new `603.breaking.3.md` for the agents that no longer load under the block; and
    `603.changed.2.md` covers behavioural change 48.
  - **Phase E's code is complete.** Left open: whether a participant who joins a call opened by
    someone else may speak to the agent at all (only their tools are narrowed today).

### Phase E as shipped

What phase E delivered, and what it settled beyond the iteration plans, before it merged
(2026-11-26). Each point is recorded in the spec section it changes.

- **Code.** `ToolGate` in `core/tool.py` and a gate in all eight adapters (iterations 21 to 23),
  with the realtime call gated through the room's filter and the Q12 refusal live. Spec
  refinements 20 to 22 hold what building them settled: a gate refuses a tool the agent does
  not declare; what a run can reach is declared under the agent it started with; a framework's
  own control-flow tools are not gated; a gate that changes a native object is put in place only
  under the block; a realtime room runs its tools as all of its speakers.
- **The phase C review's undeclared tools.** Closed: Pydantic AI prefixed and renamed toolsets,
  LangGraph compiled subgraphs, ADK nested workflows and callable objects, smolagents managed
  agents (and `final_answer` no longer declared), OpenAI handoff targets and agents used as
  tools. Refused under the block instead: an OpenAI agent's `mcp_servers` and a handoff that
  does not hold its agent (`realtime_handoff` among them).
- **Docs.** Written iteration by iteration, then checked at the end of the phase:
  `advanced/identity-and-access.md` (the framework table, the realtime room, the startup refusal
  and warning), `core-concepts/configuration.md`, `ak-py/README.md`, the bundled
  `ak-add-capabilities` skill; and in the end-of-phase pass, What's New, the features page's
  Authorization capability, the landing page's Guard point and the root `README.md` Guard row.
  Added at the user's request (2026-11-26): one diagram of authentication and authorization
  together, components and flow, as a Mermaid flowchart under *How it fits together* on the
  identity page and as `AccessFlowDiagram`, a closer look below the sandbox's on the features
  page. Both name the providers and the frameworks, so the docs-sync, identity-provider and
  framework-integration skills list them among the roll calls to update.
- **Changelog.** Phase D's pending `603.added.md` corrected in place, since it has not been
  released, where the phase D plan expected a new `603.added.1.md`; `603.changed.2.md` (what the
  catalog lists) and `603.breaking.3.md` (the agents that no longer load under the block) added.
- **Dev skills.** `ak-dev-architecture` and `ak-dev-testing-conventions` in step with each
  iteration, and `ak-dev-new-framework-integration` gains Step 4b, the tool gate a new adapter
  must ship (its rules, the mechanisms by framework, the test suite and the checklist items).
  That closes what iteration 28 step 2 left for phase E.
- **Review of #1018** (spec section 9, "As built (review of #1018)"). Fixed: OpenAI tools the SDK
  runs in the process (a local shell, `LocalShellTool`, `ApplyPatchTool`, `ComputerTool`,
  `CustomTool`) were counted as the provider's and are now ungated, so the agent does not load (and,
  as a follow-up, a shell environment or tool type the adapter does not know is ungated too, a tool
  with no `name` is refused by its type's name, and a test fails when an SDK upgrade adds a tool type);
  MAF now hides a denied tool (`AKToolOfferMiddleware`) and puts both middleware first on the
  native agent, so the application's middleware never sees a refused call and a denied approval
  tool never pauses; ADK's `FinishTaskTool` is a control-flow tool; CrewAI's before hook goes first
  and a call is decided by the tool's declared name; LangGraph names every native tool instance;
  smolagents code agents ran their tools outside the run's context on the local executor and so
  were not gated; a realtime participant the authorizer cannot answer for leaves the room no tool,
  whoever speaks next, instead of failing the input (the second review round caught that another
  speaker's input had restored the room's tools), and is asked about again at most once a second. The docs, changelog and bundled skill now say a denied tool is
  stopped on every framework and hidden from the model on four. Declined: moving the Claude
  refusal hook ahead of the application's `PreToolUse` hooks, since the SDK combines their
  decisions with deny first whatever the order.
- **Known limits, each in the spec:** OpenAI's realtime session answers a denied tool `Tool <name>
  not found`; MAF's hosted tools given as dicts are not reported, and a call to a hidden MAF tool
  bound with `approval_mode="always_require"` is still put to a person before it is refused; a tool a LangGraph node calls
  without a `ToolNode` is seen by nothing; CrewAI is verified through the uv overlay only.
- **Left open:** whether a participant who joins a call opened by someone else may speak to the
  agent at all. Today their presence only narrows the room's tools.

## Phase F: Credentials (iterations 24 to 25b)

### Iteration 24: Credential store

- **Goal:** an encrypted `CredentialStore` with four backends exists behind a factory; nothing
  writes to it yet.
- **Files:** `core/config.py`, `identity/credential/store.py`, `identity/credential/in_memory.py`,
  `identity/credential/redis_like.py`, `identity/credential/redis.py`,
  `identity/credential/valkey.py`, `identity/credential/dynamodb.py`,
  `identity/credential/testing.py`.
- **Steps:**
  1. `_CredentialsConfig`, its store models and `_ExchangerConfig`;
     `AKConfig.identity.credentials` (spec Config changes).
  2. `CredentialStore` ABC, `CredentialCipher` (AES-GCM, key through the `secret` capability),
     the four backends, `CredentialStoreFactory`, `CredentialStoreContract` (spec 5).
- **Verify:** the store and cipher cases of new `tests/test_identity_credentials.py` (contract
  over in-memory and the redis-like and DynamoDB backends through fake drivers, cipher round
  trip, TTL).
- **As built** (2026-11-26, branch `feature/603-credentials`; spec section 5 "As built" and
  refinement 23):
  - The store encrypts and decrypts itself (`put` / `get` concrete on `CredentialStore`, backends
    implement `_write` / `_read` / `_remove` / `_clear` over ciphertext), so iteration 25's broker
    takes no cipher. `CredentialStore.shared` makes a shared store refuse to be built without a key.
  - `CredentialError` lands here, for a value that does not decrypt; `put` of an expired credential
    is a `ValueError`.
  - New on the shared driver: `_RedisLikeDriver.set_with_expiry` (one `SET ... PX`), with its cases
    in `test_shared_drivers.py`. DynamoDB items carry `expires_at`, checked on read, and
    `expiry_time` for DynamoDB's TTL.
  - Config: the store blocks refuse a `ttl`, `_CredentialsConfig` refuses unknown keys,
    `inbound_ttl` must be positive; cases in `test_config.py` (`TestCredentialsConfig`).
  - Exports added to `agentkernel.identity`. No user docs or changelog fragment yet: nothing reads
    the store until iteration 25, which documents the capability as a whole.

### Iteration 25: Exchange, broker and retention

- **Goal:** the inbound credential is retained by reference for the run and read through
  `ToolContext.credentials`; `passthrough` is the only exchanger.
- **Files:** `identity/credential/exchange.py`, `identity/credential/broker.py`,
  `identity/provider/request.py`, `core/runtime.py`, `core/tool.py`, `pipeline/agent_runner.py`,
  `deployment/aws/containerized/akagentrunner.py`, `deployment/aws/serverless/akagentrunner.py`.
- **Steps:**
  1. `TokenExchanger`, `IssuedToken`, `PassthroughTokenExchanger`, `TokenExchangerFactory` with
     the reserved names raising; `TokenExchangerContract` (spec 5).
  2. `CredentialBroker` with its cache key (spec 5).
  3. `RequestAuthenticator` mints and stores `credential_ref` with `min(exp, inbound_ttl)`;
     `release` deletes it; `Runtime.run`/`stream` and every runner call `release` in `finally`;
     `ToolContext.credentials` returns the live broker (spec 3, 4, 8.3).
- **Verify:** the remaining `test_identity_credentials` cases (broker, no token in a queue body
  or log line, deletion on both paths, reserved exchanger names).
- **As built** (2026-11-26; spec sections 4 and 5 "As built", refinement 24):
  - Retention is explicit: `CredentialManager.retain` (new `credential/manager.py`, which also holds
    the store, the exchangers, `release`, `forget` and the broker) is called by the identity
    dependency, the MCP executor (each tool call), the pipeline WebSocket gateway and the CLI (the last two for the
    connection); authentication keeps nothing. Released by `Runtime` and `AgentRunner.process`;
    forgotten by the gateway and the CLI when the connection or session ends.
  - `deployment/aws/containerized/akagentrunner.py` no longer exists (#870): the ECS containers run the
    pipeline `AgentRunner`, so its release covers them, and ECS REST modes retain through the
    dependency. Not done here, so moved to **iteration 25b**: the Lambda authorizer, the Lambda REST
    router and WebSocket handler, the ECS WebSocket handler and the serverless runner's release. Those
    deployments keep no credential until then, and the docs say so.
  - Added: the startup refusal of an `in_memory` credential store on a broker transport
    (`AgentRunner._validate_credential_store`, also from `IOHandler`).
  - Docs: an identity page section ("Credentials for downstream calls"), the configuration reference,
    the `ak-py` README, the bundled `ak-add-capabilities` skill, and `changelog.d/603.added.1.md`.
- **Iteration 25b (added): AWS adapters.** The Lambda REST router retains from the request's
  `Authorization` header when it rebuilds the principal (never the authorizer, whose result is
  cached); the Lambda and ECS WebSocket handlers retain for the connection at `$connect` and forget at
  `$disconnect`; the serverless runner releases; per-frame renewal of a connection credential whose
  token has no `exp` (pipeline and ECS gateways).
  - **As built** (2026-11-26; spec section 4 "As built" and refinement 25): the router retains where a
    run starts (`_send_to_queue`, `_handle_agent_chat`), not when it parses a request, so a poll keeps
    nothing. `AWSWebSocketHandler.on_disconnect` forgets for both WebSocket deployments. Renewal goes
    through the store (`CredentialManager.renew`), so Lambda frames renew as well as the pipeline and ECS
    gateways. `CredentialManager.require_shared_store` refuses an `in_memory` store on the queued Lambda
    router and the Lambda connection routes, and backs the broker-transport check. Tests in
    `test_deployment_identity.py` (the router, both WebSocket APIs, the serverless runners),
    `test_identity_credentials.py` (renewal, the shared-store rule) and `test_pipeline_ws.py`.

### Phase F as shipped

What phase F delivered, and what it settled beyond the iteration plans, before it merged
(2026-11-26). Each point is recorded in the spec section it changes.

- **Code.** Iterations 24, 25 and 25b (added): the encrypted credential store (`CredentialCipher`,
  in-memory, Redis, Valkey and DynamoDB backends, `CredentialStoreFactory`,
  `CredentialStoreContract`), the process-wide `CredentialManager`, exchange (`passthrough` only,
  `TokenExchangerContract`), `CredentialBroker` and `ToolContext.credentials`. A request's credential is
  retained by the identity dependency (REST, A2A, AG-UI, threads), the MCP executor (each tool
  call, not the verifier FastMCP asks on every request) and the Lambda
  REST router, and a connection's by the pipeline, ECS and Lambda WebSocket handlers and the CLI; it is
  released by `Runtime`, the pipeline `AgentRunner` and the serverless runners, renewed by every frame
  when its token has no `exp`, and forgotten when the connection ends. Spec refinements 23 to 25 hold
  what building it settled: the store encrypts, so no caller handles ciphertext; retention is each
  surface's explicit call through one manager, never a side effect of authentication (the Lambda
  authorizer's cached result made that necessary); renewal goes through the store, so Lambda renews
  too. An `in_memory` store is refused wherever one process keeps a credential and another reads it.
- **Review of PR #1023** (2026-11-26), each change in the spec section it touches:
  - the broker reads the run's own inbound credential before its cache, keys the cache on a digest of
    it, and never caches `passthrough`, so no copy of the inbound token outlives the run;
  - renewal is `CredentialStore.touch`, which extends only a live entry in one step, so a disconnect
    between two frames is final; DynamoDB reads are strongly consistent;
  - the identity dependency keeps nothing for `GET`, `HEAD` or `OPTIONS` or on a WebSocket handshake,
    and the Lambda authorizer builds no manager;
  - `require_shared_store` decides by `CredentialStoreFactory.is_shared`, and the ECS WebSocket API
    calls it too;
  - the CLI renews before each prompt, one bearer parser serves the dependency and the Lambda router,
    and a failed delete is logged by type alone;
  - a second CodeRabbit round: one `Authorization` header rule for the authorizer and the Lambda
    router (two that disagree count as none), the Lambda direct route releasing in a `finally`, both
    AWS `$connect`s forgetting a credential whose connection row failed, and the in-memory read never
    deleting an entry renewed since its lookup;
  - the re-review: a request every HTTP surface answers without a run (a refusal, a failed send)
    releases its credential (`CredentialManager.release_unclaimed` and `released_on_error`), on the
    pipeline, direct REST, thread and AG-UI routes and A2A's shared `request()`.
- **Docs.** Written iteration by iteration, then checked at the end of the phase: the identity page's
  "Credentials for downstream calls" section and its deployment notes, `core-concepts/configuration.md`,
  `ak-py/README.md`, the bundled `ak-add-capabilities` skill; and in the end-of-phase pass, a seventh
  step and a credential store node in both diagrams of *How it fits together* (the Mermaid one and
  `AccessFlowDiagram` on the features page), the features page's Identity and access capability, What's
  New and the intro tip, the root `README.md` Guard row, the Redis, Valkey and DynamoDB items of the
  landing page's integrations ("credential stores"), the AWS serverless README and the bundled
  `ak-cloud-deploy` skill.
- **Changelog.** `603.added.1.md`, corrected in place as iteration 25b closed the AWS gap it named.
- **Dev skills.** `ak-dev-architecture` and `ak-dev-testing-conventions` in step with each iteration;
  `ak-dev-new-identity-provider` asks a provider to keep `exp` in `claims`, and
  `ak-dev-sync-docs-from-branch` counts credential stores among the store backends whose integration
  items list what they back.
- **Known limits, each in the spec or the docs:** only `passthrough` ships, so a downstream API that
  checks its audience refuses the forwarded token; a queued message delivered again after its run
  started finds its credential gone; an authenticated request that runs no agent leaves its encrypted
  entry to expire within `inbound_ttl`; the Terraform modules and the chart provision no credential
  table, cache access or key.
- **Left open:** an exchange flow (RFC 8693, Entra on-behalf-of, ID-JAG; design Q19), and wiring the
  frameworks' own MCP clients to the broker (spec 5: a tool calls `token_for` itself).

## Phase G: Tests, docs and skills (iterations 26 to 28)

The docs and skills for phases A and B landed with phase B itself (PR #937: the identity page,
the docs-site and README updates, the landing-page tiles, `ak-dev-new-identity-provider` and the
user-skill updates), those for phase C with phase C (see "Phase C as shipped"), and the docs for
phase D with phase D (see "Phase D as shipped", decided 2026-11-25: a phase is not merged with
its user documentation behind it), the docs and dev skills for phase E with phase E (see
"Phase E as shipped"), and those for phase F with phase F (see "Phase F as shipped"), so
iterations 27 and 28 cover the one dev skill phase D still owes (`ak-dev-new-authorizer`) and
re-verify the rest.

### Iteration 26: Test walk

- **Goal:** the spec's Testing section is fully covered and the whole suite and lint are clean.
- **Files:** any test file the walk finds short.
- **Steps:** walk the spec's Testing section file by file; confirm every new file exists, every
  listed patch target resolves and every deleted file is gone; run the full suite and
  `make lint-check-all`.
- **Verify:** `cd ak-py && uv run pytest` green; `make lint-check-all` clean.
- **As built (2026-11-27, branch `feature/603-tests-docs-skills`):** the walk was a script over the
  section (every named file, test class, contract suite and fixture present, the deleted files and
  removed names gone) and a read of each bullet's claims against the tests, every gap checked
  against the code before a change. Everything named exists except `test_ecs_io_handler.py` and
  `test_ecs_agent_runner_schedule.py`, which #962 deleted when ECS moved onto the shared pipeline;
  their cases live in the shared pipeline suites. Eighteen claims were short and are now tested:
  `get_description()` answering with the prompt beside an empty catalog description (Pydantic AI,
  smolagents, Claude) and MAF's case on a real `agent_framework.Agent`; `Module.describe`
  replacing a native description; the OIDC card's per-skill requirement and the trailing-slash
  body; `RoleMapperContract` over a dotted mapper; the CLI through the real `static` provider; the
  owner kept and the principal never stored by the Valkey (redis-like) and DynamoDB session stores;
  a session another principal owns answered 403 by the chat service; `ToolContext.principal` and
  `access_level` having no setter; the refused-credential 401 on every schedule route; a `/chat`
  body `user_id` answered 400 on the JSON and SSE paths; SSE parity in text and headers; a task's
  `surface` kept by the model and each schedule store; the queue precheck's 403 on the SSE,
  multipart and base routes; the allow-list decided before the level; every sync form of the gate
  inside a running loop; and a hidden agent that cannot stream at the AG-UI queue edge. Two stale
  test leftovers went (a body `user_id` in a delivery fixture, an unused helper parameter). Each new
  case was checked by breaking what it guards (eight mutations, all caught). The spec's Testing
  section now records where cases moved and what the build settled differently (its "As built
  (iteration 26)" notes: MAF hides a denied tool; Claude's gate follows the application's hook,
  since a deny wins in any order; an unnamed schedule is not prechecked; a bare token at the API
  Gateway authorizer is a 401). `make lint-check-all`'s checks ran with `uv run --no-sync`, since
  the target's `uv run --dev` re-syncs the virtual environment. Left open: the session owner record
  is a plain `owner` key in `Session._data`, which `Session.set` and `Session.delete` change
  unguarded, unlike the reserved `ak.` keys; and the Azure Functions passages outside the Testing
  section (section 8.9's handler note, behavioural change 22) are for iteration 27.

### Iteration 27: Docs site and READMEs

- **Goal:** the docs site and the package READMEs describe the implementation.
- **Files:** `docs/docs/advanced/identity-and-access.md` (new) and the sixteen existing pages
  listed in the spec's "Documentation, skills and examples" section; `ak-py/README.md`,
  `README.md`; the `ak-deployment` READMEs and chart comments listed there.
- **Steps:**
  1. Run `ak-dev-sync-docs-from-branch` over the branch; write the new advanced page from spec
     sections 2 to 8 and the design's worked example, including the operator note that scheduled
     tasks and threads from before the change are recreated or migrated outside the system. Its
     supported-providers table lists Auth0 as a supported provider served by the `oidc` type,
     with the configuration block spelled out (tenant issuer, API identifier audience, namespaced
     roles claim), beside Cognito, Entra, Firebase, the static provider and any other OIDC issuer
     (decided 2026-11-10); `configuration.md` says the same where it lists the provider types.
  2. Confirm the Terraform resources need no change (the connections table keeps its `user_id`
     hash key; the authorizer Lambda keeps its `handler_path` contract).
  3. Landed with phase C, re-verify here: `api/a2a-server.md` says a card is built from the
     agent's descriptor (not by the adapter's `get_a2a_card()`, which is gone), shows
     `Module.describe` and `registry.agents.<id>.description` as the way to give a card its
     description and version, and notes that an agent registered after a process mounted its A2A
     routes is served there after a restart (spec 6, A2A card); `api/mcp-server.md` says the same
     of an agent's MCP tool (spec 8.6). What the access gate changes on each of these pages
     (caller filtering, the 403 and 404) landed with phase D, with the Authorization section of
     the identity page, the What's New entry and the features-page capability. The call-time tool
     gates landed with phase E and the credentials with phase F; re-verify both here.
- **Verify:** `grep -rnF -e AuthValidator -e Authoriser -e acting_user_id -e mcp.agents
  -e a2a.agents -e agui.agents -e userId -e get_a2a_card docs/docs ak-py/README.md README.md
  ak-deployment` (fixed strings, one `-e` per term, so no term is lost to a line break in the
  pattern and a dot matches only a dot) returns only the Gmail API's `userId="me"` and the
  sentences that say the three lists and `get_a2a_card` were removed; `docs/versioned_docs/`
  is frozen and is not searched. The docs site builds (`NODE_ENV=production`, 6 GB heap).
- **As built (2026-11-27):** a re-verification, since every phase's docs landed with that phase. The
  verify grep returns only Gmail's `userId="me"` and the sentences that say the names were removed;
  every `user_id` left in the docs is a record's owner field, the connections table's key, ADK's
  own run option or a session-id example. The identity page lists Auth0 as an `oidc` configuration
  with its block spelled out, and `configuration.md`, `ak-py/README.md` and the root `README.md` name
  it with the other providers; the page carries the migration note for threads and tasks recorded
  before the change. `api/a2a-server.md` and `api/mcp-server.md` build a card and a tool from the
  descriptor, show `Module.describe` and the per-id configuration, and say when the IO process needs
  a restart. The Terraform is unchanged (the connections tables keep their `user_id` hash key, the
  authorizer its `handler_path`). The per-framework tool gate table matches the code (MAF hides a
  denied tool, which iteration 26 corrected in the spec). One change: the identity page's Azure
  Functions bullet is gone, since `develop` removed `AzureFunctions.handler` (#984), and spec 8.9
  and behavioural change 22 say so. The rest of the Azure Functions docs (its deployment page, the
  overview and intro mentions, the examples list naming the removed examples, scheduling's "a 400
  on Azure Functions") and the `ak-azure/serverless` Terraform module still standing are #957's
  remaining iterations, not this issue's. No changelog fragment: nothing a user sees changed.

### Iteration 28: Skills

- **Goal:** the dev and user skills match the implementation.
- **Files:** `.agents/skills/ak-dev-architecture/SKILL.md`,
  `.agents/skills/ak-dev-testing-conventions/SKILL.md`,
  `.agents/skills/ak-dev-new-messaging-integration/SKILL.md`,
  `.agents/skills/ak-dev-new-framework-integration/SKILL.md`, new
  `.agents/skills/ak-dev-new-identity-provider/SKILL.md` and
  `.agents/skills/ak-dev-new-authorizer/SKILL.md`; `ak-py/src/agentkernel/skills/ak-cloud-deploy/`,
  `ak-add-capabilities/`, `ak-add-integration/` with their `evals/evals.json`.
- **Steps:**
  1. Run `ak-dev-sync-skills-from-branch` over the branch; write the two new dev skills from
     spec sections 4 and 7 and their contract suites.
  2. Landed with phase C, re-verify here: `ak-dev-new-framework-integration` describes the
     adapter contract without `get_a2a_card`, with `get_tool_names` and `_tool_descriptions` in
     its place (the card comes from the descriptor), and the stub agent in
     `ak-dev-testing-conventions` lost the method. The tool gate, `ungated_tool_names` and
     `provider_tool_names` landed with phase E (Step 4b; see "Phase E as shipped"); re-verify them
     here. Verify no update is needed for `ak-dev-write-spec`,
     `ak-dev-review-pr`, the other `ak-dev-new-*` skills, `ak-build`, `ak-init` and `ak-test`.
  3. Wherever `ak-add-capabilities` and `ak-cloud-deploy` list the identity providers, Auth0 is
     named as a supported provider with its `oidc` block (decided 2026-11-10), and the
     `ak-dev-new-identity-provider` skill says a new OIDC issuer is a configuration before it is a
     subclass.
- **Verify:** the iteration 27 grep extended to `.agents/skills` and
  `ak-py/src/agentkernel/skills` returns nothing new; the `ak-dev-testing-conventions` table
  names every file the spec's Testing section adds, changes or deletes.
- **As built (2026-11-27):** `ak-dev-new-authorizer` is new, written from section 7, the code in
  `identity/authz/` and `AuthorizerContract`: it rules out a dotted-path `Authorizer` first, then
  covers the contract (a missing level is `None`, which the access gate turns into a 404 or a 403 by
  visibility; a refusal's reason is what the model reads; the list forms equal the walk;
  `capabilities.lists_resources` is declared and read by nothing yet; `validate` raises only for a
  hosted agent), one instance on more than one event loop, the config section, replacing a
  reserved name with a factory branch, the tests and the docs. `docs/docs/agent-skills.md` lists it
  (twenty-one developer skills) and `ak-dev-architecture` points to it. Re-verified with no change:
  `ak-dev-new-framework-integration` (no `get_a2a_card`; `get_tool_names`, `_tool_descriptions`,
  `ungated_tool_names`, `provider_tool_names` and the tool gate step), the testing skill's stub
  agent, `ak-dev-new-messaging-integration` (`namespace`, the authorizer bypass), the other
  `ak-dev-new-*` skills, `ak-dev-write-spec`, `ak-dev-review-pr`, `ak-init`, `ak-build`, `ak-test`
  and `ak-add-integration`; Auth0 is named with its `oidc` block wherever the bundled skills list
  providers, and `ak-dev-new-identity-provider` puts the configuration before the subclass. Changed:
  `ak-dev-architecture` still said a messaging button press reaches the run as `acting_user_id`
  (it is the run's principal); `ak-dev-new-identity-provider` gave Azure's functions as its sync
  host; the testing skill's table gained rows for the six files the spec names that it lacked
  (`test_agui_state`, `test_api_multipart_fields`, `test_ecs_websocket_routes`,
  `test_livekit_edge_adapter`, `test_model`, `test_thread_manager`). The bundled skills: the
  phase D evals were owed, so `ak-add-capabilities` gains `cap-authorization-grants` and
  `cap-credentials-downstream` (with the credentials block and a `token_for` tool in the skill to
  ground the second), its description names access control and downstream credentials, and
  `ak-cloud-deploy` says to put the same `authorization` block in every process that accepts
  requests or runs agents (with `deploy-authorization-every-process` and
  `deploy-credentials-shared-store`) and drops its Azure Functions identity bullet. The verify grep
  finds only the sentences that say the names were removed and the evals' `must_not_contain`
  entries. No changelog fragment: the skill changes complete features whose fragments are pending
  (`603.added.md`, `603.added.1.md`).

### Phase G as shipped

What phase G delivered (2026-11-27), on `feature/603-tests-docs-skills`:

- **Tests (iteration 26).** The spec's Testing section walked claim by claim: eighteen cases added
  or strengthened, two stale leftovers removed, each new case checked by a mutation; the section's
  "As built (iteration 26)" notes record where cases moved and what the build settled differently.
- **Docs (iteration 27).** A re-verification, the phases' docs having landed with them: one change,
  the identity page's Azure Functions bullet, gone with #984.
- **Skills (iteration 28).** `ak-dev-new-authorizer`, the evals phase D owed, and four corrections.
- **Changelog.** None: nothing a user sees changed beyond features whose fragments are pending. A
  `docs:` or `test:` PR title needs no fragment; a `feat:` or `chore:` one needs the `no-changelog`
  label with that reason.
- **Left open, outside this issue:** #957's iterations 3 and 4 (the Azure Functions docs page and
  mentions, the bundled skills' Azure Functions sections and the `deploy-azure-serverless` eval, the
  `ak-azure/serverless` Terraform module). Raised with the user, not yet decided: the session owner
  record is a plain `owner` key that `Session.set` and `Session.delete` change unguarded.

## Phase H: Session owner, engines and token exchange (iterations 29 to 35, with 30b)

Replanned 2026-11-27: `design.md` section 13 and Q21 to Q25, `spec.md` section 10 and refinements 26
to 28. Built on `feature/603-tests-docs-skills`, after phase G's iterations, at the user's request
(2026-11-27), so phases G and H share a PR; the examples are Phase I.

### Iteration 29: The session owner record

- **Goal:** the owner is `ak.owner`, unwritable through `Session.set` and `Session.delete`, and an
  unreadable record refuses every principal.
- **Files:** `core/base.py`, the five rebuilding stores under `core/session/`, `identity/authz/gate.py`.
- **Steps:** spec 10.1.
- **Verify:** `test_session_identity.py`, `test_sessions_valkey.py`, `test_sessions_dynamodb.py`,
  `test_access_gate.py`, `test_runtime_principal.py`; then the full suite.
- **As built (2026-11-27, on `feature/603-tests-docs-skills` at the user's request rather than a new
  branch):** `Session.Keys.OWNER` is `ak.owner`; `Session.set` and `delete` refuse `ak.` keys and the two
  cache keys; the constructor, `_record_owner` and `clear()` write `_data` directly; `_restore` is the
  one unchecked writer (the public `Session.from_stored` since the review of PR #1042), used by the five
  stores' `load` and by the realtime connection's per-turn copy, a sixth rebuild site the spec missed
  and the realtime suite caught; `authorize_session` refuses an
  owner record it cannot read. Tests: `TestReservedSessionKeys` and the owner cases in
  `test_session_identity.py`, the unreadable-owner case in `test_access_gate.py`, and
  `test_session_restore.py` (new: Redis, Cosmos DB and Firestore `load` over a fake driver). Eleven
  mutations, one per rule and one per rebuild site, all caught. Documented in the same iteration since
  `Session.set` is released API: `core-concepts/session.md`, the identity page's *Sessions*,
  `ak-dev-architecture`, `ak-dev-testing-conventions`, and `changelog.d/603.breaking.4.md` (so
  iteration 35 no longer writes it). Full suite: 8424 passed, 135 skipped.

### Iteration 30: The shared tool policy

- **Goal:** `TieredAuthorizer`, `AgentTags` and `SubjectMatcher.forms` exist and `StaticAuthorizer` is
  built on them, its behaviour unchanged.
- **Files:** `identity/authz/tiered.py`, `identity/authz/tags.py` (new), `identity/authz/static.py`,
  `core/config.py` (`_TieredAuthorizerConfig`).
- **Steps:** spec 10.2.
- **Verify:** `test_authorizer_static.py` passes unchanged; `test_authorizer_tiered.py` (new).
- **As built (2026-11-30):** `tiered.py` (`PolicyTable`, `ToolPolicyTable` with its section,
  `TieredAuthorizer` with the tool methods moved verbatim from `StaticAuthorizer`), `tags.py`
  (`AgentTags`, with `of_current_runtime()` for the engines) and `subjects.py` (`SubjectMatcher` moved,
  plus `forms`, re-exported from `static.py`); `StaticAuthorizer(TieredAuthorizer)` keeps its
  constructor, `from_config`, logger and messages; `_TieredAuthorizerConfig` is the base of
  `_StaticAuthorizerConfig`. `test_authorizer_static.py`, `test_access_gate.py` and `test_api_catalog.py`
  pass unchanged; `test_authorizer_tiered.py` is new. Eleven mutations, all caught (a first run found
  the declared-tier case hidden behind an allow-list; the test was fixed). Full suite: 8443 passed, 135
  skipped. No user-visible change, so no docs or changelog;
  `ak-dev-architecture`, `ak-dev-new-authorizer` (an engine extends `TieredAuthorizer`) and
  `ak-dev-testing-conventions` follow.

### Iteration 30b: The mapping and `EngineAuthorizer`

- **Goal:** an engine can be written as one question, asked in the names a `mapping` gives, with
  tool decisions handed to it when `mapping.tool` is set. No engine ships yet. Added 2026-11-30
  (design 13.5, Q26 and Q27 settled), before the engines so they are built on it.
- **Files:** `identity/authz/mapping.py`, `identity/authz/engine.py` (new), `identity/errors.py`
  (`AuthorizerError`), `identity/authz/testing.py` (`policy_rows`, `EngineToolContract`),
  `identity/__init__.py`, `core/config.py` (the mapping models, `_EngineAuthorizerConfig`).
- **Steps:** spec 10.2a, 10.6.
- **Verify:** `test_authorizer_mapping.py`, `test_authorizer_engine.py` (new: the contract twice over a
  table-backed engine, `EngineToolContract`, a dotted-path subclass through the factory),
  `test_config.py`; `test_authorizer_static.py` still unchanged.
- **As built (2026-12-01):**
  - `identity/authz/mapping.py` (`Subject`, `AuthorizerMapping`), `identity/authz/engine.py`
    (`EngineQuestion`, `EngineAuthorizer`), `AuthorizerError`, six config models
    (`_SubjectMappingConfig`, `_ResourceMappingConfig`, `_LevelMappingConfig`, `_ToolMappingConfig`,
    `_AuthorizerMappingConfig`, `_EngineAuthorizerConfig`), five lazy exports. No engine section is
    wired into `_AuthorizationConfig` yet and the factory is unchanged: iteration 31 adds the first.
  - Found while building, each written back into spec 10.2a (and design 13.5 where it is a rule):
    - `EngineQuestion` carries the `principal` beside its subjects. Spec 10.5 has `authzen` send
      groups, roles, namespace and `anonymous` as subject properties, which the subjects alone do
      not hold, and a proprietary system deciding on claims needs the same.
    - The constructor refuses `tools` beside `mapping.tool` as well as the config model: a
      bring-your-own engine reads both from `model_extra`, where no model checks them, and the deny
      list would then be dropped without a word.
    - Only an answer that is `True` approves, and a batch answered with the wrong number of answers
      is an `AuthorizerError`: an engine's response object is truthy whatever it says.
    - The engine's exception is neither the cause nor the context of the `AuthorizerError` (raised
      outside the handler), so a traceback cannot print a token held in its text.
    - `require_typed` wants the type as literal text before the first colon; a brace outside a
      placeholder and an empty `tool.names` value are refused; a subclass with no `name` is a
      `TypeError` at construction.
    - A question two candidates share (a tag both carry) is asked once in a listing.
    - `AuthorizerMapping.subject(form, principal=None)` is public: `subjects` is built on it and
      `PolicyRows` (new, `identity/authz/testing.py`) writes the contracts' rows with it.
  - `EngineToolContract` states its own policy (`GRANTS`, `TOOL_RULES`, `SYSTEM_TIERS` over one
    agent) and gives `policy_rows(mapping)` and `system_tiers` for the fixture. An engine fixture
    in iterations 31 to 33 loads `policy_rows(...)` and nothing else; for `openfga`, whose mapping
    never sends `everyone`, the `*` grants write no row and the fixture adds the public tuples.
  - Tests: `test_authorizer_mapping.py` (70), `test_authorizer_engine.py` (162: `AuthorizerContract`
    three times, in OAK's names, with every name remapped and with tags left out; `EngineToolContract`
    twice), `test_config.py` (+12). 57 of 57 mutations caught
    (a local mutation script, not committed). `test_authorizer_static.py` and `test_authorizer_tiered.py` unchanged.
    Full suite: 8687 passed, 135 skipped (8443 before, plus these 244).

### Iteration 31: `casbin`

- **Goal:** `authorization.type: casbin` answers the one question from a model and a policy file.
- **Files:** `identity/authz/casbin.py`, `identity/authz/casbin_model.conf`, `identity/authz/factory.py`,
  `identity/__init__.py`, `core/config.py`, `ak-py/pyproject.toml` (the `casbin` extra), `uv.lock`.
- **Steps:** spec 10.3, 10.8.
- **Verify:** `test_authorizer_casbin.py` (the contract three times, `EngineToolContract` twice, own
  cases), `test_config.py`.
- **As built (2026-12-01):**
  - `identity/authz/casbin.py` (`CasbinAuthorizer`), the packaged `casbin_model.conf` (in the wheel:
    `uv_build` ships every file under the package), `_CasbinAuthorizerConfig` and
    `_AuthorizationConfig.casbin`, the factory branch behind `require_extra`, the lazy export, the
    `casbin` extra (`casbin>=1.43.0,<2.0.0`). `uv lock` added `casbin 1.43.0` and `simpleeval 1.0.8`
    and changed no other pin; uv 0.11.26 also rewrote the markers of about twenty existing entries.
  - Three departures from spec 10.3, written back into it (refinement 29, design 13.1):
    - No `g2` level order in the packaged model. A level is the highest yes over every mapped level,
      so the order changed no answer; without it nothing is added to the enforcer at construction
      and the packaged model is not a special case.
    - A batch runs in one `asyncio.to_thread` hop, not on the calling loop. Measured: an `enforce`
      that matches nothing costs 0.1 ms over 50 rules, 0.3 ms over 200, 3 ms over 2000, and a level
      is one per subject, level and resource (65 ms for seven subjects over 2000 rules).
    - Startup checks beyond "missing or unparsable": Casbin drops a line of an unknown rule type
      without a word, and raises for a rule of the wrong length, a request with a domain, a matcher
      that is no expression or a model with no matcher only on `enforce`. Each is an `AKConfigError`
      when the authorizer is built (the line by its number, the rule shown, the rest by one question
      asked of the loaded files).
  - A property to document in iteration 35: one yes among a caller's subjects is enough, so a deny
    rule in an operator's own model refuses only the subject it names.
  - Tests: `test_authorizer_casbin.py` (140: `AuthorizerContract` three times, handed over, through
    `from_config` and with every name remapped; `EngineToolContract` twice; the packaged model, an
    operator's model, each refused file, where the enforcer runs), `test_config.py` (+13),
    `test_authorizer_static.py` (the factory: the reserved names without `casbin`, the missing extra
    named). 30 of 30 mutations caught (a local mutation script, not committed). The venv has no `casbin` until it is
    synced, so the file is skipped in a plain run and was run through an overlay:
    `uv run --no-sync --with "casbin>=1.43.0,<2.0.0" pytest tests/test_authorizer_casbin.py`.
    Full suite in the venv: 8700 passed, 136 skipped (the casbin file among the skipped).
  - User docs: only the sentences that had become false were corrected (the reserved names in the
    identity page, the README's `authorization.type` and the skills table). The `casbin` subsection,
    the README's fields and the changelog fragment stay iteration 35's.
  - Open point for iteration 32, before a remote engine ships: a run asks for the level once to be
    admitted (`core/runtime.py:501`), again inside `filter_tools`, and once more inside `check_tool`
    for each tool refused by its tier (`identity/authz/gate.py:199-207`). That is free for `static`
    and a scan for `casbin`; for `openfga` and `authzen` each is a round trip. Decide there whether
    the gate hands the level it already holds to the tool questions.

### Iteration 32: `openfga`

- **Goal:** `authorization.type: openfga` answers by batch check, a listing of agents included
  (planned with list-objects for the listing; spec refinement 30 has why not).
- **Files:** `identity/authz/openfga.py`, `identity/authz/openfga_model.fga`, the factory, the exports,
  config (`_OpenFGAMappingConfig`), the `openfga` extra.
- **Steps:** spec 10.4, 10.8; first settle the placeholder user, the identifier encoding and the
  batch check (planned against a running OpenFGA; settled from its source and its CLI's engine, since
  no server could be started).
- **Verify:** `test_authorizer_openfga.py` (the contract three times and `EngineToolContract` twice
  over a fake synchronous client, own cases; the `...Live` classes against a real server, not run).
- **As built (2026-12-02):** the departures from spec 10.4 are in the spec (10.4, 10.2a and
  refinement 30), not restated here.
  - Files: `identity/authz/openfga.py` (`OpenFGAAuthorizer`), the packaged reference model in two forms
    (`openfga_model.fga`, and `openfga_model.json` as the API takes it; both in the wheel),
    `_OpenFGAAuthorizerConfig`, `_OpenFGAMappingConfig` and `_OpenFGASubjectMappingConfig`,
    `_AuthorizationConfig.openfga`, the factory branch behind `require_extra`, the lazy export, the
    `openfga` extra (`openfga-sdk>=0.10.6,<0.11.0`). `uv lock` added `openfga-sdk 0.10.6` and
    nothing else (its dependencies were already locked). Outside the engine, the open point of
    iteration 31 decided: `Authorizer.check_tools` and `EngineAuthorizer.MAPPING_MODEL`.
  - No OpenFGA server could be started in the session (the session's permission check refused it,
    twice), so the three points the steps left to a running server were settled another way:
    - from OpenFGA 1.23's source (`pkg/tuple/tuple.go`, `internal/validation`, the API's field
      rules, the server's defaults) and the SDK's (0.10.6);
    - in OpenFGA's own engine, through `fga model test` (the CLI's built-in instance): the rules for
      a name, the placeholder user, the typed wildcard as a check's user, and then every check the
      adapter makes for every contract principal, 378 in all, under the packaged model and under
      the same model with every type and relation renamed, with the fake's answers as the
      expectations. All agree;
    - what is left is the HTTP batch check as a server answers it. The `...Live` classes at the end
      of `test_authorizer_openfga.py` run the contracts and those probes against a real server:
      `docker run -d --rm -p 8080:8080 openfga/openfga run`, then
      `AK_TEST_OPENFGA_URL=http://localhost:8080 uv run --no-sync --with "openfga-sdk>=0.10.6,<0.11.0"
      pytest tests/test_authorizer_openfga.py -k Live`. **Not run yet.**
  - Left as it is: `narrow` asks `filter_tools` for each agent of a catalog listing, a level each.
    Worth batching if a listing over a remote engine is slow.
  - Tests: `test_authorizer_openfga.py` (212, and 92 `...Live` ones skipped without a server:
    `AuthorizerContract` three times, `EngineToolContract` twice, who a caller is, the encoding, the
    batch, each failure, each refused setting, the client, the model in both forms, the factory),
    `test_config.py` (+19), `test_authorizer_static.py` (+9), `test_authorizer_tiered.py` (+5),
    `test_authorizer_mapping.py` (+6), `test_authorizer_engine.py` (+19), `test_access_gate.py`
    (+3), `test_runtime_principal.py` (+1), and 13 more in `test_authorizer_casbin.py` from the
    contracts' new cases. 102 of 102 mutations caught (a local mutation script, not committed). The
    venv has neither SDK, so the openfga and casbin files are skipped in a plain run and were run
    through overlays. Full suite in the venv: 8762 passed, 137 skipped.
  - User docs: only the sentences that had become false (the reserved names in the identity page,
    the README's `authorization.type`, the skills table). The `openfga` subsection and `check_tools`
    under *Bring your own authorizer* were owed to iteration 35.

### Iteration 33: `authzen`

- **Goal:** `authorization.type: authzen` asks an Authorization API 1.0 decision point.
- **Files:** `identity/authz/authzen.py`, the factory, the exports, config.
- **Steps:** spec 10.5, 10.8.
- **Verify:** `test_authorizer_authzen.py` (the contract four times and `EngineToolContract` twice
  over an `httpx.MockTransport` decision point, the batch and its fallback for a missing endpoint).
- **As built (2026-12-02):** the departures from spec 10.5, and what was not built and why, are in
  the spec (10.5 and refinement 31), not restated here.
  - Files: `identity/authz/authzen.py` (`AuthZENAuthorizer`, and `SubjectProperties`, which renders the
    properties of a subject), `_AuthZENAuthorizerConfig` and `_AuthZENSubjectPropertiesConfig`,
    `_AuthorizationConfig.authzen`, the factory branch behind `require_extra("auth", ...)`, the lazy
    export. No new dependency: `httpx` is in the `auth` extra already, so `uv.lock` is untouched.
    `cedar` is the one name still reserved.
  - Checked against the specification's own text (the final Authorization API 1.0 of 11 January 2026,
    sections 5 to 7, 9 and 10) and against Cerbos's source (`internal/svc/authzen_svc.go` and
    `internal/server/conf.go` at `f8b73175ed`), since Cerbos is the decision point of the example
    (Q25). No decision point was started in the session, and the test file has no classes that need
    one: a decision point cannot be loaded with a policy through the API, so a live run is specific
    to a product, and iteration 37's example is that run.
  - Tests: `test_authorizer_authzen.py` (262: `AuthorizerContract` four times, handed over, through
    `from_config`, in an existing policy's names where the policy works out the caller from the
    attributes alone, and with no batch endpoint; `EngineToolContract` twice; who a caller is; the
    batch; the missing endpoint; each failure; each refused setting; the client; the factory),
    `test_config.py` (+26), `test_authorizer_static.py` (+2). 123 of 123 mutations caught (a local
    mutation script, not committed); two survived a first run and each got its test (the default
    subject of a batch about two callers, and the `type` description naming `authzen`). The file runs
    in the plain venv, which has `httpx`. Full suite in the venv: 9052 passed, 137 skipped (8762
    before, plus these 290); with the `casbin` and `openfga` overlays the authorizer files are 1475
    passed, 92 skipped.
  - User docs: only the sentences that had become false (the reserved names in the identity page, the
    README's `authorization.type`, the skills table). The `authzen` subsection was owed to
    iteration 35.
  - For iteration 37: the Cerbos example sets `subject_properties: {roles: cerbos.roles}` when its
    policy is written on roles, or matches `P.attr.subjects` in a condition under the role every
    caller holds (`user`, the subject type); its policy has a resource kind for `agent` and one for
    `tag`.

### Iteration 34: `rfc8693` and the agent's identity

- **Goal:** an `exchangers[]` entry of `type: rfc8693` exchanges at a token endpoint as the run's agent.
- **Files:** `identity/credential/rfc8693.py` (new), `identity/credential/exchange.py`,
  `identity/credential/broker.py`, `identity/credential/manager.py`, `identity/credential/testing.py`,
  `core/tool.py`, `core/config.py`.
- **Steps:** spec 10.7, 10.8.
- **Verify:** `test_identity_rfc8693.py` (a file of its own, where this entry first named
  `test_identity_credentials.py` for all of it), `test_identity_credentials.py`; the full suite.
- **As built (2026-12-02):** the departures from spec 10.7 are in the spec (10.7 and refinement 32),
  not restated here.
  - Files: `identity/credential/rfc8693.py` (`RFC8693TokenExchanger`), `_RFC8693ExchangerConfig` and
    `_ExchangerConfig.rfc8693`, the factory branch behind `require_extra("auth", ...)`, the lazy
    export; and the agent's identity handed to every exchange, through `exchange.py`, `broker.py`,
    `manager.py`, `testing.py` (a new `agent` fixture) and `core/tool.py`. No new dependency: `httpx`
    is in the `auth` extra, so `uv.lock` is untouched. `entra_obo` and `id_jag` stay reserved.
  - Checked against RFC 8693 (sections 2.1 and 2.2) and RFC 6749 (2.3.1, 3.2, 5.2) as published, and
    against Keycloak's token exchange docs and source (`BasicAuthHelper`,
    `StandardTokenExchangeProvider` at `e49d6d32e5`), since Keycloak is the authorization server of
    the example. No authorization server was started in the session; iteration 38's example is the
    first run against one.
  - Tests: `test_identity_rfc8693.py` (new, 125: `TokenExchangerContract` twice, as the default client
    and as the agent's own; the request; the client an exchange is made as; how it authenticates; the
    answer and its expiry; each refusal; each refused setting; the factory; the exchanger behind the
    real broker), `test_identity_credentials.py` (+6: the agent's identity from a tool, `for_run` and
    the manager to the exchanger, `passthrough` ignoring it, the reserved names, the missing extra),
    `test_config.py` (+26). 118 of 118 mutations caught (a local mutation script, not committed, run
    in three slices since a command is capped at ten minutes). Full suite in the venv: 9209 passed,
    137 skipped (9052 before, plus these 157).
  - User docs: only the sentences that had become false (the identity page's *Exchange* point, the
    README's exchanger sentence, the configuration page's comment). The rest was owed to iteration 35.
  - For iteration 38 (the Keycloak example): what the realm must hold is in spec 10.7 (*What
    Keycloak needs*). Keycloak refuses with a 400, `invalid_request` and a description, which the
    debug log shows.

### Iteration 35: Phase H docs, skills and changelog

- **Goal:** everything a user or contributor reads names the three engines, the mapping onto an
  existing policy system, and `rfc8693`.
- **Files:** `docs/docs/advanced/identity-and-access.md` (a subsection per engine under *Authorization*,
  a new one on plugging into an existing policy system: `mapping`, engine-decided tools and the
  `EngineAuthorizer` subclass for a proprietary system; *Startup checks*, *Bring your own
  authorizer*'s reserved list, `rfc8693` under *Credentials for
  downstream calls*), `docs/docs/core-concepts/configuration.md`, `ak-py/README.md`, `docs/docs/whats-new.md`,
  the features page's *Identity and access* points, `INTEGRATION_ROWS` items for Casbin, OpenFGA and AuthZEN
  (role `Identity`); `ak-dev-architecture` (*Identity and Access*), `ak-dev-testing-conventions` (the new
  test files), `ak-dev-new-authorizer` (an engine extends `EngineAuthorizer` and implements one question; only
  `cedar` stays reserved);
  `ak-add-capabilities` and `ak-cloud-deploy` with their evals.
- **Steps:** `ak-dev-sync-docs-from-branch`, `ak-dev-sync-skills-from-branch`,
  `ak-dev-sync-changelog-from-branch`. Fragments: `603.added.2.md` (the three authorizers, their `mapping` and engine-decided tools), `603.added.3.md`
  (`rfc8693`; folded into `603.added.1.md` in the review of PR #1042); `603.breaking.4.md` landed with iteration 29; correct `603.added.1.md`, which says only
  `passthrough` ships. Write "Phase H as shipped".
- **Verify:** the full suite; `make lint-check-all`'s checks (with `uv run --no-sync`); the docs build.
- **As built (2026-12-03):** no package code changed; everything below is documentation, skills, evals
  and changelog fragments.
  - **The identity page.** Under *Authorization*: *Policy engines* (the three types, the one question
    an engine is asked, and that an engine that cannot answer approves nothing), *Casbin*, *OpenFGA*,
    *AuthZEN* and *An existing policy system* (the `mapping`, its keys and defaults, engine-decided
    tools); the engines' checks under *Startup checks*, their reach under *Where the block goes*, and
    `check_tools` and the `EngineAuthorizer` subclass under *Bring your own authorizer*. Under
    *Credentials for downstream calls*: *Token exchange (`rfc8693`)* (the settings, the agent's client
    on its descriptor, what a tool sees on a refusal, what Keycloak asks for) and *Bring your own
    exchanger* (the `agent` argument). The overview table, the diagram and its walk-through name the
    engines.
  - **The other pages.** `core-concepts/configuration.md` (the reference YAML with the three sections,
    the `mapping` and an `rfc8693` entry, the environment variables, and a YAML comment that still said
    a tool call was not refused, stale since phase E), `ak-py/README.md`, the root `README.md`,
    `whats-new.md` and the intro tip, `installation.md` (the two new extras), `agent-skills.md`.
  - **The site's React pages.** The features page's *Authorization* and *Identity and access*
    capabilities, `AccessFlowDiagram`, and three integrations with their logos (Casbin's and OpenFGA's
    own, AuthZEN under the OpenID mark).
    - A departure from this entry: the engines' role is `Authorization`, not `Identity`, and the Guard
      stage's set is renamed *Identity and access* and takes both roles. An engine is not an identity
      provider, and the set's name is the docs page's own.
  - **Skills.** `ak-add-capabilities` (*Policy engines* under *Granting access*, token exchange under
    credentials) and `ak-cloud-deploy` (what each process needs to reach an engine and to exchange),
    with four evals: `cap-authorization-casbin`, `cap-authorization-existing-openfga`,
    `cap-credentials-token-exchange`, `deploy-authorization-policy-engine`. The dev skills were kept in
    step by iterations 30 to 34; this one changed only where the docs now name the engines
    (`ak-dev-new-authorizer`'s documentation step, two rows in `ak-dev-sync-docs-from-branch`).
  - **Changelog.** `603.added.2.md` (the engines, the mapping, engine-decided tools) and
    `603.added.3.md` (`rfc8693`); `603.added.1.md` no longer says only `passthrough` ships. (The
    review of PR #1042 folded `603.added.3.md` into `603.added.1.md`: one entry for an unreleased
    capability.)
  - **How the pages were checked** (a local script, not committed): every YAML block of the changed pages that
    carries an `authorization`, `identity.credentials`, `registry` or `mapping` key loads through the
    configuration models (27 blocks), and the examples are built by their factories: the Casbin policy
    asked as the page reads it, the OpenFGA blocks, the AuthZEN request compared with the JSON the page
    shows, the `rfc8693` form and the client it is made as, and both bring-your-own classes. Tampering
    with a copy of the page in four places failed the script each time.
  - **Found while writing, documented as it is:** every process that carries `identity.credentials`
    builds the exchangers, so the process that only accepts requests needs the `auth` extra and the
    default client's secret though it never exchanges. Building them only where agents run would keep
    that secret on the agent runner; not done here.
  - **Verified:** the docs build on the final tree (exit 0, no broken link or anchor), then the built
    site in a browser: the three integrations with their logos in both colour modes, the features
    page's *Authorization* card at 1440 and 390 px, the access flow diagram, every new heading and
    in-page link of the identity page, no console error. Both eval files parse with unique ids; the
    fragments validate and `towncrier --draft` renders them. isort, black and ruff are clean, with no
    Python file changed. Full suite in the venv: 9209 passed, 137 skipped, as after iteration 34.
    One claim the docs make had no test and was probed: an engine that cannot answer gives a 500 on
    the chat route and on the catalog, and the agent does not run.

### Phase H as shipped

What phase H delivered (iterations 29 to 35, 2026-11-27 to 2026-12-03), on
`feature/603-tests-docs-skills` with phase G. Each point is recorded in the spec section it changes.

- **The session owner record (29).** The owner is `ak.owner`, which `Session.set` and `Session.delete`
  refuse with every other `ak.` key and the two cache keys; an owner record that cannot be read
  refuses every principal.
- **The shared policy code (30, 30b).** `TieredAuthorizer`, `AgentTags` and `SubjectMatcher.forms`
  under `StaticAuthorizer`, whose behaviour is unchanged; then the `mapping` models,
  `AuthorizerMapping` and `EngineAuthorizer`, on which an engine is one question asked in the names a
  policy already uses, with tool decisions handed to the engine when `mapping.tool` is set.
- **Three engines (31 to 33).** `casbin` (a policy file, in the process), `openfga` (a store, one batch
  check per decision) and `authzen` (any decision point with the OpenID Authorization API 1.0). With
  them, `Authorizer.check_tools`, so a run asks for its level once. `cedar` stays reserved.
- **Token exchange (34).** `rfc8693`, made as the client the run's agent declares, with the agent's
  identity reaching every exchanger. `entra_obo` and `id_jag` stay reserved.
- **Docs, skills and changelog (35).** As above. Fragments: `603.breaking.4.md`, `603.added.2.md`,
  and `603.added.1.md` corrected, which also holds `rfc8693` since the review.
- **Spec refinements 26 to 32** hold what building settled differently, each mirrored in `design.md`
  section 13. Refinement 33 holds what the review of PR #1042 changed (below).
- **Not verified against the real thing, each said where it is documented:**
  - no OpenFGA server, decision point or authorization server was run in the building sessions. The
    engines and the exchanger are tested over fakes that read a request as the published
    specifications say, and OpenFGA's answers were cross-checked in its own engine through
    `fga model test`;
  - the `...Live` classes of `test_authorizer_openfga.py` (`AK_TEST_OPENFGA_URL`) are not known to have
    been run;
  - what Cerbos and Keycloak do with a request was read from their source, not run. The first runs
    are the Phase I examples (iterations 37 and 38).
- **Known limits, each in the docs:** the Casbin files are read once, so a policy change is a restart;
  a Casbin question scans the policy; an OpenFGA model and a decision point are not asked anything at
  startup, so one that cannot answer shows on the first request; `authzen` reads no metadata, no
  decision `context` and no search endpoint; `rfc8693` sends no `actor_token` and no `resource`.
- **Left open:** Q28 (the first enterprise system to plug into, which only decides the Phase I
  existing-system example); building the exchangers only in the process that runs agents.

### Review of PR #1042 (2026-12-04)

Thirty-seven review threads (3 from Copilot, 12 from CodeRabbit, 22 from a review pass by the PR's
author), each checked against the code before a change. What changed, and why three comments were
answered another way than they asked, is spec refinement 33; this entry holds the files and the
evidence.

- **Files:** `core/base.py` (`Session.from_stored`, the owner record copied on a read), the five
  rebuilding stores and `realtime/connection.py`, `identity/http.py` (new: `ServiceHttp`),
  `identity/authz/` (`casbin.py`, `openfga.py`, `authzen.py`, `mapping.py`, `tiered.py`, `engine.py`),
  `identity/credential/` (`exchange.py`, `broker.py`, `rfc8693.py`), `pipeline/agent_runner.py`,
  `deployment/gcp/akagentrunner.py`, `core/config.py`.
- **Tests:** added to `test_session_identity.py`, `test_session_restore.py` (a store of an
  application's own), `test_access_gate.py`, `test_authorizer_casbin.py`,
  `test_authorizer_openfga.py` (with `TestThroughTheSDKsOwnClient`, the SDK's real client over HTTP
  against a stub of the batch check endpoint on this machine), `test_authorizer_authzen.py`,
  `test_authorizer_mapping.py`, `test_authorizer_tiered.py`, `test_authorizer_engine.py`,
  `test_identity_rfc8693.py`, `test_identity_credentials.py`, `test_config.py` and
  `test_gcp_cloudrun.py`. 42 of 42 mutations caught, one per rule the review added (a local mutation
  script, not committed). Full suite in the venv: 9321 passed, 137 skipped (9251 on the merge of
  `develop` before the round); with the `casbin` and `openfga` overlays, `test_authorizer_casbin.py`
  is 156 passed and `test_authorizer_openfga.py` 244 passed, 92 skipped (the `...Live` classes).
- **Docs:** the identity page (what an upgrade does to a session stored by 0.10.x, the restore path
  for a session store of your own, the engines' and the exchanger's new startup checks and warnings, one attempt for OpenFGA, the
  token types an exchange is held to, how the encryption key and the default client's secret reach
  the processes that only accept requests), `core-concepts/session.md`, the configuration page, the
  `ak-k8s` and AWS serverless READMEs, both bundled skills, the three dev skills this entry's files
  touch, `603.breaking.4.md`, and `603.added.3.md` folded into `603.added.1.md`. Every configuration
  block of the changed pages was loaded and built again (a local script, not committed).
- **Not done:** a CI job that runs an OpenFGA container (the `...Live` classes still wait for a
  server); a catalog listing still asks `filter_tools` per agent.
- **CodeRabbit's second round, on the pushed commit:** five comments and one follow-up, all held
  (refinement 33's last point). `Session.restore` became `Session.from_stored`; OpenFGA makes no
  transport retry (`retries = 0`, counted at four connection attempts before); an address with an `@`
  is never repeated in an error (`ServiceHttp.quoted`, in all three components that take one); a token
  bound to a proof is refused whatever type was asked for; an `error` sharing 8 characters with a
  credential is not repeated; the docs say `timeout` bounds a request, not a large decision. Tests
  written first and seen to fail, in the session, gate, rfc8693, AuthZEN and OpenFGA files.

## Phase I: Examples (iterations 36 to 40, with 37b)

Design 13.3; the spec's "Phase I examples" point under "Documentation, skills and examples". One branch
and one PR (`feature/603-examples`), after Phase H merges. No framework change.

### Iteration 36: Identity examples that run locally

- **Goal:** `oidc` (Keycloak), `static`, bring-your-own, MCP and A2A, the CLI and the sandbox resolver
  each have a suite that passes locally.
- **Files:** `examples/api/identity/{oidc-keycloak,principal-in-tools,custom-provider,protocols}`,
  `examples/cli/openai-identity`, `examples/sandbox/identity-provider`.
- **Steps:** steps 1 to 6 of the reference below.
- **Verify:** `uv run pytest -s` in each directory (the Keycloak one with docker running).
- **As built (2026-12-04):** six examples, each with its app, `config.yaml`, a suite, a `README.md`,
  `pyproject.toml`, `build.sh` and a `uv.lock` (resolved from PyPI, as its siblings' are); no package
  code changed. Written on `feature/603-tests-docs-skills` while Phase H was in review, kept aside
  while PR #1042's review rounds ran, and moved to `feature/603-examples` (branched from that PR's head,
  2026-12-07) as they were.
  - `api/identity/principal-in-tools` (11 tests), `api/identity/custom-provider` (13, seven of them
    `IdentityProviderContract` over the example's provider), `api/identity/protocols` (6),
    `api/identity/oidc-keycloak` (7), `cli/openai-identity` (4), `sandbox/identity-provider` (4), and
    the two pointers of step 6 (`examples/sandbox/README.md`, the `sandbox/identity` README).
  - Departures from the reference, each recorded in the spec's "Phase I examples" point:
    - `custom-provider` keeps the default bearer security scheme. The reference had it return
      `("apiKey", {"in": "header"})`, but the key travels as the bearer token, and a card renders
      every scheme but `openIdConnect` as HTTP bearer whatever a provider answers. The review of
      #1054 dropped the same `apiKey` override from the identity page's bring-your-own snippet, which
      now says when a provider overrides `security_scheme()` (an OpenID Connect issuer only).
    - `principal-in-tools` has two agents, one open and one behind the hook.
    - The Keycloak fixture uses a realm already answering on `localhost:8080` before it starts the
      compose stack; "another realm" is the `master` realm's bootstrap admin, and "another audience"
      a second client with no audience mapper. The supported-providers table of its README points
      Cognito, Entra ID and Firebase at the docs until iteration 39 gives each an example.
    - The sandbox example's provider also exposes the caller's groups.
  - **How it was verified, and what was not.** The building session had no OpenAI key and no docker
    daemon.
    - Each suite was run in the `ak-py` environment with a scripted stand-in for the model
      (a local `sitecustomize` shim, not committed: it calls the tool a prompt names, or `run_code`
      with the code a prompt quotes, and repeats the tool's answer), so the app, the surfaces, the provider, the hooks, the tools and the sandbox are the
      real ones and only the model is not. All pass: 11, 13, 6, 4 and 4.
    - The Keycloak suite skips cleanly with no issuer and no docker (7 skipped), and passes (7)
      against a local stand-in issuer (not committed), which serves the discovery document, the keys and the
      password grant from the example's own `realm.json` as Keycloak 26.2 does by its source
      (`RealmManager`, `RepresentationToModel`, `OIDCLoginProtocolFactory`, `AudienceProtocolMapper`
      at tag `26.2.0`). So `config.yaml`, the realm file and the tests agree with that reading.
    - Fourteen breakages of a copy of an example (a local script, not committed: the hook detached, a
      forged signature accepted, the agent taken off MCP, the profile switched to agent mode, the
      nested groups claim not read, and so on) each fail its suite.
    - `config.auth0.yaml` and `config.okta.yaml` load through `AKConfig` and build the provider with
      their placeholders. isort, black and the examples' ruff rules are clean; the new files name
      neither `user_id` nor the removed `agentkernel.auth` classes.
    - **Not run:** the Keycloak container itself (the realm import, the bootstrap admin's token),
      and any suite against a real model. Both need a run with docker up and `OPENAI_API_KEY` set,
      locally or in CI; the suites join CI in iteration 40.
    - Run again on 2026-12-07 on `feature/603-examples`, after PR #1042's review rounds changed the
      package under the examples (`Session.from_stored`, the owner record, the exchanger's cache key):
      the five local suites pass as before (11, 13, 6, 4 and 4), and the Keycloak suite skips cleanly.
      The review rounds did not touch the `oidc` provider, so its earlier pass against the stand-in
      issuer still stands.
    - Then against the real model (OpenAI, a key set for the run), still in the `ak-py` environment
      since the examples' locks resolve the released `agentkernel`, which lacks this branch: the five
      pass (11, 13, 6, 4 and 4). The Keycloak container is still not run (no docker daemon).

### Iteration 37: Authorization examples

- **Goal:** the same policy and the same assertions over `static`, `casbin`, `openfga` and `authzen`.
- **Files:** `examples/api/authorization/{static,casbin,openfga,authzen}` (OpenFGA and Cerbos as compose
  services). The OpenFGA one loads the packaged `openfga_model.json` through the SDK and writes its
  tuples under `OpenFGAAuthorizer.encode` names (iteration 32).
- **Steps:** the spec's "Authorizers" sub-point.
- **Verify:** `uv run pytest -s` in each (the container ones with docker running).
- **As built (2026-12-07, on `feature/603-examples`):** four examples sharing one `app.py` and one test
  table (6 tests), each with `config.yaml`, `README.md`, `pyproject.toml`, `build.sh` and `uv.lock`; no
  package code changed. The policy's own files: none for `static`; `model.conf` and `policy.csv` for
  `casbin`; `docker-compose.yaml` (OpenFGA v1.23.0) and `seed.py` for `openfga`; `docker-compose.yaml`
  (Cerbos 0.58.0), `policies/agent.yaml` and `policies/agent_test.yaml` for `authzen`. What was settled
  beyond the spec's text is in its "Authorizers" point.
  - Verified with no docker daemon, using the scripted stand-in for the model of iteration 36 (a local
    shim, not committed):
    - `static` and `casbin` pass (6 and 6), and seven breakages of their policies (a grant removed, the
      `refund` tier dropped, a level raised, a grant to everyone, a grant moved) each fail the suite;
    - `openfga`: `seed.py`'s tuples, under the packaged model, give the table's level for every caller and
      agent when asked through the real `OpenFGAAuthorizer` over the repo's `FakeOpenFGA`; `seed()` runs
      through the real SDK against a local recording stand-in (store, model with its 8 types, the three
      tuples in the API's shape); the config builds the authorizer with the ids from the environment;
    - `authzen`: Cerbos's mapping of an AuthZEN question read from its source (`internal/svc/authzen_svc.go`
      at `v0.58.0`); the policy and its test file validate against Cerbos's JSON schemas for both (and a
      broken copy of each does not); the config builds the authorizer;
    - both container suites skip cleanly without a docker daemon; isort, black and the examples' ruff
      rules are clean.
  - **Not run:** the OpenFGA and Cerbos containers (so the CEL conditions and the live batch checks), and
    any suite against a real model. Running the vendors' CLIs offline (`fga model test`,
    `cerbos compile`) was refused by the session's permission check.
  - The `casbin` and `openfga` locks resolve `agentkernel` 0.10.2 from PyPI, which has neither extra, so
    they hold neither SDK: re-lock both once a release carries the extras.
  - Later (iteration 37b, 2026-12-07): the `openfga` suite passes (6) against the local stand-in for the
    OpenFGA HTTP API written for 37b; the four `pyproject.toml` files gain the `[tool.black]` block (line
    length 120) and the two `mypy` settings every other example has, the code is reformatted to it, and each
    example gains the `.gitignore` the iteration 36 examples have.

### Iteration 37b: Examples of an existing policy system

- **Goal:** the `mapping`, engine-decided tools and the `EngineAuthorizer` subclass are each shown end
  to end (design 13.5; added 2026-12-01).
- **Files:** `examples/api/authorization/existing-model` (OpenFGA as a compose service, `model.fga` in
  an enterprise's names, `config.yaml` with the `mapping`, the test), `examples/api/authorization/custom-engine`
  (`acme_policy.py`, `authorizer.py`, `policy.json`, `config.yaml`, the test).
- **Steps:** the spec's "An existing policy system" and "A proprietary policy system" sub-points. The
  first runs on OpenFGA until Q28 names another system.
- **Verify:** `uv run pytest -s` in each (the first with docker running; the second needs no service).
- **As built (2026-12-07, on `feature/603-examples`):** two examples sharing one `app.py` (agent `billing`,
  tools `lookup_invoice` and `refund`) and one table, each with `config.yaml`, `README.md`, `pyproject.toml`,
  `build.sh`, `.gitignore` and `uv.lock`; no package code changed. `existing-model` adds `model.fga`,
  `model.json`, `seed.py` and `docker-compose.yaml` (OpenFGA v1.23.0 on port 8089), with 6 tests;
  `custom-engine` adds `acme_policy.py`, `authorizer.py` and `policy.json`, with 8 tests. What was settled
  beyond the spec's text is in its two sub-points.
  - Verified with no docker daemon, using the scripted stand-in for the model of iteration 36:
    - `custom-engine` passes (8). Eight breakages each fail it: `mapping.tool` removed, `refund` renamed to a
      permission the policy lacks, `SUPPORT` given `refunds.create`, roles never sent, the user in OAK's
      default name (caught by the audit-log test alone), a service failure turned into an approval or into
      a quiet refusal (caught by the failing-service test), and the audit line not written. Its app also
      stops at startup, naming `authorization.policy_file`, when the policy file is missing.
    - `existing-model` skips cleanly without docker, and passes (6) against a local stand-in for the
      OpenFGA HTTP API (not committed: stores, models, writes, `batch-check`, `healthz`; it evaluates
      direct tuples, usersets, `user:*` and unions with computed usersets, and answers a check naming a
      type, relation or user type the model does not allow with an error, as OpenFGA does), the docker
      calls taken out of a copy of the test. Seven breakages each fail it there: `mapping.tool` removed,
      `refund` named as itself, `SUPPORT` given `can_refund`, `FIN_APPROVER` losing it, roles in OAK's
      default name, `authenticated` left at its default, and the write level in OAK's default name.
    - Offline, through the real `OpenFGAAuthorizer` over the repo's `FakeOpenFGA` loaded with the example's
      model: every caller's level, tool decisions and listing match the table, and every user, relation,
      object and contextual tuple sent is in the model's names. `seed()` runs through the real SDK against a
      recording stand-in (the store, `model.json` as is, the five tuples), and a parse of `model.fga` gives
      the same types, direct user types and implications as `model.json`.
    - isort, black and the examples' ruff rules are clean.
  - **Not run:** the OpenFGA container (the real server's validation of `model.json` included), and either
    suite against a real model.
  - The `existing-model` lock resolves `agentkernel` 0.10.2, which has no `openfga` extra: re-lock it, with
    iteration 37's `casbin` and `openfga`, once a release carries the extras.

### Iteration 38: Token exchange and the credential store

- **Goal:** a tool calls a downstream API with a token Keycloak exchanged for its audience, the inbound
  credential kept in Redis.
- **Files:** `examples/api/identity/token-exchange` (Keycloak realm, Redis, the orders API, the app).
- **Steps:** the spec's "Downstream credentials" sub-point.
- **Verify:** `uv run pytest -s` there, with docker running.
- **As built (2026-12-07, on `feature/603-examples`):** one example, `api/identity/token-exchange`: `app.py` (agent
  `orders`, tool `list_orders`), `orders_api.py` (the downstream API), `config.yaml`, `docker-compose.yaml`
  (Keycloak 26.2 on port 8180, Redis 7.4), `keycloak/realm.json` (clients `ak-api`, `ak-console`, `ak-agent`,
  `orders-api`; users `alice` and `bob`), the test (6), `README.md`, `pyproject.toml`, `build.sh`, `.gitignore`
  and `uv.lock`; no package code changed. What was settled beyond the spec's text is in its "Downstream
  credentials" point.
  - Verified with no docker daemon, using the scripted stand-in for the model of iteration 36:
    - The suite passes (6) against two local stand-ins, not committed: one for Keycloak serving the
      example's `realm.json` (discovery, keys, the password grant, and standard token exchange with each
      check `StandardTokenExchangeProvider`, `AbstractTokenExchangeProvider` and `TokenManager` make at tag
      `26.2.0`: client authentication, the client attribute, the subject token, the requester in its
      audience, the audience clients, the scope, the audience cut down and checked), and one for Redis
      (RESP2 and RESP3, expiry, and `MONITOR` lines formatted as Redis formats them). The suite uses services
      already answering, so the test ran unchanged.
    - Thirteen breakages each fail it there: the agent's client removed, a `passthrough` exchanger, the
      `in_memory` store, standard token exchange off for `ak-agent`, `ak-agent` missing from the user's token
      audience, the `orders-api` audience missing from `ak-agent`'s, `ak-console` tokens naming the agent,
      the orders API skipping the audience check, the tool hiding the `CredentialError`, and, patched into
      the package at run time, the store keeping plaintext, the credential never released, the exchanged
      token not cached, and a credential written without an expiry.
    - It skips cleanly without docker (6 skipped); isort, black and the examples' ruff rules are clean.
  - **Not run:** the Keycloak and Redis containers (so Keycloak's own import of the realm and its exchange),
    and the suite against a real model.
  - The lock resolves `agentkernel` 0.10.2 from PyPI (tagged 2026-11-20), which has neither the credentials
    capability (`identity.credentials`, `CredentialError`) nor the `rfc8693` exchanger: re-lock it, with 37's
    `casbin`, `openfga` and `existing-model`, once a release carries phases F and H.

### Iteration 39: Identity providers in their cloud deployments

- **Goal:** `cognito`, `entra` and `firebase` run in the deployments they belong to, and the GCP
  `openai-auth` examples recover the caller.
- **Files:** `examples/aws-serverless/openai-cognito`, `examples/azure-containerized/openai-entra`,
  `examples/gcp-containerized/openai-firebase`; changed: the two GCP `openai-auth` examples.
- **Steps:** step 8 of the reference (Cognito, Firebase), the spec's Entra description in place of its
  `azure-serverless/openai-entra`, and step 7's GCP half.
- **Verify:** each suite in its weekly job; skipped where its cloud variables are unset.
- **As built (2026-12-07, on `feature/603-examples`):** three new examples, and the two GCP `openai-auth`
  examples changed; no package code changed. What was settled beyond the spec's text is in its "Identity
  providers" point.
  - `aws-serverless/openai-cognito`: `lambda.py`, `lambda_auth.py`, `config.yaml`, `lambda_test.py` (5),
    `deploy/` (`main.tf` adds the user pool, app client, group, test user and its password to the
    `ak-serverless/aws` module), `README.md`, `pyproject.toml`, `build.sh`, `.gitignore`, `uv.lock`.
  - `azure-containerized/openai-entra`: `app.py`, `config.yaml`, `app_test.py` (5), `deploy/` (the two app
    registrations beside the `ak-containerized/azurerm` module, with `provision.sh` as `openai-cosmos` has
    it), and the same other files.
  - `gcp-containerized/openai-firebase`: `app.py`, `config.yaml`, `server_test.py` (4), `deploy/` (Identity
    Platform beside the `ak-containerized/google` module), and the same other files.
  - Each GCP `openai-auth`: `provider.py` (new), `config.yaml`, `app.py` (a `whoami` route), `deploy/main.tf`
    (the custom routes' paths, `whoami`), `deploy/deploy.sh` (packages `provider.py`), `server_test.py` (one
    test more), `README.md`, `pyproject.toml` (the `auth` extra) and `uv.lock`.
  - Verified offline, nothing deployed, with the scripted stand-in for the model of iteration 36:
    - Every suite passes against local stand-ins, not committed: one issuer signing all the providers'
      tokens with one key and answering the sign-in calls the tests make (Cognito's `InitiateAuth`, Entra
      ID's token endpoint, the Identity Toolkit's `signUp`, `signInWithPassword` and `delete`), and a gateway
      per target: API Gateway running the Lambda authorizer and the request handler in process, APIM's path
      rewrite, and GCP API Gateway checking the caller's Google token, then calling the app with a token of
      its own and the caller's header moved to `X-Forwarded-Authorization`. Cognito 5, Entra 5, Firebase 4
      (edge and runner in one process, the queue in memory), each `openai-auth` 3 (its two history tests
      need a real model and an LLM judge).
    - Nine breakages each fail them: Cognito on `token_use: id` (three tests) or its route dropping the
      groups; Entra or Firebase without the authorization block, Entra granting `*`, Entra's tool reporting
      `azp` as the subject, Firebase's tool dropping the email; `openai-auth` on a plain `oidc` block, or its
      provider reading `Authorization`.
    - Through the GCP gateway stand-in, the old `overwrite_path` values answer 404 and the new ones 200.
    - Each new suite skips with no settings and no Terraform state, naming the variables. `terraform
      validate` passes in all five `deploy/` folders (scratch copies, providers downloaded for it), and
      `terraform fmt -check`, isort, black and the examples' ruff rules are clean.
  - **Not run:** any `terraform plan` or `apply`, the three clouds (Identity Platform's sign-up and its
    `client[0].api_key` included), and the suites against a real model.
  - For iteration 40: CI hands a test only `AK_TEST_ENDPOINT`, so each new suite reads the rest from
    `terraform output -json` in `deploy/`, where `deploy.sh` leaves the state. Firebase applies with
    `TF_VAR_identity_platform_enabled=true` in a project where Identity Platform is already on, which is
    every run after the first. Entra needs a CI login holding `Application.ReadWrite.OwnedBy` (or `.All`).
  - The locks resolve `agentkernel` 0.10.2, which has neither the authorization layer (Entra and Firebase
    configure it) nor `RequestAuthenticator.bearer_token` (`provider.py`): re-lock them with 37's, 37b's and
    38's once a release carries #603. `deploy.sh local`, which CI runs, packages the branch's wheel.

### Iteration 40: CI, docs and skills

- **Goal:** CI runs every suite, and the docs and skills link every example.
- **Files:** `.github/test-config.yaml`, `.github/integration-test-config.yaml`, the identity page's
  examples list and supported-providers table, its *Authorization* section, `ak-add-capabilities`,
  `ak-cloud-deploy`.
- **Steps:** step 9 and 10 of the reference, extended to iterations 37, 37b and 38 (the identity
  page's existing-policy-system subsection links both 37b examples); no changelog fragment
  (examples change nothing in the package). Write "Phase I as shipped".
- **Verify:** `make lint-check-all`'s checks; the docs build; the Phase I end, the last of the change: the
  full `ak-py` suite.
- **As built (2026-12-07, on `feature/603-examples`):** no example and no package code changed. What was
  settled beyond the spec's text is in its CI point.
  - CI: `.github/test-config.yaml` gains the thirteen local suites (78 entries to 91),
    `.github/integration-test-config.yaml` the three cloud ones in the weekly tier (25 to 28), and
    `.github/scripts/run_single_test.py` the Identity Platform check (`gcp_identity_platform_env`, asked
    before each of a GCP deploy's attempts since the review of #1054). `.github/INTEGRATION_TESTS.md` records the check and what the
    CI login needs.
  - Docs: the identity page (the providers table's *Example* column; the token exchange, authorization
    and existing-policy examples where those sections are; the GCP deployment point and the
    `GCPAuthorizer` migration row; the *Examples* section grouped), the AWS serverless, Azure
    containerized (an *Authentication (Entra ID)* section) and both GCP deployment guides, and
    `examples/overview.md`.
  - Skills: `ak-add-capabilities` (identity, granting access, downstream credentials, the sandbox's user
    mode) and `ak-cloud-deploy` (the AWS serverless, Azure and GCP points, both example lists); dev skills
    `ak-dev-new-identity-provider` and `ak-dev-new-authorizer` (an example step and a checklist line
    each) and `ak-dev-architecture` (where the examples run). No eval names an example, so none changed.
  - Verified: both matrices generated (the e2e one lists the thirteen; the weekly one each cloud's new
    suite, Firebase with the usual GCP stagger) and `validate_integration_config.py` passes. The
    Identity Platform check, run against a faked `gcloud` and admin API (a local script, not committed),
    sets the variable on a returned configuration only, and leaves it unset on a 404, an unreachable
    API, a missing `gcloud`, and an example without the variable. isort, black and ruff are clean on
    `ak-py` and on the eighteen Phase I example folders, `terraform fmt -check` on the three new
    `deploy/` folders. The docs build passes; its one broken-anchor warning (`/features` to
    `sandbox#boxd-setup`) was there before.
  - The Phase I end, the last of the change: the full `ak-py` suite in the venv (the editable checkout)
    passes, 9422 passed and 144 skipped.
  - **Not run:** the e2e and weekly workflows themselves.

### Phase I as shipped

What Phase I delivered (iterations 36 to 40 with 37b, 2026-12-04 to 2026-12-07), on
`feature/603-examples`. No package code changed, so no changelog fragment.

- **Identity examples that run locally (36).** `oidc` against Keycloak (Auth0 and Okta as configurations
  of the same app), `static`, a bring-your-own provider, MCP and A2A, the CLI and the sandbox's default
  resolver.
- **Authorization (37, 37b).** One example per backend over the same policy and test table, then a
  policy in an enterprise's own names reached through a `mapping`, and an `EngineAuthorizer` subclass
  for a policy service of its own.
- **Downstream credentials (38).** Keycloak's standard token exchange, a Redis store, an orders API that
  accepts only tokens for itself.
- **The cloud providers in their deployments (39).** Cognito on AWS Lambda, Entra ID on Azure Container
  Apps, Firebase on Cloud Run in queue mode, and the two GCP `openai-auth` examples recovering the caller
  behind API Gateway from `X-Forwarded-Authorization`.
- **CI, docs and skills (40).** As above.
- **Verified in CI:** the e2e job on `0754737e` (Actions run 48021536015, 2026-12-08) passed all thirteen
  local suites against `gpt-6-luna`, the five container suites against the real images: `oidc-keycloak` 7,
  `token-exchange` 6, and `openfga`, `authzen` and `existing-model` 6 each. The building sessions had no
  docker daemon and ran every suite but iteration 36's five against a scripted model, so this was the
  container suites' first real run, `authzen`'s Cerbos policy included (checked against Cerbos's schemas
  only until then), and the first run on a real model for all but those five.
- **Not verified against the real thing:** `openai-entra` has not reached its tests. Its first weekly run
  failed the deploy (below) and its rerun waits for the Graph permission, so it has run only against a
  stand-in for Entra, with `terraform validate` as the only check of its Terraform. `openai-cognito` and
  `openai-firebase` passed their reruns (below), and the GCP `openai-auth` pair passed the first weekly run,
  all five tests each, the two history tests on a real model and judge included.
- **Before `openai-entra`'s weekly job can pass:** the Graph permission `.github/INTEGRATION_TESTS.md`
  gives. The Cognito and Identity Platform permissions it lists were already in place (the reruns below).
- **Left open:** re-locking every Phase I example once a release carries #603 (the locks resolve 0.10.2,
  which has neither the authorization layer, the credentials capability nor
  `RequestAuthenticator.bearer_token`; CI installs the branch's wheel); the same `overwrite_path` bug in
  `gcp-serverless/openai` and `gcp-serverless/openai-firestore`, outside #603; Q28, which only decides
  whether `existing-model` moves off OpenFGA; `sandbox/identity`, outside #603 like the `overwrite_path` bug,
  whose `per_session` profile lets another caller who sends a session's id continue it and reach the
  sandbox created for its owner. Its fix differs from `sandbox/identity-provider`'s: it has no `identity`
  block (its `IdentitySeedPreHook` authenticates), so its runs publish the anonymous principal, no owner is
  ever recorded, and an `authorization` block alone would change nothing.
- **After `develop` merged in (2026-12-08):** the 21 Phase I agents run `gpt-6-luna` with reasoning off, as
  #1020 moved every other example. Re-run offline with the scripted model and the stand-ins, every count as
  before; CI's e2e run on `0754737e` (above) was the first on luna itself.
- **The review of #1054 (2026-12-08)**, each fix checked locally (scripts not committed):
  - `openai-firebase/deploy/deploy.sh` copied a `provider.py` the example does not have, which stopped both
    deploy modes; it copies `app.py` and `config.yaml`.
  - The Identity Platform check counts only a 404, or a 403 `SERVICE_DISABLED`, as absent, warns on any other
    answer, and asks again before each attempt (a faked API: ten kinds of answer, and a deploy loop whose first
    answer is a 503).
  - The four backend suites assert `refund`'s refusal through the configured authorizer's `check_tools` (a copy
    of `static` without the tier, prompted never to call `refund`, now fails); the five container suites print
    the containers' logs before `down`; `token-exchange` and `oidc-keycloak` assert only what a real model cannot
    reword (iteration 38's thirteen breakages still each fail).
  - The GCP `openai-auth` examples gain the `authorization` block granting `authenticated` their three agents. A
    request reaching Cloud Run with no `Authorization` header (an invoker's IAM token in
    `X-Serverless-Authorization`) ran as the anonymous principal and chatted; it now gets the unknown agent's 404
    (checked against iteration 39's stand-ins). Their READMEs say a deploy from PyPI needs a release newer than
    0.10.2, and that `identity.provider.audience` changes with `authorizer.audiences`.
  - Smaller: the Cognito test password draws only symbols the AWS CLI's shorthand syntax reads back (its parser,
    run offline, refuses `[`, `]`, `{`, `}` and a leading `=`); the compose files publish on loopback only; the
    identity page's bring-your-own snippet drops its `apiKey` scheme; a README heading, an implication's
    direction and the Cerbos test's anonymous subjects corrected.
  - Copilot's pass over the fixes: `sandbox/identity-provider` had no `authorization` block, so nothing tied a
    session to its first caller. Bob sending Alice's `session_id` continued her conversation, and the
    `per_session` sandbox the demo provider had created under her identity ran his code as alice. The example
    gains a block (one grant of `write` on `coder` to `*`) for the session ownership it brings, and a test that
    Bob and an anonymous caller get the 403 while Alice continues; with the block removed, that test fails on
    output reading `ran-as alice`. The older `sandbox/identity` example has the same exposure, which a block alone
    would not close (see "Left open").
  - Copilot's next pass: the OpenAI key variable in `openai-entra` and `openai-firebase` was not marked
    `sensitive`, so a plan or apply printed it in the container's environment; it is now, as in the two
    `openai-auth` examples, which had the same gap from before Phase I. `azure-containerized/openai-cosmos` and
    `gcp-serverless/openai-firestore` have it too, outside #603.
- **The first weekly run (Actions run 48023803984, on `0754737e`, 2026-12-08)** stopped all three cloud suites
  in their deploys:
  - `openai-cognito`: the request handler's IAM role, `<prefix>-<function name>-lambda-role`, came to 67
    characters, past IAM's 64, and the plan stopped there with nothing created. The function is now
    `cognito-agents` (60), and no other name in the plan was near its limit.
  - `openai-firebase`: the GCP module cuts the prefix to 26 characters for its service accounts, and
    `ak-openai-containerized-dvv-ex-fire` cut to the same 26 as `gcp-containerized/openai-auth`'s prefix,
    whose deployment held the three accounts during the same run. The prefix is now
    `ak-openai-firebase-dv-ex`, unique at every length the GCP modules cut to. The Identity Platform check
    worked as built: absent and created on the first attempt, imported on the next two.
  - `openai-entra`: the CI principal lacks `Application.ReadWrite.OwnedBy` (a 403 on both app registrations),
    which only an administrator can grant; `INTEGRATION_TESTS.md` gives the commands. Separately, the Cosmos
    module's private DNS zone has a fixed name, so only one deployment per resource group can create it, and
    `openai-cosmos` holds it in the shared resource group: the example keeps its sessions in memory instead,
    its tests being single requests. Its destroy then failed on API Management, still settling after its
    32-minute creation (409 `ServiceLocked`), and left the instance, its network security group and rules,
    two subnets and the virtual network in `openai_cont_daily`.
  - With the changes, the three suites pass against their stand-ins (local scripts, not committed); only a
    weekly run checks the deploys.
- **The reruns on `9ac56e11` (2026-12-08)**, each deploy on its first attempt:
  - `openai-cognito` (Actions run 48048963971): 44 resources created, 5 tests passed, all 44 destroyed.
  - `openai-firebase` (run 48048970235): the Identity Platform configuration, which the first run's destroy
    had left enabled, imported; 54 resources in all, 4 tests passed, all 54 destroyed.
  - `openai-entra` is not rerun until the Graph permission is granted.

### Reference: the 2026-11-10 example plan

Kept for the detail Phase I's iterations point to by step number. Superseded where they differ: its
`azure-serverless` items are gone with that target (#984), Entra moves to `azure-containerized/openai-entra`
(iteration 39), and its CI and docs steps (9 and 10) are iteration 40's.

- **Goal:** every supported identity provider and every identity feature phases A and B shipped
  has an example of its own: the OIDC family against a real issuer, the three cloud providers in
  the deployments they belong to, a bring-your-own provider, and the principal reaching tools,
  hooks, the CLI, the protocol surfaces and the sandbox. Each example is a CI suite wherever its
  backend can run in CI; the two hosted issuers nobody can provision there (Auth0, Okta) are
  documented configurations of the OIDC example. Planned 2026-11-10 and placed last, so phases
  C to G land first; no framework change. The features phases C to F add (registry exposure,
  access levels, tool gates, credentials) are outside its scope.
- **Files** (new unless noted): `examples/api/identity/oidc-keycloak/` (`app.py`, `config.yaml`,
  `config.auth0.yaml`, `config.okta.yaml`, `docker-compose.yaml`, `keycloak/realm.json`,
  `app_test.py`, `README.md`, `pyproject.toml`, `build.sh`); `examples/api/identity/custom-provider/`
  (`app.py`, `provider.py`, `config.yaml`, `app_test.py`, `README.md`, the usual build files);
  `examples/api/identity/principal-in-tools/`; `examples/api/identity/protocols/` (`server.py`,
  `client.py`, `config.yaml`, `protocols_test.py`, `README.md`); `examples/cli/openai-identity/`
  (`demo.py`, `demo_test.py`, `config.yaml`, `README.md`); `examples/sandbox/identity-provider/`
  (`app.py`, `sandbox_provider.py`, `config.yaml`, `app_test.py`, `README.md`);
  `examples/aws-serverless/openai-cognito/`; `examples/azure-serverless/openai-entra/`;
  `examples/gcp-containerized/openai-firebase/`; changed: `examples/azure-serverless/openai`
  (identity block, app setting, test header), `examples/gcp-containerized/openai-auth` and
  `examples/gcp-serverless/openai-auth` (a bring-your-own provider reading the forwarded caller,
  step 7), `.github/test-config.yaml`, `.github/integration-test-config.yaml`,
  `examples/sandbox/README.md` (the identity row), `docs/docs/advanced/identity-and-access.md`
  (the examples list and the supported-providers table, which landed with phase B in #937) and
  the user skills that list the identity examples (likewise landed with phase B).
- **Steps:**
  1. **OIDC against a real issuer** (`api/identity/oidc-keycloak`): a Keycloak dev container
     (`docker-compose.yaml`, `start-dev --import-realm`) imports `keycloak/realm.json`: realm
     `ak`, a public client `ak-api` with direct access grants and an audience mapper, users
     `alice` (realm role `ops`) and `bob` (realm role `finance`). `config.yaml` is `type: oidc`
     with `issuer: http://localhost:8080/realms/ak`, `audience: ak-api`, `claims.groups:
     realm_access.roles` (the nested path) and a `role_mapper` (`mapping: {ops: [admin], finance:
     [reader]}`). One agent carries a `whoami` tool that reads `ToolContext.get().principal` and
     reports subject, namespace (the issuer), groups, roles and the `email` claim. The test
     fixture starts the compose stack and waits for the discovery document (self-skips without
     docker, the `examples/sandbox/broker-*` precedent), takes tokens from the realm's token
     endpoint with the password grant, and asserts the tool's answer for alice and for bob, 401
     for a tampered token and for a token of another realm, and that a token minted for another
     audience is refused. `config.auth0.yaml` and `config.okta.yaml` are the same app on those
     issuers (Auth0: tenant issuer with its trailing slash, API identifier audience, namespaced
     roles claim; Okta: the authorization server issuer, custom audience, a `groups` claim), each
     selected with `AK_CONFIG_PATH_OVERRIDE`, with the README spelling out how to mint a test
     token on each tenant (`/oauth/token` client credentials for Auth0, `/v1/token` for Okta).
     They are documented, not CI suites: no tenant exists in CI. The README's provider table lists
     every supported provider (any OIDC issuer with Auth0, Keycloak and Okta as named
     configurations, Cognito, Entra ID, Firebase, static) and where each one's example lives (spec
     "Documentation, skills and examples").
  2. **Bring-your-own provider** (`api/identity/custom-provider`): `provider.py` defines
     `ApiKeyProvider(IdentityProvider)` (`name = "api_key"`), selected by the dotted path
     `identity.provider.type: provider.ApiKeyProvider`, receiving the whole provider block, and
     validating keys of the form `ak_<key id>_<hmac>` against a signing secret resolved through
     the secret capability (`API_KEY_SIGNING_SECRET`), in constant time; a valid key yields a
     `kind: service` principal (`subject` the key id, `namespace` the key issuer, `claims
     {"key_id": ...}`), and `security_scheme()` returns `("apiKey", {"in": "header"})`. A
     `role_mapper` of `type: mapping` turns a `tier` claim into roles. Tests: a valid key reaches
     the `whoami` tool as a service principal with its roles, a forged key is 401, a missing
     signing secret is an `AKConfigError` at startup.
  3. **The principal in tools and hooks** (`api/identity/principal-in-tools`): the static provider
     with two users carrying `groups` and a `mapping` role mapper, no docker. Tools read
     `ToolContext.get().principal` (subject, groups, roles, claims, and `actor`: the agent
     principal `Runtime` attaches, `kind: agent`, `provider: agentkernel`), a `PreHook` reads
     `session.get_principal()` and answers a group it does not serve with a reply instead of
     running the agent, and `session.get_owner()` is shown on a second turn. Tests pin each
     reading through the agent's answers, the hook's refusal and an anonymous run (`actor` set,
     no owner recorded).
  4. **The CLI** (`cli/openai-identity`): `demo.py` is the `cli/openai-secret` shape on a static
     provider with a `whoami` tool; the README shows `python demo.py --token <value>` and
     `AK_CLI_TOKEN`. `demo_test.py` runs the `Test` harness with `AK_CLI_TOKEN` in the
     environment (the subprocess inherits it) and expects the tool to name the subject, and a
     second check that a refused token exits with `Authentication failed` (spec 8.8).
  5. **MCP and A2A** (`api/identity/protocols`): `server.py` exposes one agent on both protocols
     on the in_memory pipeline, the `api/mcp/multi` and `api/a2a/multi` shape, with the static
     provider; `client.py` sends the bearer token (the MCP streamable HTTP transport's headers, an
     `httpx.AsyncClient` with headers for A2A). Tests: a tool call and a message with the token
     reach the `whoami` tool as the subject; without one MCP answers 401 through FastMCP and A2A
     runs as the anonymous principal (`whoami` answers `anonymous`: the identity dependency never
     refuses a missing header, spec 8.2 and 8.7); a refused token is 401 on both (spec 8.6, 8.7). Its config exposes the agent through
     `registry.agents.<id>.surfaces`, the shape the two existing protocol examples take in
     iteration 16, and the test asserts the card's security scheme (iteration 14).
  6. **The sandbox's default resolver** (`sandbox/identity-provider`): the `sandbox/identity`
     demo with no `identity.py`: an `identity` block (static, two users with groups), the
     `secure` profile with `identity.mode: user`, no `principal_resolver` and no pre-hook, the
     same `DemoIdentitySandboxProvider` exposing `SANDBOX_PRINCIPAL`. Tests assert the code runs
     as the bearer's subject with its groups and that an anonymous request fails closed at the
     worker (the sandbox tool's error, not a hook's reply). `examples/sandbox/README.md` and the
     `sandbox/identity` README point at it as the no-code path (spec 8.12).
  7. **Azure and GCP on the provider**: `azure-serverless/openai` gains the static block, a
     `DEMO_AUTH_TOKEN` app setting from a sensitive Terraform variable and the bearer header in
     its test (the Functions handler authenticates since iteration 11). The two GCP `openai-auth`
     examples cannot use a built-in `oidc` block: API Gateway calls Cloud Run with its own token in
     `Authorization` (the module's `x-google-backend` sets no `disable_auth`) and forwards the
     caller's header as `X-Forwarded-Authorization`, while the identity dependency reads only
     `Authorization`, so an `oidc` block would validate the gateway's token and refuse it on
     audience (PR #937 review, 2026-11-12). Each example therefore gains a bring-your-own provider
     (dotted path, `provider.py`) that reads `X-Forwarded-Authorization` from `context.headers` and
     verifies it with an `OIDCIdentityProvider` for Google (`issuer: https://accounts.google.com`,
     `jwks_uri: https://www.googleapis.com/oauth2/v3/certs`, the audience the gateway's
     `authorizer.audiences` already names, read from the block's `model_extra`), deployed with
     `allow_unauthenticated_invocation = false` so the gateway is the only caller Cloud Run accepts;
     the tests request the identity token for that audience, call through the gateway and read the
     subject back from a `whoami` route.
  8. **The cloud providers in their deployments**: `aws-serverless/openai-cognito` (the
     `openai-auth` shape, `type: cognito` with `region` and `user_pool_id` injected as
     `AK_IDENTITY__PROVIDER__COGNITO__*` and the app client id as `AK_IDENTITY__PROVIDER__AUDIENCE`,
     which `from_config` requires; `deploy/main.tf` adds the user pool, an app client with
     `ALLOW_USER_PASSWORD_AUTH`, the group `ops`, and a test user in it; `lambda_test.py` takes
     an access token with `initiate_auth` and asserts the subject and `cognito:groups`);
     `azure-serverless/openai-entra` (`type: entra` with `tenant_id`, and the application id as
     `AK_IDENTITY__PROVIDER__AUDIENCE`, which `from_config` requires; Terraform
     `azuread_application` with `api { requested_access_token_version = 2 }`, since the provider
     accepts the v2.0 issuer only and a registration that leaves the version unset issues v1 tokens
     (`iss https://sts.windows.net/<tid>/`), plus identifier URI, service principal and client
     secret; the test takes a client-credentials
     token for `api://<client id>/.default` and asserts the subject and `tid`; requires the CI
     login to create app registrations, else the suite skips when its variables are unset);
     `gcp-containerized/openai-firebase` (`type: firebase` with `project_id`; Terraform enables
     Identity Platform with email/password sign-in and an API key; the test signs a user up and in
     through the Identity Toolkit REST API, calls the Cloud Run URL directly rather than through
     API Gateway (which would move the token to `X-Forwarded-Authorization`, step 7), and asserts
     the `uid` subject and `email` claim; requires Identity Platform on the CI project). Each ships with a provider-specific README
     section that step 10 links from the supported-providers table.
  9. **CI registration**: steps 1 to 6 join `.github/test-config.yaml` (`api` and `cli` types);
     steps 7 and 8 join the weekly tier of `.github/integration-test-config.yaml` beside their
     siblings, with the Keycloak suite self-skipping without docker.
  10. **Docs and skills follow-up** (this iteration lands after 27 and 28): the examples list and
     the supported-providers table of `docs/docs/advanced/identity-and-access.md` link each new
     example, and `ak-add-capabilities` and `ak-cloud-deploy` name them wherever they list the
     identity examples; the docs site builds.
- **Verify:** every new local suite passes with `uv run pytest -s` in its directory (the Keycloak
  one with docker running), and the cloud suites in their weekly jobs; `make lint-check-all`;
  `AK_CONFIG_PATH_OVERRIDE=config.auth0.yaml` and `config.okta.yaml` load through `AKConfig`
  with placeholder values (the `oidc` provider fetches nothing at construction);
  `grep -rn "user_id\|AuthValidator\|Authoriser" examples/api/identity examples/cli/openai-identity
  examples/sandbox/identity-provider` returns nothing; the Keycloak, Cognito, Entra, Firebase and
  Google examples each exercise the `IdentityProviderContract` path end to end (an accepted token,
  a refused one, the groups claim) the unit suites cover with fixtures. Phase H end, the last of
  the change: the full `ak-py` suite and `make lint-check-all`.
