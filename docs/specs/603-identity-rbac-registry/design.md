# #603: Identity layer, RBAC and agent registry

Agent Kernel gains three pluggable layers under one new package, `agentkernel/identity/`: identity
providers that turn an inbound credential into a `Principal`, an authorizer that decides which
agents a principal may use (at a capability level) and which tools an agent may offer and invoke
for that principal, and an agent registry that gives every agent a first-class descriptor and a
catalog. The design idea is that the acting principal is established once from the validated
credential at every surface and published for the whole run, and that every access decision is
made by one `AccessGate` over the registry and the authorizer, before any state is committed.
It ships as a breaking change: the client-supplied `user_id`, the `agentkernel.auth` seams and
the per-surface agent lists are removed outright, with no compatibility window (decided
2026-11-04, revisiting Q2, Q3 and Q6; section 10).

Evidence is cited against `feature/603-identity-rbac-registry` at `287ec7485` (develop merged on
2026-11-04; the original pass was `5c257514`, 2026-10-01); the research behind this design,
including the ten settled review decisions, is in `research/` (start with `research/README.md`
and `research/design-options.md` section 4).

## Motivation

- There is an authentication seam but no identity layer: `agentkernel.auth` exports two ABCs and
  one adapter (`auth/__init__.py:14-15`); no built-in JWT/OIDC, Cognito, API-key or static provider
  exists in the package, and the only crypto helper validates against a static RS256 public key
  (`auth/handler.py:50-71`). Every example validator decodes with `verify_signature: False`
  (`examples/aws-containerized/crewai-auth/app.py:46-62`).
- The REST surface validates a token and discards who it belongs to: the dependency installed by
  `RESTAPI.add_auth_handlers` returns a `ValidationResult` that no route reads (`api/http.py:223-232`);
  the acting user on `/api/v1/chat` is the client-supplied body `user_id` (`api/handler.py:105, 121`).
- WebSocket surfaces authenticate one identity and act as another: the validated `userId` claim keys
  the connection and routes the reply (`pipeline/ws/handler.py:185, 233`), while the queued body is
  dumped as the client sent it (`pipeline/ws/handler.py:232`) and `BaseRequest.from_payload` declares
  the envelope `user_id` "authoritative" (`core/model.py:515-516`).
- MCP and A2A requests now travel the queue pipeline (#829) with a body of `{prompt, agent,
  session_id}` and no user at all (`api/mcp/akmcp.py:85-87`, `api/a2a/a2a.py:76-78`,
  `pipeline/producer.py:44-49`), so the runner's acting user is `None` (`core/chat_service.py:485`).
  MCP is still mounted outside the REST auth dependencies (`api/http.py:200`) and `FastMCP(...)` is
  built with no auth (`api/mcp/akmcp.py:136`). The A2A card builder emits the a2a-sdk 1.x shape
  since #842 (`core/builder.py:63-74`, `a2a-sdk==1.2.3` at `ak-py/pyproject.toml:190`) but still no
  `security_schemes` or `security_requirements`, the executor never reads `ServerCallContext.user`
  (`api/a2a/a2a.py:71-76`), and ADK's card is still a `TODO` (`framework/adk/adk.py:1519-1524`).
- No surface authorizes agent selection per caller: `AgentService.ensure_agent_available` and
  `select` check only that a name is registered (`core/service.py:49-70, 72-101`); MCP, A2A and AG-UI
  filter by static allow-lists that ignore the caller (one executor per listed agent,
  `api/mcp/akmcp.py:144`, `api/a2a/a2a.py:141-153`; `integration/agui/handler.py:60-68`).
- The agent registry is a name-keyed dict on `Runtime` (`core/runtime.py:144, 213`) and an `Agent`
  carries `name`, `runner`, a realtime runner class, hooks and run options only
  (`core/base.py:519-532`): no id, version, owner, tags or catalog description. `get_description()`
  returns the system prompt on OpenAI (`framework/openai/openai.py:1058-1062`), which is why AG-UI
  lists names only (`integration/agui/handler.py:140-152`) and why the OpenAI A2A card description
  is the prompt (`framework/openai/openai.py:1091`).
- In the two-process queue topology every process must load every agent's code just to list it:
  the k8s io-handler example now instantiates the full `OpenAIModule` only so that A2A cards and
  MCP tools can be built from the IO process's registry (`examples/k8s/openai-queue-mode/app_io_handler.py:5-8, 17-19`),
  `IOHandler` warns when no agents are registered (`pipeline/io_handler.py:270-288`), and
  `GET /api/v1/agents` (`api/handler.py:102-103`) and the thread precheck
  (`integration/thread/thread_chat.py:209-218`) only ever see the local dict. Nothing shares
  descriptors across processes.
- Tool sets are fixed per agent at load time (`core/base.py:698-708`, `core/tool.py:166-176`) with
  no per-run or per-user filtering, and only one of AK's eight adapters installs a native tool
  hook: the Claude Agent SDK adapter's `PreToolUse` hook (`framework/claude/claude.py:407-451`),
  which gates approval-required tools for human-in-the-loop and decides nothing about access (a
  grep across `framework/` and `core/` for `before_tool_callback`, `before_tool_call`, `RunHooks`,
  `tool_input_guardrail` and `middleware=` finds no other installation); the only call-time
  checks live inside individual tools (`knowledgebase/okf/tools.py:150`, `schedule/tools.py:72-81`).
  The one AK-owned tool invocation point is realtime mode (`core/realtime/runner.py:124`), reached
  from a `ToolContext` built with no acting user (`pipeline/realtime_pool.py:239`).
- Human-in-the-loop (#765) pauses and resumes runs with no notion of who may resume:
  `Runtime._validate_resume` (`core/runtime.py:273-332`) checks the record, agent and runner but
  never the acting user, `PausedRun` (`core/paused_run.py:66-71`) has no user field, and the HITL
  design named approver identity a non-goal (`docs/specs/606-human-in-the-loop/design.md:946`).
  The pause records live in the non-volatile cache under `ak.paused_runs`
  (`core/paused_run.py:43, 128`), and the `ak.` prefix is documented as a convention with an
  "accepted risk" of overwrite (`core/paused_run.py:24-26`).
- The LiveKit realtime gateway (#761) accepts any participant in the room as input
  (`integration/livekit/adapter.py:235-268`), enqueues with no `user_id`
  (`integration/adapter/base.py:300-314`) and bypasses `Runtime.run`, so no acting user exists on
  the realtime path; the AG-UI queue handler (#755) carries the token subject in the body only
  (`integration/agui/queue_handler.py:141-147`).
- Two identity precedents already exist: the run-scoped `ACTING_USER_CACHE_KEY`
  (`core/runtime.py:40, 396-397`) with exactly one reader (`schedule/tools.py:72-81`), and the
  sandbox `SandboxPrincipal` / `PrincipalResolver` (`sandbox/model.py:142-148`,
  `sandbox/principal.py:17-39`) to which AK never hands a user (`sandbox/manager.py:409-411`).
- The only role model, OKF's `consumer` / `producer` / `curator`, is per agent and deliberately
  local to `knowledgebase/okf/` (`knowledgebase/okf/roles.py:1-10, 22-27`;
  `docs/specs/553-okf-knowledge-bases/design.md:645-648`).
- Three per-agent scoping vocabularies coexist in config: `None`-means-all lists
  (`core/config.py:283, 417, 1093, 1103, 1211, 1221, 1228`, the A2UI one added by #719), `["*"]`
  sentinels (`core/config.py:142, 150`), and OKF's per-database roles (`core/config.py:446-451`). All
  are agent-to-capability grants; none is a user-to-agent grant, and no end-user auth setting
  exists anywhere in `AKConfig` (`core/config.py:1235-1279`).

## Requirements

### 1. Core models (`core/model.py`, `core/runtime.py`, `core/tool.py`)

- `Principal` (Pydantic, picklable) beside `BaseChatRequest` in `core/model.py`, so core never
  imports the capability (the `ScheduleSpec` precedent):
  - `subject: str`; `kind: Literal["user", "agent", "service"] = "user"`; `provider: str` (the
    provider short name that produced it, or `anonymous`); `namespace: Optional[str]` (the scope
    the subject is unique in: the validated issuer for the OIDC family, `static` for the static
    provider, the platform scope for messaging and realtime principals, `None` for anonymous;
    with `provider` and `subject` it is the identity key the omnichannel work (#243) links on, so
    it is set by the identity layer, never derived downstream); `groups: list[str] = []`;
    `roles: list[str] = []`; `claims: dict[str, Any] = {}`; `actor: Optional[Principal] = None`
    (the RFC 8693 `act` chain: who is acting for this subject); `credential_ref: Optional[str]`
    (an opaque, run-scoped handle to the inbound credential, section 3.1; never the credential).
  - `Principal.anonymous()` returns `subject="anonymous"`, `provider="anonymous"`;
    `is_anonymous` property.
  - Frozen (`model_config = ConfigDict(frozen=True)`): a principal read from the session cannot be
    mutated by a hook or tool; a changed identity is a new object only `Runtime` can publish.
  - `groups` and `claims` are identity facts carried verbatim from the provider. `roles` is the
    deployment's policy vocabulary and has exactly one producer: a configured `RoleMapper`
    (section 3). With no mapper it stays empty, with one exception (refined at the PR #937
    review): a `static` entry may list roles, since that is Agent Kernel's own dev provider, and a
    configured mapper replaces them like any provider's. Agent Kernel maintains no roles of its own.
- `AccessLevel` (`StrEnum`, ordered, comparable): `read < write < admin`. It is the **capability
  tier a principal may drive through an agent**; any level implies the principal may chat with the
  agent. Record management is not a level (settled, Q4).
- `AgentDescriptor` (Pydantic): `id` (defaults to `name`), `name`, `version` (semver string,
  default `"0.0.0"`), `description` (catalog text; never `get_description()`), `owner:
  Optional[str]`, `tags: list[str]`, `visibility: Literal["private", "internal", "public"] =
  "private"`, `surfaces: Optional[list[Literal["rest", "a2a", "mcp", "agui"]]]` (`None` = every
  mounted surface), `skills: list[AgentSkillDescriptor]` (`id`, `name`, `description`, `tags`),
  `tools: list[str]`, `runner: str`, `supports_streaming: bool`, `identity: AgentIdentitySpec`
  (`subject: Optional[str]`, defaults to `id`; the only agent-identity field in round 1, settled Q7).
- `SystemTool` gains `tier: AccessLevel = AccessLevel.READ` (`core/model.py:357-360`). Declared
  tiers: sandbox execution tools and all five schedule tools `write`; `analyze_attachments`, the
  OKF read tools, `get_agui_state`, `get_forwarded_props`, `get_agui_context` `read`; `write_kb`
  and `update_agui_state` `write`.
- `Agent` (`core/base.py`) gains:
  - `descriptor` property: built once by the adapter from the native agent (name, tools, skills,
    runner name, `supports_streaming`) and overlaid by `Module.describe` and config (section 4).
  - `get_tool_names() -> list[str]`: implemented per adapter from the same source the A2A skills
    are built from today (`framework/openai/openai.py:1082-1091` and siblings); ADK implements it
    too, although its `get_a2a_card` is still a `TODO` (`framework/adk/adk.py:1519-1524`).
  - `get_a2a_card` leaves the adapter contract: cards are built from the registry's descriptors
    (section 4, spec refinement 8).
- `Runtime` (`core/runtime.py`):
  - `run(...)` and `stream(...)` take `principal: Optional[Principal] = None` in place of
    `acting_user_id` (`core/runtime.py:378, 433`), which is removed together with the
    `acting_user_id` parameters of `AgentService.run_multi` / `stream_multi`
    (`core/service.py:162, 180`) and the `AgentHandler` wrappers (`core/chat_service.py:277-314`);
    `None` means `Principal.anonymous()`. The HITL dispatch into `runner.resume` /
    `resume_stream` (`core/runtime.py:414-418, 476-480`) sits inside the same span, so a resumed
    run is published and gated exactly like a fresh one. The realtime path, which bypasses
    `Runtime.run` (`pipeline/realtime_pool.py:228-252`), publishes the principal around
    `execute_tool` through the same private setters.
  - Publishes the principal in the volatile cache under `PRINCIPAL_CACHE_KEY = "ak.principal"`,
    cleared in the run's `finally`. `ACTING_USER_CACHE_KEY` (`core/runtime.py:40`, exported from
    `core/__init__.py:48`) is removed; its one reader, the schedule tools' `acting_user()`
    (`schedule/tools.py:72-81`), reads `Session.get_principal()` and returns the subject of a
    non-anonymous principal. The volatile cache is never
    persisted (every store writes `session.get_all(volatile=False)`, `core/session/redis.py:100`,
    `valkey.py:100`, `dynamodb.py:105`, `cosmosdb.py:108`), so a run identity cannot be read back
    by a later run.
  - Publication is **read-only to everything but `Runtime`**: `KeyValueCache`
    (`core/util/key_value_cache.py:32-64`, which today rejects only an empty key) refuses `set` and
    `delete` on keys with the reserved `ak.` prefix (`ValueError` naming the key), and core writes
    them through private `_set_reserved` / `_delete_reserved` methods. This protects
    `ak.principal` and the HITL `ak.paused_runs` records (`core/paused_run.py:43, 128`), whose
    "accepted risk" note (`core/paused_run.py:24-26`) is retired by it.
    Storage stays session-attached rather than a `ContextVar` alone because ADK re-activates the
    tool context from state per call (`framework/adk/adk.py:1643-1661`), where a context variable
    would be lost.
  - Sets `principal.actor = Principal(kind="agent", subject=agent.descriptor.identity.subject,
    provider="agentkernel")` on a copy of the run principal before publishing it.
- `Session.get_principal() -> Optional[Principal]` (`core/base.py`) fronts the reserved key the way
  `get_framework_context()` fronts `FRAMEWORK_CONTEXT` (`core/base.py:192-198`); nothing outside
  `Session` and `Runtime` spells the key. `ToolContext.principal` (`core/tool.py`) delegates to it
  and is `None` outside a run. Hooks and tools read the user id, groups, roles and claims from
  this object; they cannot write any of it.
- `ToolContext.access_level -> Optional[AccessLevel]` (`core/tool.py`): the level the gate
  resolved for this principal on this agent, read from the published `ToolFilter` (section 6);
  `None` when authorization is not configured or outside a run, and read-only like `principal`.
  A tool that cannot be split into read and write forms declares the tier of its
  least-privileged mode and gates its own write path on it (section 5.1).
- Session ownership (the durable side): `Session.Keys.OWNER = "owner"` is a new reserved durable
  key holding `SessionOwner(subject, provider, namespace)`; `Session.get_owner() ->
  Optional[SessionOwner]` is its only public reader. `Runtime` sets it once, on the first run
  with a non-anonymous principal when the key is absent, and never overwrites it; it persists
  with the session and survives `clear_framework_context()`. Enforcement is in section 6 and
  compares namespace and subject. The owner is the enforcement side only: answering "every
  session this identity used" is an index the omnichannel work (#243) keeps in its own mapping
  store. The owner replaces the hand-rolled `nv_cache["user_identity"]` pattern
  (`examples/sandbox/identity/identity.py:28`).
- Identity reaches tools and hooks, never the model: `ChatService._attach_additional_context`
  keeps excluding `group_id` and rejects `user_id` (`core/chat_service.py:148-170`, where `resume`
  and `agui` joined the known fields; section 2); the `Principal` is
  never written into `framework_context`, a prompt, an `AgentRequestAny`, or a framework's native
  state (ADK `state`, LangGraph channels); adapter gates read it from the session.

### 2. Establishing the acting principal on every surface

- One rule everywhere: the acting principal comes from the validated credential, never from the
  request. `user_id` is removed from `BaseChatRequest` and from the WebSocket envelope
  (`core/model.py:427, 497-518`); the known-field set in `ChatService._attach_additional_context`
  keeps the name reserved, so a body that still carries it is rejected with 400
  (`detail="user_id is not a request field; the acting user comes from the credential"`) rather
  than reaching the agent as an `AgentRequestAny` extra. A request with no credential, where the
  surface allows it, acts as the anonymous principal. Q3 is revisited (2026-11-04): with no body
  field there is no mismatch rule.
- Default posture (Q2 revisited, 2026-11-04): with no `identity` block every request is the
  anonymous principal. The chat, catalog, MCP and A2A routes stay open as they are today. The
  surfaces that need a non-anonymous principal, which today demand an `AuthValidator` or
  `Authoriser` in code, demand an `identity` block instead: the WebSocket surfaces (the
  connection is keyed by the subject), AG-UI, and the `AuthorisedRESTRequestHandler` family
  (threads, schedules). Each raises `AKConfigError` at startup when mounted without one. The
  capabilities that required a body `user_id` (threads, `core/model.py:411-413`; schedule
  registration, `core/model.py:415-417`) require a non-anonymous principal and answer 401
  otherwise.
- `RequestAuthenticator` (class, `identity/provider/request.py`): the shared bearer-header and
  WebSocket-token extraction over the configured `IdentityProvider`, replacing the three copies of
  header parsing (`api/http.py:223-226`, `api/handler.py:63-68`, `pipeline/ws/handler.py:177-187`).
  - A present but invalid credential is a 401 (HTTP) or a policy-violation close (WebSocket), with
    a generic detail; the provider's reason is logged, never returned.
  - No credential: the chat and catalog routes get `Principal.anonymous()`; the
    `AuthorisedRESTRequestHandler` family (threads, schedules, AG-UI) keeps requiring one (401), as
    it does today with an `Authoriser` (`api/handler.py:71-72`), now resolved through the
    configured provider rather than a constructor argument.
  - It replaces `agentkernel.auth` outright: `AuthValidator`, `ValidationResult`, `Authoriser`,
    `AuthValidatorAuthoriser`, `RESTAPI.add_auth_handlers`, `APIGatewayAuthorizer(validator=)` and
    every `auth_validator=` / `authoriser=` constructor argument are removed; the RS256 helper
    (`auth/handler.py:50-71`) is subsumed by the `oidc` provider's JWKS validation. A deployment
    with custom token logic writes an `IdentityProvider` and names it by dotted path.
- REST (`RESTAPI`, `AgentRESTRequestHandler`, pipeline `RequestHandler`): `RESTAPI` installs the
  identity dependency itself when `identity` is configured (replacing `add_auth_handlers`,
  `api/http.py:223-232`), on every router except those of a handler that verifies its own callers
  (`authenticates_itself`: a messaging webhook, whose platform token may sit in `Authorization`,
  and the co-hosted WebSocket route and push endpoint; refined at the PR #937 review); it stores
  the `Principal` on `request.state`, and `run`, `run_multipart`
  and `run_chat` read it and pass it to `ChatService`. `ChatService.execute*` pass `principal`
  through `AgentHandler` to `AgentService.run_multi` / `stream_multi`, which forward it to
  `Runtime` (the `acting_user_id` parameters go, section 1). `APIGatewayAuthorizer` runs the
  configured provider on the serverless target.
- WebSocket (`PipelineWebSocketHandler`, `ECSWebSocketSystemRequestHandler`, `LambdaWSHandler`):
  the connection's principal is the acting principal for every frame and is serialized into the
  queued body as `principal` (section 3.1). The envelope loses `user_id`, and the "envelope is
  authoritative" propagation in `BaseRequest.from_payload` (`core/model.py:513-516`) goes with
  it; a frame that still carries `user_id` is answered with the existing `FAILED` system frame
  (`pipeline/ws/handler.py:269-270`) and not enqueued. The connection store is keyed by
  `principal.subject`; the `userId` claim contract (`pipeline/ws/handler.py:185`,
  `deployment/aws/containerized/core/api/websocket_api.py:146`,
  `deployment/aws/serverless/core/router/ws_lambda.py:206`) is removed, and custom route
  handlers receive `ctx["principal"]` where they received `ctx["user_id"]`.
- Messaging: `InboundRequest.user_id` (the platform sender id, `integration/adapter/base.py:65`)
  becomes `Principal(subject=<sender>, provider="messaging:<platform>", namespace=<scope>)` at
  `IntegrationProducer.enqueue` (the edge, so the runner stays platform-agnostic; spec
  refinement 3), where the scope is the platform's own: the Slack team id, the Teams tenant id
  (`integration/teams/adapter.py:109`), the Gmail inbox address, the WhatsApp phone number id
  (`integration/whatsapp/adapter.py:29`), the Messenger or Instagram page id, the Telegram bot
  id. `InboundRequest` gains `namespace` and `claims` for that purpose, and an adapter may put
  platform-asserted facts in `claims`: the Gmail adapter already fetches messages with
  `format="full"` (`integration/gmail/adapter.py:237`), so it records the
  `Authentication-Results` header there for a downstream DMARC check. The `messaging:` prefix is
  what the ownership gate's platform-scope rule keys on (Q17, refined 2026-11-09); no mapping to
  a canonical subject in this change (#243 links identities on `provider`, `namespace`,
  `subject`).
- AG-UI: token-derived user and no anonymous mode, as today; `_resolve_user` becomes the
  `RequestAuthenticator` over the configured provider (the `authoriser=` argument goes) and the
  run receives the `Principal` (`integration/agui/handler.py:280` passes it where it passed
  `acting_user_id`).
- MCP and A2A: section 8.
- LiveKit realtime: the participant identity LiveKit asserts (`participant.identity`,
  `integration/livekit/adapter.py:249`) becomes `Principal(subject=identity,
  provider="realtime:livekit", namespace=<the configured LiveKit API key id>)`;
  `RealtimeConnectionPool.dispatch` runs the agent check before `prepare_agent_handler`
  (`pipeline/realtime_pool.py:550`) and publishes the principal around every `execute_tool`.
  Rooms are shared, so a `realtime:` owner admits every principal from the same provider and
  namespace, as a `messaging:` owner does (Q17, refined 2026-11-09).
- Resume: a HITL resume is authorized like any run (the agent check and the tool filter apply),
  and `PausedRun` gains `subject` and `provider` recorded at pause time; `Runtime._validate_resume`
  rejects a resume whose non-anonymous subject differs with `PermissionError` (403), closing the
  approver-identity gap the HITL design left open.
- CLI: `ak` CLI and `agentkernel.cli` accept `--token` (or `AK_CLI_TOKEN`) authenticated through the
  configured provider; without one the CLI runs as the anonymous principal.

### 3. Identity providers (`identity/provider/`)

- `IdentityProvider` ABC: `name: ClassVar[str]`; `async authenticate(credential: str, context:
  Optional[RequestContext] = None) -> Principal`, raising `AuthenticationError(reason)`
  (`identity/errors.py`). `RequestContext` (`identity/provider/context.py`: `path`,
  `http_method`, `headers`) is today's `ValidationContext` (`auth/handler.py:7-10`) moved with
  the package, since `agentkernel.auth` is removed.
- `IdentityProviderFactory` (`identity/provider/factory.py`, the `core/util/factory.py` shape):
  `create(identity_config) -> IdentityProvider`; `get()` returns the process-wide provider built
  from `AKConfig.identity`, or `None` when the block is absent (the enabled-check);
  `reset()` for tests. Branches: `oidc`, `cognito`, `entra`, `firebase` (each under
  `require_extra("auth", "identity.provider.type: <name>")`, reusing the existing `auth` extra,
  `ak-py/pyproject.toml:24-26`), `static`, else a dotted path to an `IdentityProvider` subclass,
  else `AKConfigError`.
- `OIDCIdentityProvider` (`oidc`):
  - Issuer discovery at `<issuer>/.well-known/openid-configuration` unless `jwks_uri` is given;
    JWKS cached, refreshed once on an unknown `kid`, refresh cooldown 30 s; network fetches never
    block the event loop.
  - Validates signature (algorithms allow-list, default `["RS256", "ES256"]`; symmetric, unsigned
    and unknown algorithms refused at startup), `iss` equals the configured issuer with a trailing
    slash tolerated either way (Auth0 issues its issuer with one), `aud` contains the configured audience
    (required), `exp` and `nbf` with `leeway` (default 30 s), and every `required_claims` entry.
  - Claim paths (configurable; a claim name, a namespaced name containing dots such as Auth0's
    `https://acme.com/roles`, tried whole first, or dotted segments into a nested claim):
    `subject` default `sub`, `groups` default `groups`; a missing groups claim yields an empty
    list, a missing subject claim is an `AuthenticationError`. Auth0 is served by this provider
    (issuer with its trailing slash, the API identifier as audience), not by one of its own.
    Every validated claim but the subject lands in `claims` for the mapper and for tools, the
    groups claim included; the token providers never write `roles`. `namespace` is the validated
    `iss`, so the three direct surfaces yield one identity per issuer and subject.
- Provider subclasses that change only defaults and one check each:
  - `CognitoIdentityProvider` (`cognito`): issuer
    `https://cognito-idp.<region>.amazonaws.com/<user_pool_id>`; groups from `cognito:groups`;
    `token_use` must equal the configured value (default `access`); for access tokens the audience
    check reads `client_id` instead of `aud`.
  - `EntraIdentityProvider` (`entra`): issuer `https://login.microsoftonline.com/<tenant_id>/v2.0`;
    subject from `oid`; groups from `groups` (`roles` and `wids` stay in `claims` for the mapper);
    `tid` must equal `tenant_id`; a groups-overage marker (`_claim_names` present) yields empty
    groups and one warning per process.
  - `FirebaseIdentityProvider` (`firebase`): issuer `https://securetoken.google.com/<project_id>`,
    audience `project_id`, keys from Google's `securetoken@system.gserviceaccount.com` JWK set;
    the groups claim path defaults to `roles` (settled, Q14: Firebase has no built-in role
    claim, so the convention is the application's custom-claim list of that name) and every
    custom claim stays in `claims` for the mapper. Boolean flag claims such as `admin: true`
    need a dotted-path `RoleMapper`; the built-in `mapping` maps list and string values only.
- `StaticIdentityProvider` (`static`): a map of credential key to principal fields; credential
  values are resolved by key through the existing secret capability (`SecretManager.get`,
  `secret/manager.py:60`), never written in YAML; comparison via `hmac.compare_digest`; `namespace`
  is the literal `static`. Documented as the dev, test and CLI provider, not for production.
- `RoleMapper` ABC (`identity/provider/roles.py`): `map(principal) -> list[str]`, applied by the
  factory wrapper after `authenticate`, so every provider's output is mapped the same way and
  `Principal.roles` has exactly one producer. Selected by `identity.role_mapper.type` through
  `RoleMapperFactory`: the built-in `mapping` (the `mapping` dictionary from provider group, or a
  value of a claim the mapper's `claims` list names, to AK roles, plus an optional `pass_through`
  claim path whose values become roles as-is, for IdPs that already issue roles; narrowed at the
  PR #937 review from "any claim value", since a user sets claims such as a display name or a
  sign-up username), else a dotted path to a `RoleMapper` subclass that
  derives roles from anything on the principal or from an external lookup. No `role_mapper` block
  means no roles; `AccessGate.validate_configuration` warns when a grant uses a `role:` subject
  and no mapper is configured. A contract test covers both built-in behaviours.
- `IdentityProviderContract` (`identity/provider/testing.py`): valid credential yields the
  expected principal; expired, wrong audience, wrong issuer, unknown `kid`, tampered signature and
  missing subject each raise `AuthenticationError`; the groups claim path maps and `roles` is
  empty before mapping; every built-in subclasses it.

### 3.1 Keeping and reading tokens for outbound calls (`identity/credential/`)

- Scope: a tool, or a framework's MCP client, must call a remote server that needs a token for
  *its* audience. The inbound user token is never passed through (the MCP specification forbids
  it), never stored in the session (persisted, shared, readable by every tool and hook), never
  placed in a queue body and never logged.
  This change builds the retention side only: the inbound credential is kept by reference in a
  `CredentialStore` and read through one `CredentialBroker` seam, so an exchange flow can be added
  when a deployment requires one without touching the surfaces, the queue or the runners
  (settled, Q19). No exchange flow is implemented in this change; `passthrough` is the only
  built-in exchanger and exists so the seam is exercised end to end.
  - Reopened 2026-11-27 (section 13.2, Q22): `rfc8693` ships in Phase H, on this seam unchanged.
- `Principal.credential_ref` is minted by `RequestAuthenticator` when identity is configured: an
  opaque random id under which the surface stores the inbound credential in the `CredentialStore`
  with TTL `min(token exp, identity.credentials.inbound_ttl)`. `Runtime` deletes the entry in the
  run's `finally`. A WebSocket connection authenticates once and runs many frames, so there the
  entry is connection-scoped: the handler stores it under a ref prefixed `conn:` at connect, every
  frame's body carries that ref, `Runtime` and the runners leave a `conn:` ref alone, and the
  handler deletes the entry at disconnect. Its TTL is the token's `exp` when the token has one
  (the credential is usable exactly as long as the token is; `inbound_ttl` bounds how long a
  request-scoped credential outlives its request and does not apply); a token without `exp` gets
  `inbound_ttl`, renewed on every frame by the handlers that still hold the token (the pipeline
  and ECS gateways) and not renewable on Lambda, which has no process memory between frames, so
  there such a token limits a connection to `inbound_ttl` of credential use. After expiry the
  frames still run, and a credential-dependent tool reports `CredentialError` until the client
  reconnects with a fresh token, the WebSocket equivalent of an expired bearer on HTTP. In the
  two-process topology the io-handler stores it and the agent-runner reads it by ref: **the token
  never rides the queue, the ref does**.
- `CredentialStore` ABC: `put(key, value, expires_at)`, `get(key)`, `delete(key)`. Built-ins via
  `CredentialStoreFactory` (`identity.credentials.store.type`): `in_memory` (default,
  single-process), `redis`, `valkey`, `dynamodb` over the shared drivers reusing
  `_CredentialRedisConfig(_RedisConfig)` and siblings (prefix `ak:cred:`), dotted path. Values are
  encrypted at the application level (AES-GCM) with the key named by
  `identity.credentials.encryption_key`, resolved through the `secret` capability; a shared store
  without a key fails at startup with `AKConfigError`.
  - As built (spec refinement 23): the store owns the cipher, so `put` encrypts and `get` decrypts;
    no caller handles ciphertext, and the broker takes no cipher.
  - As built (spec refinement 24): authenticating keeps nothing; each surface that keeps a credential
    retains it through one process-wide `CredentialManager`, beside the code that releases it.
  - As built (spec refinement 25): a connection's credential is renewed through the store
    (`CredentialStore.touch`, which extends only an entry still live), so Lambda renews too; the
    Lambda REST router retains from the request's header, never the cached authorizer.
- When an exchanger is configured, the tokens it issues are cached in the same store under
  `(subject, provider, namespace, agent id, audience, scopes, a digest of the inbound credential)`
  with TTL equal to the token's `exp` minus leeway, so every run that holds the same inbound
  credential reuses them.
  - As built (spec refinement 24): `namespace` is in the key because a subject is unique only within
    its namespace, and the inbound digest because a token must never be served to a run whose own
    credential is gone; the broker reads the inbound credential before the cache. `passthrough`
    caches nothing, since what it issues is the inbound token itself.
- `TokenExchanger` ABC: `exchange(inbound, audience, scopes, actor) -> IssuedToken(access_token,
  expires_at, token_type)`, selected per audience by `identity.credentials.exchangers[]` through
  `TokenExchangerFactory`. Only `passthrough` is implemented in this change (dev only: returns
  the inbound token for an explicit audience list, one startup warning). `rfc8693` (OAuth 2.0
  token exchange at the provider's token endpoint, `subject_token` = inbound, optional
  `actor_token` = the agent's client credential), `entra_obo` (jwt-bearer with
  `requested_token_use=on_behalf_of`) and `id_jag` (the MCP Enterprise-Managed Authorization
  flow: ID-JAG at the IdP, then jwt-bearer at the MCP server's authorization server discovered
  through its RFC 9728 metadata) are named branches built when required, each subclassing
  `TokenExchangerContract` when it lands, the rule the authorizer engines follow; a dotted path
  to a `TokenExchanger` subclass works from the start. When an exchange flow lands, the agent's
  own client credential comes from the `secret` capability by the key named in the descriptor's
  `identity` block (`client_id`, `client_secret_key`); the agent is the OAuth client, the user is
  the subject, the agent principal is the `actor`.
- `CredentialBroker` (class): `token_for(audience, scopes=None) -> str`, bound to the run
  principal: cache lookup, else exchange through the exchanger matching the audience, store,
  return. Raises `CredentialError` (no inbound credential, no exchanger for the audience,
  exchange refused), which a tool turns into a tool error result. Exposed as
  `ToolContext.credentials`; with no `identity.credentials` block every call raises.
- Adapter MCP clients are the intended consumer of the broker: where a framework's MCP client
  accepts a per-request header provider it is wired to `token_for`; where it accepts only static
  headers the adapter builds the MCP server object per run. That wiring lands with the first
  exchange flow, not in this change (non-goals); until then a tool calls
  `ToolContext.credentials.token_for(...)` itself. The broker is the single token source either way.
- Queue topologies carry the principal, not the credential: the surface serializes the frozen
  `Principal` into the request body under `principal` (a `RequestBuilder` known field, so it never
  reaches the agent as context), the runner rebuilds it and passes it to `Runtime`; the body
  carries no `user_id`, and `AgentRunner` (`pipeline/agent_runner.py:126, 283-284`) reads the
  principal where it read `body.user_id`. The queue being the IAM-restricted
  choke point is the same argument the sandbox broker already makes.
- Not in this change: the exchange flows and the adapter MCP wiring above (settled, Q19); refresh
  tokens and long-lived third-party consent (the identity vault, keyed by user, agent and
  connection), and asynchronous user approval (CIBA), both round 2.

### 4. Agent entity and registry (`identity/registry/`)

- `AgentRegistry` ABC: `register(descriptor, agent)` (raises `AgentRegistrationError` on a
  duplicate `id`, replacing the bare `Exception` at `core/runtime.py:213`; a duplicate is a
  different agent this process already hosts under the id, since replicas of one agent register
  the same id and a shared store cannot tell them from a different agent, so across processes
  the later registration replaces the record: spec refinement 10), `deregister(id)`,
  `get(id) -> Agent | None` (process-local object), `descriptor(id) -> AgentDescriptor | None`,
  `agents() -> dict[str, Agent]` (the current `Runtime.agents()` contract), `list(cursor, limit,
  tags=None) -> AgentDescriptorPage` using `core/util/pagination.py`.
- `AgentRegistryFactory` with its own `registry.type` selector (settled, Q9; the `ThreadStoreBuilder`
  shape): `in_memory` (today's dict; the default when no `registry` block exists), `redis`,
  `valkey`, `dynamodb` (under `require_extra("redis" | "valkey" | "aws", ...)`), else a dotted path
  to an `AgentRegistry` subclass, else `AKConfigError`.
- Placement: the ABC, `InMemoryAgentRegistry`, `AgentRegistryFactory` and `AgentRegistrationError`
  live in `core/registry.py`, because `Runtime` needs a registry with no `registry` block and
  `core/` reaches `identity/` only lazily inside an enabled-check; the store-backed backends and
  their contract suite live under `identity/registry/` (spec refinement 1).
- Store-backed registries persist descriptors only; `Agent` objects stay process-local.
  Redis-like layout `{prefix}agent:{id}` document plus `{prefix}index:all` set over
  `_RedisLikeDriver`; DynamoDB one item per agent, partition key `agent_id`, over `DynamoDBDriver`
  (the schedule store shapes, `schedule/store/redis_like.py:3-6`, `schedule/store/dynamodb.py:3-18`).
  `register` upserts the record with `updated_at`; `deregister` deletes it; records do not
  expire and the registry takes no `ttl` at all (a value under a store block is refused at load,
  since nothing registers a running agent again and an expiry would withdraw it: spec refinement
  11). A record left behind by a crashed process, or by a deployment that renamed or removed an
  agent, is a documented boundary: it is deleted from the store by its id.
- `Runtime.register` / `deregister` / `agents()` delegate to the configured registry; `Runtime`
  gains a `registry` property. The registry is per `Runtime` instance as today
  (`tests/test_module.py:164-179`).
- Descriptor sources, later wins per field: adapter defaults from the native agent, then
  `Module.describe(agent, **fields) -> Self` (fluent, beside `pre_hook` and `run_options`, same
  `_wrapped` resolution, `ValueError` for an unloaded agent, for unknown fields and for the
  fields the runner and the registry report), then the `registry.agents.<id>` config overlay,
  which each process applies both to the agents it registers and to the descriptors it reads,
  so a restriction in the configuration of a process that serves a surface holds for agents
  another process hosts (spec refinement 12). `description` is never defaulted from
  `get_description()`, which nothing reads any more; it defaults to the description field a
  framework keeps for the agent apart from its instructions, where it has one (OpenAI
  `handoff_description`, the `description` of an ADK, Pydantic AI, MAF, Claude or smolagents
  agent), and a declared description replaces it (spec refinement 14).
- Availability now means "a descriptor exists in the registry": `AgentService.ensure_agent_available`
  (`core/service.py:49-70`) consults `registry.descriptor(name)`, so on a store-backed registry the
  io-handler process can list and precheck agents it does not host; `select` still needs the local
  `Agent`: for an agent the process does not host it selects nothing, and the run that follows
  raises. A surface that runs the agent in its own process asks for a hosted agent instead, so
  nothing is committed for a request it cannot run.
- Catalog: `GET /api/v1/agents` returns `{"agents": [<descriptor>...]}` filtered by the caller
  (section 6), paginated with the shared cursor helpers; the `tools` field of each entry lists only
  the tools at or below the caller's level, and the `skills` backed by those tools are narrowed
  with it (spec refinement 8). An entry leaves out the descriptor's `identity`, which the
  registry keeps for the process that hosts the agent (spec 6, Catalog). The same filtered list
  feeds AG-UI's `/agents`, the MCP tool list and `/a2a/catalog`, each narrowed by the
  descriptor's `surfaces`.
- `A2ACardBuilder.build` takes the descriptor and emits the a2a-sdk 1.x card: `name`,
  `description`, `version` (the descriptor's, not `library_version`), `supported_interfaces`,
  `skills` (one per skill descriptor), `security_schemes` and `security_requirements` derived from
  the configured identity provider (`bearer` for `static`, `openIdConnect` with the
  issuer's discovery URL otherwise; none when identity is not configured), mirrored per skill.
  The A2A surface builds each card from the registry's descriptor when its routes are mounted,
  not through the adapter, so a card carries the config overlay and a process serves cards for
  agents it does not host; its description is the declared catalog text, else the native
  description field (spec refinement 14), else a neutral sentence naming the agent, since A2A
  requires the field and an empty one is dropped from the served JSON (the descriptor's own
  description stays empty). MCP's agent
  tools are registered from the same descriptors and described by the same text, with a neutral
  sentence about the call when none is declared (spec refinement 8).

### 5. Authorization (`identity/authz/`)

- `Authorizer` ABC: `async agent_level(principal, agent_id) -> Optional[AccessLevel]`; `async
  check_tool(principal, agent_id, tool) -> Decision` (`allowed: bool`, `reason: str`); `async
  filter_tools(principal, agent_id, tools) -> list[str]` (default: per-tool `check_tool`); `async
  visible_agents(principal, candidates) -> list[str]` (default: candidates with a level, the
  registry being the candidate set); `capabilities: ClassVar[AuthorizerCapabilities]`
  (`lists_resources: bool`) so a ReBAC backend can replace the candidate walk natively.
- Role management is optional. The contract a deployment must satisfy is a few functions:
  `IdentityProvider.authenticate` (credential to principal) and the four `Authorizer` questions.
  Agent Kernel stores no roles and no user-to-role assignments; `RoleMapper` and the `static`
  backend's `grants` are the built-in, zero-dependency role management for deployments that want
  one, and a deployment that brings its own authorizer (dotted path or engine) may ignore `roles`
  entirely and decide from `subject`, `groups` and `claims`.
- `AuthorizerFactory`: `create(authorization_config)`; `get()` returns the configured authorizer or
  `None` when the `authorization` block is absent (the enabled-check); `reset()` for tests. Branches:
  `static` (ships first), `casbin` (`casbin` extra), `openfga` (`openfga` extra), `cedar` (`cedar`
  extra), `authzen` (HTTP, no extra), else a dotted path to an `Authorizer` subclass, else
  `AKConfigError`. Only `static` is implemented in the first iteration; `casbin` is the first
  engine after it (settled, Q11: in-process, runs in CI with no service) and the others are named
  branches whose adapters subclass the contract suite when they land. Every backend is built from
  the block alone: a built-in one reads the section of the block named after it, a dotted path
  is handed the whole block (spec refinement 15).
  - Replanned 2026-11-27 (section 13.1, Q21): `casbin`, `openfga` and `authzen` ship in Phase H;
    `cedar` stays reserved. `authzen` needs the `auth` extra, which holds `httpx`.
- `StaticAuthorizer` (`static`) evaluates the `grants` and `tools` of its own section of the
  block, `authorization.static` (its policy source, the shape `identity.provider.static` has;
  an engine backend has a section of its own and owns its policy; spec refinement 15):
  - A grant is `subjects`, `agents`, `level`. `subjects` and `agents` are lists; a bare string is
    coerced to a one-element list, so `agents: support-triage` and `agents: [a, b]` are both
    valid. A grant applies to every (subject, agent) pair it names.
  - Subject grammar: `*` (everyone, anonymous included), `authenticated` (any non-anonymous
    principal, which includes messaging senders the platform did not verify, such as a Gmail
    From address), `provider:<name>` (the principal's provider by exact name, or by prefix when
    the name ends in a colon, so `provider:messaging:` is every messaging sender and
    `provider:oidc` is token-verified callers only), `user:<subject>` (matches the subject of a
    principal of any kind that an identity provider authenticated, so a client-credentials service
    principal is granted the same way; it never matches a `messaging:` or `realtime:` principal,
    whose subject is a platform id the platform may not have verified and that could collide with
    a configured subject, so an edge sender is granted through `provider:messaging:<platform>`,
    `authenticated` or `*`), `group:<name>`, `role:<name>`; an agent entry is an agent id, `*`, or `tag:<name>`, resolved through the
    registry against `AgentDescriptor.tags` (settled, Q18), so `StaticAuthorizer` is constructed
    with the registry; a tag no descriptor carries matches nothing.
  - `agent_level` is the highest level over every matching (subject, agent) pair across all
    grants; `None` when none matches. There are no negative grants at the agent level; `deny`
    exists only for tools.
  - Tool tier: the `tiers` entry for `(agent, tool)` if present, else the system tool's declared
    `tier`, else `read`.
  - `check_tool` allows when the tool is not in `deny`, is in `allow` when `allow` is set, and its
    tier is at or below `agent_level`; `agent_level` of `None` denies everything.
  - With a `static` section that states no grants, every agent is denied for every principal
    except through `visibility`; one warning at startup names the empty grants. A block of type
    `static` with no `static` section is refused when the configuration is loaded (spec
    refinement 15).
- `AccessGate` (class, `identity/authz/gate.py`): the one consumer of registry plus authorizer.
  `get()` returns `None` when authorization is not configured. Methods: `authorize_agent(principal,
  agent_id) -> AccessLevel` (raises `PermissionError` when `None`; raises `AgentNotFoundError`,
  a `LookupError` reading `Agent '<id>' not found`, when the registry has no descriptor: the
  error and the 404 of an agent the caller may not see and of an unknown agent named in a
  request, spec refinement 9),
  `visible(principal, descriptor) -> bool` (`agent_level is not None`,
  or `visibility` admits: `public` everyone, `internal` non-anonymous, `private` nobody; settled Q5:
  visibility never confers a level), `visible_agents(principal) -> list[AgentDescriptor]`,
  `tool_filter(principal, agent) -> ToolFilter` (the per-run allow set over
  `agent.get_tool_names()`, with `reason` per denied tool and the resolved `level`, which
  `ToolContext.access_level` exposes).
- As built (spec refinement 16):
  - The policy checks below are the backend's own (`Authorizer.validate`, which the gate calls).
  - `Module.load` leaves the registry-wide warnings to the `get_router()` call.
  - A shared-channel session is matched on provider and namespace alone.
  - A request naming no agent is decided for the default agent where the agent runs.
- As built (spec refinement 17):
  - A scheduled task keeps the surface of the request that created it, and its occurrences are
    served the agents on it.
  - The precheck at the accepting process covers a named agent.
    - A process whose registry knows no agent skips it, which leaves the answer to the runner.
  - An occurrence is skipped whenever the availability check refuses its named agent, with or
    without an `authorization` block.
  - A catalog entry is narrowed over the tools its descriptor records (`AccessGate.narrow`).
- As built (spec refinement 18):
  - A2A answers a refusal in front of the SDK, which has no permission error.
    - A hidden agent is the bare 404 of an unmounted path, on every route.
    - A visible agent the caller holds no level on is a 403.
  - A card's ETag is the SDK's, over the card as served.
  - A2A and the direct AG-UI handler decide among the agents they serve, without reading the
    registry per request.
  - A realtime call whose caller is refused is told once and held back.
  - A2A's routes are mounted per agent, so one fallback route behind them answers every request
    no A2A route served the same for every name: a name that is not mounted, a wrong method, a
    refused credential, a trailing slash.
    - Cost: with an `authorization` block a wrong method is a 404, not a 405.
- As built (spec refinement 19):
  - A `tag:` entry is matched against a hosted agent's own descriptor, so no run reads the
    registry for a tag.
  - The registry is listed only for an agent hosted elsewhere, at most once per question or
    listing.
- Startup validation (`AccessGate.validate_configuration()`, called from `Module.load` for the
  agents it loads and from the handlers' `get_router()`): an `allow`, `deny` or `tiers` entry naming
  a tool the loaded agent does not have raises `AKConfigError`; a grant naming an unknown agent id
  or a `tag:` no loaded descriptor carries only warns, since the agent may be hosted by another
  process. With `authorization` configured, an agent on LangGraph or smolagents whose native tool
  set includes tools AK did not bind raises `AKConfigError` here (settled, Q12), because those
  adapters cannot gate them (section 7).
- `AuthorizerContract` (`identity/authz/testing.py`): level resolution across all six subject
  forms, highest-level-wins, `*` and `tag:` agent grants, tier gating, `allow` / `deny` precedence, anonymous
  handling, and `visible_agents` equivalence with the candidate walk; every backend subclasses it.

### 5.1 Worked example: how users, agents and tools combine

- Subjects come from two places: IdP groups verbatim (`group:`) and AK roles produced by the
  configured `RoleMapper` (`role:`); with no mapper, grants use `group:`, `user:` and `provider:`
  only. Roles never carry across an omnichannel link: a Slack sender holds whatever its own
  principal matches, and a deployment that wants linked identities to share roles resolves the
  profile in a dotted-path `RoleMapper`. A role is
  not bound to one agent; a grant binds subjects to agents (or `*`) at a level. A tool's tier is
  per agent, so the same tool name can be `write` on one agent and `admin` on another.
- Who holds a role is decided in the IdP, not in AK: membership is managed there and arrives in
  the token under the claim paths the provider block names; the mapper only renames provider
  values into the deployment's vocabulary (a `pass_through` path exposes IdP-issued roles as
  `role:` subjects unchanged). AK stores no user-to-role assignments; a direct per-user grant uses
  `user:<subject>`, and the `static` provider lists groups and roles per credential for dev.

```yaml
identity:
  role_mapper: {type: mapping, mapping: {sre-oncall: [operator], platform-admins: [admin]}}
authorization:
  type: static
  static:
    grants:
      - {subjects: role:admin,     agents: "*",                     level: admin}
      - {subjects: role:operator,  agents: k8s-troubleshooter,      level: write}
      - {subjects: group:support,  agents: [support-triage, faq],   level: write}
      - {subjects: authenticated,  agents: support-triage,          level: read}
      - {subjects: "*",            agents: faq,                     level: read}
    tools:
      - agent: k8s-troubleshooter
        tiers: {kubectl_get: read, kubectl_describe: read, kubectl_apply: write, kubectl_delete_namespace: admin}
      - agent: support-triage
        tiers: {lookup_ticket: read, create_ticket: write, refund: admin}
        deny: [delete_ticket]
registry:
  agents:
    faq: {visibility: public}
    support-triage: {visibility: internal}
    k8s-troubleshooter: {visibility: private}
```

| Principal (from the IdP) | `faq` | `support-triage` | `k8s-troubleshooter` |
|---|---|---|---|
| anonymous | `read`: listed, chats, `read`-tier tools | 404 (not visible, no level) | 404 |
| Dave, authenticated, no groups | `read` | `read`: listed (`internal`); `lookup_ticket` only; `create_ticket` hidden, and invoking it by name returns the reason string | 404 |
| Bob, groups `[support]` | `write` (the list grant) | `write` (highest of `authenticated` read and `group:support` write): `lookup_ticket`, `create_ticket`; `refund` hidden (`admin` tier); `delete_ticket` denied by `deny` whatever the level | 404 |
| Alice, groups `[sre-oncall]`, mapped role `operator` | `read` | `read` | `write`: `kubectl_get`, `kubectl_describe`, `kubectl_apply`; `kubectl_delete_namespace` hidden; sandbox tools (declared `write`) available |
| Carol, groups `[platform-admins]`, mapped role `admin` | `admin` | `admin`: every tool except `delete_ticket` (`deny` beats level) | `admin`: every tool |

- On Alice's run the published principal is `subject=alice, groups=[sre-oncall],
  roles=[operator], actor=Principal(kind=agent, subject=k8s-troubleshooter)`, so a tool calling a
  downstream API can bind or log both the user and the agent acting for her.
- Removing `support-triage`'s `authenticated` grant makes it listed-but-unusable for Dave (403 on
  chat, still visible); changing its visibility to `private` makes it 404 for him instead.
- Levels are ordered and cumulative: a tool is offered when its tier is at or below the
  principal's level, so `read` reaches `read`-tier tools, `write` reaches `read` and `write`,
  and `admin` reaches every tier. In the table above Bob (`write`) gets `lookup_ticket` and
  `create_ticket` but not `refund`, and Carol (`admin`) gets all three. `deny` and `allow` apply
  in addition to the tier check: a denied tool is refused at any level, and a set `allow` list
  limits the offer to the tools it names.
- A higher level widens which tools are offered; it never changes what a tool does. A
  `read`-tier tool behaves the same for Carol as for Dave. The tier is a static property of the
  tool on that agent (`authorization.static.tools`); the level is the per-principal value resolved from
  `grants`. A capability whose read and write forms should reach different principals is
  modelled as two tools with two tiers (`lookup_ticket` at `read`, `create_ticket` at `write`),
  the recommended pattern. A tool that cannot be split declares the tier of its least-privileged
  mode, so every principal who may use the agent sees it, and gates its own write path on
  `ToolContext.access_level`; `None` means no authorization is configured and nothing is
  restricted:

```yaml
tools:
  - agent: support-triage
    tiers: {manage_ticket: read}   # least-privileged mode; the tool refuses writes itself
```

```python
async def manage_ticket(ctx: ToolContext, action: str, ticket_id: str, **fields) -> str:
    level = ctx.access_level
    if action != "get" and level is not None and level < AccessLevel.WRITE:
        return f"manage_ticket: action '{action}' requires level write; the current principal has {level}"
    ...
```

### 6. Enforcement points

| Decision | Fires | Mechanism | Rule |
|---|---|---|---|
| May the principal use agent A | Before selection, on every surface | `AgentService.ensure_agent_available(name, principal)` calls `AccessGate.authorize_agent` after the registration check, through a lazy import inside the enabled-check (the `ChatService._maybe_schedule` pattern) | `PermissionError` maps to 403; a descriptor the principal cannot see maps to 404, so an unauthorized caller cannot distinguish "hidden" from "absent" (the A2A 1.0 rule). Fires before the session loads, before a thread is written (`integration/thread/thread_chat.py:209-217`) and before the pipeline `RequestHandler.run_chat` enqueues (`pipeline/request_handler.py:371-384`, which gains the precheck) |
| Same decision, at the choke point | `Runtime.run` / `stream`, before pre-hooks | `AccessGate.authorize_agent` again when the gate exists, so programmatic and CLI callers are covered | `run` raises `PermissionError`; `stream` yields one `StreamChunk(error=..., done=True)` and stores nothing. Two authorizer calls per request are accepted; the second also yields the level the tool filter needs |
| Which agents the principal may see | Catalog routes | `AccessGate.visible_agents`, narrowed by `surfaces` | Feeds REST, AG-UI, MCP `tools/list`, `/a2a/catalog` |
| Which tools agent A offers this run | Per run, at tool-list time | `Runtime` resolves `AccessGate.tool_filter(principal, agent)` once, after `resolve_run_options` and before the framework-context load, and publishes it under `TOOL_FILTER_CACHE_KEY`; adapters apply it natively (section 7) | Visibility only; hidden tools are not a boundary |
| May agent A invoke tool T now, for this principal | Call time | The same filter re-checked at the call through each adapter's native gate or wrapper (section 7) | A denied call returns a tool result string naming the reason (`"Tool 'apply_manifest' requires level write; the current principal has read"`), never an exception into the framework (the OKF `write_kb` behaviour, `knowledgebase/okf/tools.py:150-152`); a failure inside the gate itself denies |
| May the principal continue session S | `Runtime.run` / `stream`, after the agent check; the thread path at `ConversationThreadManager.get_or_create_thread` | `AccessGate.authorize_session(principal, session)`: allowed when the gate is absent, the session has no owner, the owner's namespace and subject equal the principal's, or the owner is a shared-channel principal (`messaging:` or `realtime:`) and the principal has the same `provider` and `namespace` (Q17, refined 2026-11-09: a shared session is bound to its platform scope rather than to one sender, so another member of the Slack workspace continues it and a REST caller who learned the conversation's session id cannot); otherwise `PermissionError`, an anonymous caller included: an owned session was opened by an authenticated principal, and knowing its id is not a credential, whatever the agent grant says. The thread path compares the existing `Thread.user_id` with the principal before any write (`integration/thread/manager.py:109-115` checks nothing today) | Closes session continuation by anyone who knows a `session_id`; 403 at the choke point, and before a thread message is written on the thread path |
| May the principal resume paused run R | `Runtime._validate_resume` (`core/runtime.py:273-332`) | Compares the recorded `PausedRun.subject` with the principal; a differing non-anonymous subject is `PermissionError` | Today no check exists; the HITL design deferred approver identity |
| Threads, schedules, sandbox principal | Existing checks | Unchanged ownership rules; any level creates a thread or a schedule, and a schedule is re-checked at fire time (settled, Q13); `AgentPrincipalResolver` reads `ToolContext.principal` so `sandbox.identity.mode: user` works with the run principal and no custom resolver | Absorbing ownership checks into the authorizer is round 2, as is re-keying the thread and schedule records on namespace and subject: their read, amend and cancel paths stay keyed on the subject, which is unique within the one identity provider a deployment's direct surfaces run (the fire-time match and the session owner already compare the namespace) |

- HTTP mapping: `PermissionError` to 403 is added beside the `ValueError` to 400 branches in the
  `ChatService` presentation wrappers (`core/chat_service.py:690-695, 708-713`) and in every
  `AuthorisedRESTRequestHandler` route; the schedule handler's `_as_http_error`
  (`schedule/handler.py:160-172`) already has it.
- Scheduled occurrences carry the owner's frozen `Principal` in the trigger body where
  `docs/specs/629-scheduled-tasks` put `user_id` (the task record's owner stays the subject), so
  the runner re-checks the level at fire time; a task whose owner has since lost access is
  skipped with one warning and recorded as a trigger with an error, never run. The frozen
  principal is the owner alone, without the creating run's `actor` or `credential_ref`, and a
  trigger is matched to its task on the frozen principal's namespace and subject, not the subject
  alone. Its `groups` and `roles` are those of creation time: an unattended run has no token to
  re-resolve them, so a membership the provider later revokes is not seen until the task is
  recreated; operators revoke through the grants, which are evaluated at fire time, or by
  cancelling the task (documented limitation).

### 7. Framework adapter tool gates

- Shape is consistent across adapters, behaviour is not (no feature-forcing): each adapter applies
  the run's `ToolFilter` at list time where its framework has a hook and at call time through a
  hook or wrapper; what it cannot cover is declared: warned once per runner where the gap is a
  framework's hosted or built-in tools, refused at startup where it is application-bound tools
  (settled, Q12).

| Adapter | List time | Call time | Not covered |
|---|---|---|---|
| Microsoft Agent Framework (agent-framework-core 1.20.0, `framework/maf/`) | none (the tool list is static on the agent); as built, a chat middleware leaves denied tools out of each request (review of #1018) | a per-run `FunctionMiddleware` passed through `Agent.run(middleware=...)` that sets a denial result instead of calling next; as built, first on the native agent | hosted and provider-executed tools |
| Realtime runners (`core/realtime/runner.py:124`) | none (the session's tool list is declared at connect) | the AK-owned `execute_tool` entry point, before the adapter runs the tool | none: this is the one place AK already owns the call |
| OpenAI Agents SDK (0.20.0) | `FunctionTool.is_enabled` composed with any user-set callable (AND) | `tool_input_guardrails` entry returning `reject_content(reason)` | Hosted tools (web search, file search, computer use) |
| Pydantic AI (2.13.0) | a per-run `capabilities=[AKToolGateCapability]` whose `prepare_tools` drops denied definitions, composed AK-first with any caller capabilities (2.13.0 has no `prepare_tools` on `Agent`; spec refinement 2) | the same capability's `before_tool_execute` raising `ModelRetry(reason)` | none: the capability sees every `ToolDefinition`, attached toolsets included |
| Google ADK | none (the tool list is static on `LlmAgent`) | `before_tool_callback` composed AK-first with the user's; returns `{"error": reason}` | ADK built-in tools |
| CrewAI (1.15.18 in the lock) | none | one process-wide `before_tool_call` hook (available since 1.9.1) returning `False`; CrewAI's own "blocked by hook" message reaches the agent | tools not routed through the executor |
| LangGraph | none (compiled graph) | wrapper around the `StructuredTool` callables produced by `LangGraphToolBuilder.bind` | tools bound natively by the application: with `authorization` configured, an agent on this runner that has them fails `AccessGate.validate_configuration` with `AKConfigError` (settled, Q12) |
| smolagents | none | `Tool.forward` wrapped on every tool in `agent.tools` at wrap time, native ones included | tools added to `agent.tools` after wrap time: refused at startup with `authorization` configured, as for LangGraph (settled, Q12; spec refinement 4) |
| Claude Agent SDK (`framework/claude/`, #833) | per run: a denied `mcp__ak__<name>` is left out of the `allowed_tools` the runner builds and added to `disallowed_tools` on the run's `ClaudeAgentOptions`, so the SDK never offers it | the per-run `PreToolUse` matcher the HITL gate already installs (`framework/claude/claude.py:512`) answers `permissionDecision: "deny"` with the reason in `permissionDecisionReason`; AK's check runs ahead of the approval branch, so a denied tool never pauses | Claude Code's built-in tools and tools from other `mcp_servers`: `get_tool_names` lists only the tools the in-process `ak` server serves, and the gate leaves the rest to the SDK's own permission settings |

- As built (spec refinement 20), for OpenAI, Pydantic AI, MAF and Claude:
  - A gate refuses a tool the filter never listed, so an adapter declares every tool its gate
    can see.
  - OpenAI: the tools of the agents a run hands off to, or uses as tools, are declared under
    the agent the run started with and gated by its filter.
    - A policy for that agent states their tiers; the other agent's policy is not consulted.
  - OpenAI: an MCP server, and a handoff that does not hold its agent, are ungated and refused
    at startup under `authorization` (the Q12 rule). A hosted tool is declared and not gated.
  - OpenAI: the gate is put on the native tools only when the block is configured.
  - Pydantic AI: a denied call is answered with the reason as its result, not with a retry.
  - Pydantic AI: a tool behind a prefixed or renamed toolset is declared under the name the
    model calls.
  - A call approved while paused is decided again by the filter of the resume.
  - A gate that cannot answer refuses the tool.
- As built (spec refinement 21), for ADK and CrewAI:
  - A framework's own control-flow tools are not gated: ADK's transfer and structured-response
    tools, CrewAI's delegation tools.
    - A policy cannot deny a move between agents; the tools reached next are gated.
  - ADK: the callback is on every agent a run can reach, agents used as tools and the nodes of
    nested workflows included, and their tools are declared under the root.
  - CrewAI: a refused call is blocked by a before hook, and an after hook gives the model the
    reason in place of CrewAI's own line.
  - CrewAI: an agent that may delegate declares its coworkers' tools.
  - Both are put in place only when the block is configured.
- As built (spec refinement 22), LangGraph, smolagents and realtime:
  - A realtime call with several participants runs its tools as all of them: a tool is offered
    only when every participant who has spoken may use it, at the lowest of their levels.
    - The principal a tool reads is still the last speaker's.
  - smolagents: `final_answer` and calls to managed agents are not gated; managed agents' tools
    are declared under the manager.
  - smolagents: a code agent on a remote executor is ungated as a whole, so it does not load
    under `authorization`.
  - LangGraph: the tools of compiled subgraphs are declared and checked.
  - OpenAI realtime answers a denied tool `Tool <name> not found`, without the reason.
  - Tools a provider runs are logged once per agent at startup (`Agent.provider_tool_names`).
- As built (review of #1018):
  - OpenAI: a tool the SDK runs in the process without asking the gate (a local shell, an
    apply-patch editor, a computer, a custom tool) is ungated, so the agent does not load under
    `authorization`; only the hosted tool types and a shell in a hosted container are the provider's.
    Both are allowlists: a tool type or environment a later SDK adds is refused until it is classified.
  - MAF: a denied tool is also kept from the model (a chat middleware), and both middleware sit
    first on the native agent, ahead of the application's own, only under `authorization`.
  - ADK's `FinishTaskTool` is a control-flow tool like transfer.
  - CrewAI: the gate's before hook runs first, and a call is decided by the tool's declared name.
  - smolagents: a code agent's tools see the run's context on the local executor's worker thread.
  - Realtime: a participant the authorizer cannot answer for leaves the room no tool, whoever speaks
    next, and their next input asks again.
- Every adapter resolves nothing itself: it reads `TOOL_FILTER_CACHE_KEY` from the session's
  volatile cache (set by `Runtime`), so with no `authorization` block the filter is absent and the
  native calls are keyword-for-keyword what they are today (the #754 invariant).
- The HITL approval flags stay the frameworks' own (`needs_approval`, `requires_approval`,
  `require_confirmation`, LangGraph `interrupt()`, MAF `approval_mode`, forwarded by
  `ToolBuilder.bind(funcs, **options)` since #765). The gate composes with them: a tool the filter
  excludes is never offered, and an allowed `write` tool may still pause for approval. Nothing in
  this design turns a denial into a pause.
- System-prompt text about system tools is composed per agent at load time
  (`core/tool.py:257-276`) and is not filtered per run; a principal below a tool's tier may read
  about it and receives the reason string on invocation. Documented limitation.

### 8. Protocol surfaces

- REST and pipeline: section 2; `GET /api/v1/agents` per section 4.
- MCP (`api/mcp/`): since #829 the MCP executor only enqueues (`api/mcp/akmcp.py:85-87`), so the
  io-handler is the surface. When identity is configured, the FastMCP app is built with a
  `TokenVerifier` adapter over the `IdentityProvider` (`fastmcp.server.auth.TokenVerifier.verify_token`,
  FastMCP 3.4.7) and publishes RFC 9728 protected-resource metadata through `RemoteAuthProvider`
  for the OIDC-family providers; the executor serializes the verified principal into the enqueued
  body (section 3.1) and the runner passes it to `Runtime`; `tools/list` returns only agents
  visible to the caller and exposed on `mcp`; a call to another agent is an MCP tool error. With
  no identity block MCP stays open as today.
- A2A (`api/a2a/`): the A2A routers already sit behind the global REST dependency
  (`api/http.py:193-194`), so the principal is on `request.state`; the executor (which also only
  enqueues since #829, `api/a2a/a2a.py:76-78`) serializes it into the body the same way. It does
  not rely on the a2a-sdk `ServerCallContext.user`, which the SDK (1.2.3) leaves unauthenticated
  without a Starlette `AuthenticationMiddleware`; the principal reaches the executor through a
  `ServerCallContextBuilder` passed to `create_rest_routes`, carrying `request.state.principal`
  in `call_context.state` (spec refinement 5). `/a2a/catalog` and the well-known card route
  return cards for agents visible to the caller and exposed on `a2a`; cards per section 4, built on
  the 1.x shape the builder already emits (`core/builder.py:63-74`).
- AG-UI: the `/agents` listing becomes `visible_agents` narrowed by `surfaces` and
  `supports_streaming`; `_resolve_agent` keeps its 404 rule and adds 403 for a visible agent the
  principal holds no level on.
- Messaging, LiveKit, resume and CLI: section 2.

### 9. Configuration (`core/config.py`)

- Three new optional top-level blocks. Presence is the enablement: `identity` (identity
  resolution), `authorization` (enforcement), `registry` (backend selection; absent = `in_memory`).
  No `enabled` flag anywhere. The env-var materialization caveat threads and schedules have
  applies: any `AK_IDENTITY__*` variable materializes the block, and a materialized `identity`
  block with an `oidc` provider and no `issuer` fails at startup with `AKConfigError`, which is the
  intended fail-fast.

```yaml
identity:
  provider:
    type: oidc                      # oidc | cognito | entra | firebase | static | dotted path
    issuer: https://login.example.com/realms/ak
    audience: agent-kernel
    jwks_uri: null                  # optional override of discovery
    algorithms: [RS256, ES256]
    leeway: 30
    required_claims: []
    claims: {subject: sub, groups: groups, roles: roles}
    cognito: {region: eu-west-1, user_pool_id: eu-west-1_abc, token_use: access}
    entra: {tenant_id: ...}
    firebase: {project_id: ...}
    static:
      principals:                   # credential key -> principal; values resolved via `secret`
        CLI_TOKEN: {subject: alice, groups: [support], roles: [admin]}
  role_mapper:                      # optional; absent = Principal.roles stays empty
    type: mapping                   # mapping | dotted path to a RoleMapper
    pass_through: null              # claim path whose values become roles as-is, e.g. roles
    mapping: {ak-admins: [admin]}   # provider group or claim value -> AK roles
  credentials:                      # optional; absent = ToolContext.credentials raises CredentialError
    store: {type: in_memory}        # in_memory | redis | valkey | dynamodb | dotted path
    encryption_key: AK_CREDENTIAL_KEY   # secret key name, resolved via the secret capability
    inbound_ttl: 300
    exchangers:                     # per audience; only passthrough ships now (settled, Q19)
      - {audience: "https://mcp.example.com", type: passthrough}   # dev only, warns at startup
      # when required: {audience: "api://billing", type: entra_obo, scopes: [Invoices.Read]}
authorization:
  type: static                      # static | casbin | openfga | cedar | authzen | dotted path
  static:                           # the static authorizer's policy; each built-in backend has its own section
    grants:
      - {subjects: role:admin, agents: "*", level: admin}
      - {subjects: [group:support, role:cx-lead], agents: [support-triage, faq], level: write}
      - {subjects: authenticated, agents: faq, level: read}
    tools:
      - agent: support-triage
        tiers: {create_ticket: write, lookup_ticket: read}
        allow: null                 # optional allow-list over the agent's bound tools
        deny: [delete_ticket]
registry:
  type: in_memory                   # in_memory | redis | valkey | dynamodb | dotted path
  redis: {url: redis://localhost:6379, prefix: "ak:registry:", ttl: 0}
  dynamodb: {table_name: ak-agent-registry}
  agents:
    support-triage:
      version: 1.2.0
      description: Triage support tickets
      owner: cx-platform
      tags: [support]
      visibility: internal
      surfaces: [rest, agui]
```

- Reuse: `_RegistryRedisConfig(_RedisConfig)`,
  `_RegistryValkeyConfig(_ValkeyConfig)`, `_RegistryDynamoDBConfig(_DynamoDBConfig)` change
  defaults only (`prefix: "ak:registry:"`, `table_name: "ak-agent-registry"`, `ttl: 0`); the
  `auth` extra is reused for PyJWT; the `secret` block resolves static credentials; the shared
  pagination helpers back the catalog.
- New fields and their readers, each with a one-line reason it cannot be derived:

| Field | Reader | Why it cannot be derived |
|---|---|---|
| `identity.provider.type` and the per-provider blocks | `IdentityProviderFactory` | nothing in `AKConfig` names an IdP |
| `identity.provider.claims`, `algorithms`, `leeway`, `required_claims`, `jwks_uri` | `OIDCIdentityProvider` | provider claim conventions differ (`research/identity-and-delegation.md` A.2) |
| `identity.role_mapper` (`type`, `mapping`, `pass_through`) | `RoleMapperFactory`, the `mapping` mapper | IdP groups are identity facts, AK roles are policy; optional by design |
| `identity.credentials.store`, `encryption_key`, `inbound_ttl`, `exchangers` | `CredentialStoreFactory`, `CredentialBroker`, `TokenExchangerFactory` | where tokens live and how they are exchanged cannot be derived from the provider block (section 3.1); only `passthrough` ships in this change |
| `authorization.type` | `AuthorizerFactory` | backend selection |
| `authorization.static.grants`, `authorization.static.tools` | `StaticAuthorizer` | the policy itself |
| `registry.type` and backend blocks | `AgentRegistryFactory` | settled Q9 |
| `registry.agents.<id>.*` | `Runtime.register` overlay | deployment-owned metadata not known to code |
| `AgentDescriptor.surfaces` | catalog routes and the four protocol surfaces | replaces three lists (section 10) |

- Every new field carries a `description`; defaults keep existing YAML and `AK_*` variables valid.

### 10. Breaking changes

- No compatibility shims and no migration window (decided 2026-11-04, revisiting Q2, Q3 and Q6):
  every removal below is outright, in one release, and the examples, docs and skills move in the
  same change (section 12).
- Removed from the request surface: `BaseChatRequest.user_id` and the WebSocket envelope
  `user_id` (`core/model.py:427, 497-518`); a request carrying either is rejected (section 2).
  `group_id` and `thread_name` stay.
- Removed from the programmatic surface: the `acting_user_id` parameters of `Runtime.run` /
  `stream`, `AgentService.run_multi` / `stream_multi` and the `AgentHandler` wrappers, replaced
  by `principal`; `ACTING_USER_CACHE_KEY`, replaced by `Session.get_principal()` (section 1).
- Removed: the `agentkernel.auth` package (`AuthValidator`, `ValidationContext`,
  `ValidationResult`, `Authoriser`, `AuthValidatorAuthoriser`), `RESTAPI.add_auth_handlers`,
  `AWSWebsocketAPI.set_auth_handler`, `APIGatewayAuthorizer(validator=)`, and every
  `auth_validator=` / `authoriser=` constructor argument on the handlers, gateways and
  io-handlers; `identity.provider` is the only way to authenticate, with a dotted path for custom
  logic (section 2). The WebSocket `userId` claim contract goes with them.
- Removed from config: `mcp.agents`, `a2a.agents`, `agui.agents` (`core/config.py:142, 150,
  1228`); the descriptor's `surfaces` is the only source (section 4), and a config that still
  names them fails at startup with `AKConfigError` naming the replacement. `mcp.expose_agents`
  keeps its meaning. `agui.default_agent` validation becomes "exposed on `agui`".
- `Runtime.register` raises `AgentRegistrationError` (an `Exception` subclass) instead of a bare
  `Exception`; `Runtime.agents()` keeps returning the live dict.
- Removed from the adapter contract: `Agent.get_a2a_card`, on the base class and the eight
  adapters. An adapter reports its tools through `get_tool_names()` and `_tool_descriptions()`
  instead, and one that still defines the old method is told once that nothing calls it.
  `Agent.get_description()` stays, concrete and unread (spec refinement 8).
- What a surface publishes about an agent is catalog text: an A2A card's description and an
  agent's MCP tool description no longer carry the agent's instructions or backstory. They
  carry the declared description, else the framework's own description field for the agent
  where it keeps one, else a neutral sentence naming the agent. A card's `version` is the
  descriptor's, not the library's (spec refinements 8 and 14).
- A chat request entering by the REST API for an agent whose `surfaces` leaves out `rest` is
  answered like one for an unknown agent, where the agent was only left out of the catalog, and
  a request naming no agent runs the first agent on `rest` (iteration 17b; spec refinement 13).
  The request carries the surface it entered by (`BaseChatRequest.surface`), which the entry
  point sets and a client may not send: a body that used `surface` as a context key of its own
  is a 422.
- `GET /api/v1/agents` returns `{"agents": [<descriptor>...], "next_cursor": ...}`, the agents on
  the `rest` surface in id order and without their `identity`, where it returned a list of
  names. AG-UI's `/agents` lists ids in id order too.
- A request naming an agent the registry does not know is answered 404 `Agent '<name>' not found`
  on the HTTP routes, where it was 400 `No agent available`, the answer a hidden agent gets
  (spec refinement 9). A process that runs agents itself answers the same for an agent only
  another process hosts. The error is `AgentNotFoundError`, which the surfaces map by its own
  class so that a `KeyError` out of a run stays a 500.
- `api.enabled_routes.agents` (`core/config.py:111-112`) stays declared and unread; not in scope.
- `a2ui.agents` (`core/config.py:1093`) scopes the A2UI labelling post-hook, not access, and stays
  with the capability scopes of Q8.
- Stored data: session, thread and schedule records keep their layout; sessions gain the `owner`
  key on first authenticated use, scheduled-task trigger bodies gain `principal`, and the registry
  store is new. Scheduled tasks and threads that exist before the change are not migrated in the
  system: a task's trigger body was frozen at the provider with `user_id` and is refused at fire
  time, `ScheduleManager.update` refuses to amend such a task (an amendment would re-freeze its
  body with no owner, and the occurrences would run anonymous and unrecorded) while cancelling it
  stays possible, and a thread stays keyed on the `user_id` it was created with. Operators
  recreate the tasks and migrate or discard the threads outside the system (decided 2026-11-09; it
  does not gate the phase A merge).

### 11. Testing

- New: `tests/test_identity_provider_*.py` per built-in subclassing `IdentityProviderContract`
  (RSA and EC test keys, a local JWKS server fixture); `tests/test_authorizer_static.py` subclassing
  `AuthorizerContract`; `tests/test_agent_registry_*.py` per backend over fakes of the shared
  drivers; `tests/test_access_gate.py` (visibility rules, 403 versus 404, tool filter, `tag:`
  resolution, the native-tool refusal for LangGraph and smolagents);
  `tests/test_tool_gates_<adapter>.py` for the eight adapters and the realtime entry point (denied tool hidden where supported,
  denied call returns the reason string, no-authorization path keyword-for-keyword unchanged);
  `tests/test_session_identity.py` (`ak.` keys refused from application code, `get_principal`,
  `get_owner` and `ToolContext.access_level` read-only, `access_level` `None` without
  authorization, owner set once and persisted with its namespace, principal never persisted,
  ownership 403 on a subject or namespace mismatch, messaging and realtime exemption); `tests/test_identity_credentials.py` (store TTL and encryption, the inbound
  entry deleted at run end, no token in the queue body or logs, `TokenExchangerContract` run
  against `passthrough` and a fake exchanger, `passthrough` warning, broker cache keyed per
  audience, `CredentialError` when no exchanger matches the audience).
- Changed: `tests/test_api_http.py:185-289` (the dependency stores the principal; a body
  `user_id` is 400), `tests/test_pipeline_ws.py:350` (envelope `user_id` answered with `FAILED`;
  connection keyed by the subject), `tests/test_module.py:146` (`AgentRegistrationError`),
  `tests/test_agui_handler.py` (403 branch; provider instead of `authoriser=`),
  `tests/test_api_mcp.py` (token-verified tool listing), A2A card tests (1.x fields), the
  schedule tool tests (`acting_user()` over the principal).
- Deleted with the seams they pin: `tests/test_authoriser_shared.py` and the `AuthValidator`
  cases in the handler, gateway and serverless router tests; their surviving assertions move to
  the provider and authenticator suites.
- Riskiest consumer: `pipeline/request_handler.py` (precheck before enqueue) gets dedicated cases
  for the io-handler process with a store-backed registry and no local agents.
- Run: `cd ak-py && uv run pytest`.

### 12. Documentation and skills

- New page `docs/docs/advanced/identity-and-access.md`; updates to `api/rest-api.md` (subject
  propagation; `user_id` removed from the request), `api/mcp-server.md`, `api/a2a-server.md`, `api/agui-server.md`,
  `advanced/threads.md`, `advanced/scheduling.md`, `advanced/sandbox.md` (default resolver reads the
  run principal), `advanced/queue-mode-guide.md` (store-backed registry in multi-process), and the
  deployment pages that describe validators, which now describe `identity.provider`.
- Examples move in the same change: every `AuthValidator` / `Authoriser` demo (the five WebSocket
  examples under `examples/aws-containerized` and `examples/aws-serverless`, `crewai-auth`, the
  thread, AG-UI, HITL and A2UI examples, the serverless auth lambdas) becomes an
  `identity.provider` block, `static` for demos; the three configs naming `mcp.agents` /
  `a2a.agents` (`examples/aws-containerized/mcp/multi`, `examples/k8s/openai-queue-mode`) move to
  `registry.agents.<id>.surfaces`; request bodies and READMEs drop `user_id`. The
  `ak-cloud-deploy` user skill's `userId` contract is rewritten to the provider.
- `ak-dev-architecture` gains an Identity and Access section; new `ak-dev-new-identity-provider`
  and `ak-dev-new-authorizer` dev skills in the `ak-dev-new-*` family; `ak-dev-write-spec` and
  `ak-dev-review-pr` need no change.
- Wherever supported providers are listed (the docs site, the READMEs, the user skills, the
  examples), Auth0 is named as a supported provider served by the `oidc` type, with its block
  spelled out (decided 2026-11-10): the tenant issuer with its trailing slash, the API identifier
  as audience, and the namespaced roles claim as `claims.groups`; Keycloak and Okta are likewise
  `oidc` configurations.
- One example per supported provider and per phase A and B identity feature (plan iteration 29,
  the last): the OIDC family against a Keycloak container with Auth0 and Okta as documented
  alternates, a bring-your-own provider, the principal in tools and hooks, the CLI token, MCP and
  A2A with bearer tokens, the sandbox's default resolver, and Cognito, Entra ID and Firebase in
  their deployments. The features phases C to F add are outside its scope.

### 13. Phase H, replanned (2026-11-27): engines, token exchange and examples

- Phase H grows from identity examples into three parts: more authorizers (13.1), the first real
  token exchanger (13.2), and examples for every identity provider, every authorizer and
  downstream credentials (13.3). Azure Functions is gone from `develop` (#984), so the two
  planned `azure-serverless` examples move or go.
- Two branches, one PR each (Q23): Phase H is the code (13.4 first, then 13.1 and 13.2), Phase I
  the examples (13.3), which depend on it.

### 13.1 Authorizer engines

- `casbin`, `openfga` and `authzen` ship beside `static`; `cedar` stays a reserved name (Q21).
  - `casbin`: in-process, a policy in files, CI with no service (Q11's first engine).
  - `openfga`: relationship-based; lists the objects a user may reach natively, so it is the first
    backend with `capabilities.lists_resources = True` and its own `visible_agents`.
    - Refined while building (2026-12-02, spec refinement 30): it lists by checking the candidates in
      one batch, and `lists_resources` stays false. OpenFGA's list call stops at a maximum and a
      deadline the server sets without saying it did, so an agent a caller may run could be missing
      from its catalog; the candidates are the registry's agents, a known and short list, for which
      a check each is exact.
  - `authzen`: one HTTP client for the Authorization API 1.0 (an OpenID Final Specification since
    January 2026), reaching any decision point that conforms to it.
    - Refined while building (2026-12-02, spec refinement 31): it reaches a decision point at the
      API's default paths; the decision point's own metadata is not read, since a decision point
      behind a proxy names another address than the one it was reached at and would be discarded.
- Each one, the shape `static` set (`ak-dev-new-authorizer`):
  - an `Authorizer` subclass in `identity/authz/<name>.py`, built by `from_config` from its own
    section `authorization.<name>`; the section is required when `type` names it;
  - a factory branch in place of its reserved name, its import behind `require_extra`, a lazy
    export from `agentkernel.identity`;
  - `AuthorizerContract` passing with the contract's policy loaded into the engine (casbin from
    files; openfga and authzen against a fake of the service, never the network in unit tests).
- One mapping from Open Agent Kernel's two questions to every engine, so a policy reads the same
  across them. These names are the defaults: 13.5 (2026-11-30) lets a section replace them, and
  lets it hand tool decisions to the engine.
  - agent level: ask `admin`, `write`, `read` on resource `agent:<id>`, in that order; the first
    allowed is the level, none allowed is `None` (the gate keeps deciding 404 against 403);
  - tools: the engine is not asked. Refined while specifying (2026-11-27, spec refinement 26):
    an engine cannot express the tier defaults (a tool with no tier is `read`, a system tool's
    declared tier), since a relationship store denies an object it has no tuples for. So the tool
    policy stays Open Agent Kernel's, the `tools` list `static` takes (tiers, allow, deny),
    evaluated by one shared base class against the level the engine answers;
  - subject: the principal in the static grammar's forms (`user:`, `group:`, `role:`,
    `provider:`, `authenticated`, `*`); a messaging or realtime sender never matches `user:`,
    the static rule;
  - groups and roles come from the principal on each request and are never written into an
    engine: openfga receives them as contextual tuples, authzen as subject properties, casbin
    evaluates each of the principal's forms.
- `tag:` grants: each engine is asked about the agent's tags too (`tag:<name>` objects in casbin
  and openfga, resource properties in authzen), read the way `static` reads them (the hosted
  agent's own descriptor first).
- Configuration: one section per engine under the existing `authorization` block, no new block;
  each section takes the same `tools` list as `static`.
  - `casbin`: `model` (path to a model file; a shipped default expresses the mapping above) and
    `policy` (path to a policy file). Extra `casbin`.
    - Refined while building (2026-12-01, spec refinement 29): the shipped model orders no levels
      (the highest allowed level is the answer either way); the files are checked when the process
      starts, since Casbin drops or defers what it cannot use; a question scans the policy, so it
      runs off the event loop; and one yes among a caller's subjects is enough, so a deny rule in an
      operator's own model refuses only the subject it names.
  - `openfga`: `api_url`, `store_id`, optional `authorization_model_id`, optional `api_token_key`
    (a secret name, through the `secret` capability). Extra `openfga`; its synchronous client,
    called off the event loop, since one authorizer serves more than one loop.
    - Refined while building (2026-12-02, spec refinement 30):
      - a caller's user is the user of each check, and everything else it is (authenticated, its
        groups, roles and provider) travels as contextual tuples under `membership_relation`
        (default `member`), at most the 100 a request carries; a caller with more is refused;
      - a caller with no user (anonymous, a messaging sender) is asked as a reserved placeholder
        user of the same type, which a public tuple still reaches and no subject can render to;
      - an id is percent-encoded where OpenFGA cannot take it (`%`, `:`, `#`, `*`, whitespace,
        control characters), so a store names `provider:messaging:slack` as
        `provider:messaging%3Aslack`;
      - the questions of one decision are one batch check (OpenFGA 1.8 or later), and a check
        OpenFGA will not evaluate is an error, never a no;
      - `timeout` (seconds) joins the settings; a reference model is packaged as DSL and as JSON.
  - `authzen`: `pdp_url`, optional `token_key` (a secret name), `timeout`. Extra `auth`, which
    holds `httpx` (section 5's "no extra" for `authzen` is corrected here).
    - Refined while building (2026-12-02, spec refinement 31):
      - the caller's user is the subject, and what else it is travels as the subject's properties:
        every name it goes by, its groups, roles, provider and namespace, and whether it is
        anonymous. `subject_properties` gives each the name the decision point's policy reads it by
        (Cerbos reads roles from `cerbos.roles`), null for one that is not sent. New fields for the
        reason `mapping` has them (13.5);
      - a caller with no user (anonymous, a messaging sender) is asked as the reserved placeholder
        subject `openfga` uses, and its own subject is never sent: a policy that names a user by id
        must not reach a sender whose platform id is that user's;
      - the questions of one decision are one batch, sent in requests of `batch_size` (default 50),
        since a decision point limits a request in its own way; one with no batch endpoint is asked
        one evaluation at a time;
      - one HTTP client is kept, synchronous and asked off the event loop, in place of one per call;
      - `tag:` grants are asked as resources of their own (`tag:<name>`), like every engine since
        13.5, and not sent as properties of the agent, which the bullet below first said.
- `validate`: every engine refuses a tool policy naming a tool its hosted agent lacks (the static
  rule, in the shared base class), since the tool policy is Open Agent Kernel's.
- An engine that cannot answer raises, never approves: the run does not start, the tool is refused.
- A run asks its authorizer for the level once (added 2026-12-02, spec refinement 30): the gate
  hands the level a run was admitted at to `Authorizer.check_tools`, which decides every tool of the
  run in one call. Before, the level was asked for again inside `filter_tools` and once more for the
  reason of each refused tool, a round trip each for a remote engine. The default implementation
  asks a bring-your-own authorizer exactly as before.

### 13.2 Token exchange

- `rfc8693` ships as the first exchanger beyond `passthrough` (Q22, reopening Q19): OAuth 2.0 Token
  Exchange at the entry's `token_endpoint`, `subject_token` the run's inbound credential, `audience`
  and `scope` from the entry and the tool's request. The broker's cache (section 3.1) serves
  repeats unchanged.
- The client credential is the agent's own: `client_id` and `client_secret_key` in the descriptor's
  `identity` block, resolved through the `secret` capability (section 3.1, settled); an exchanger
  entry may name a default client for an agent that declares none (Q24).
  - Refined while specifying (2026-11-27, spec refinement 27): the broker is built from the run's
    own agent (`ToolContext`), so it hands the exchanger that agent's `identity` with each exchange;
    `TokenExchanger.exchange` gains the argument (unreleased, so nothing breaks).
- No `actor_token` in this version: Keycloak's standard exchange takes none, and the agent principal
  stays the run's `actor`.
- A refused exchange or an unreachable endpoint is a `CredentialError` carrying the endpoint's OAuth
  `error` code, never a token.
- `TokenExchangerContract` passing on a fake token endpoint. Extra `auth` (`httpx`). `entra_obo` and
  `id_jag` stay reserved names.
- Refined while building (2026-12-02, spec refinement 32):
  - an agent that declares half a client is refused, never given the default client in its place, and
    an entry that carries the `rfc8693` settings under another type is refused when the configuration
    loads, since the default type forwards the user's own token;
  - the client authenticates by HTTP Basic with its id and secret form-encoded first, as RFC 6749 has
    it and Keycloak expects, or in the request body when the entry says so;
  - a client's secret is read for each exchange, so a rotated one is picked up, and the default
    client's once more at startup, so a missing one stops the process;
  - what the endpoint writes about a refusal reaches the debug log only, with the token and the
    secret struck out, and its error code alone reaches the tool;
  - the issued token is kept only as long as a finite `expires_in`, or its own `exp`, says; with
    neither it is handed over and not kept.

### 13.3 Examples

- One per identity provider:
  - `oidc`: `api/identity/oidc-keycloak` (a Keycloak container; Auth0 and Okta as documented
    configurations of the same app);
  - `static`: `api/identity/principal-in-tools` (also what most existing examples run on);
  - bring-your-own: `api/identity/custom-provider`;
  - `cognito`: `aws-serverless/openai-cognito`;
  - `entra`: `azure-containerized/openai-entra`, on Azure Container Apps, in place of the removed
    `azure-serverless/openai-entra`;
  - `firebase`: `gcp-containerized/openai-firebase`;
  - the GCP `openai-auth` examples gain the bring-your-own provider for `X-Forwarded-Authorization`,
    as planned.
- One per authorizer, each over the same small policy (two agents, two groups, one tiered tool) so
  the four read side by side: `api/authorization/static`, `api/authorization/casbin` (no service),
  `api/authorization/openfga` (an OpenFGA container; the test creates the store and model),
  `api/authorization/authzen` (a Cerbos container as the decision point, Q25).
- Two for 13.5, the existing-system case shown end to end:
  - `api/authorization/existing-model`: an OpenFGA store whose model is written in an enterprise's
    own names, reached through a `mapping`, with the `refund` decision handed to the engine
    (`mapping.tool`). It runs on OpenFGA until Q28 names another system.
  - `api/authorization/custom-engine`: a proprietary policy service, a small stand-in the example
    ships, reached through a dotted-path `EngineAuthorizer` subclass with one method. No service.
- Downstream credentials, one example (`api/identity/token-exchange`):
  - Keycloak 26.2 or later issues the user's token and serves the exchange (its standard token
    exchange is RFC 8693 between two clients of one realm, the requesting client confidential);
  - the agent's tool calls a small downstream API that accepts only tokens for its own audience;
  - the `redis` credential store keeps the inbound credential, encrypted (the one store shown);
  - the test asserts the downstream API received a token for its audience and not the inbound
    token, and that an anonymous run's tool reports `CredentialError`.
- Kept from the 2026-11-10 plan: MCP and A2A (`api/identity/protocols`), the CLI
  (`cli/openai-identity`) and the sandbox's default resolver (`sandbox/identity-provider`).
- Dropped: the `azure-serverless/openai` step, since the target is gone.
- CI: local suites in `.github/test-config.yaml`, the container ones self-skipping without docker;
  cloud ones in the weekly tier.

### 13.4 The session owner record (Phase H, first; decided 2026-11-27)

- Today the owner is a plain `"owner"` key in the session's data, written and deleted through the
  public `Session.set` and `Session.delete` (`core/base.py:73, 292-317`), while the principal and
  tool filter sit under reserved `ak.` keys. Deleting it makes the next caller the owner;
  overwriting it reassigns the session; an unreadable value reads as no owner, so the gate admits
  everyone (`identity/authz/gate.py:232-234`) and the owner is never recorded again
  (`core/base.py:299`).
- The record moves to `ak.owner`. No release wrote `owner` (absent from v0.10.0 to v0.10.2), so
  nothing migrates.
- `Session.set` and `Session.delete` refuse any `ak.` key, and the two cache keys (`v_cache`,
  `nv_cache`), whose replacement would drop the reserved keys inside them.
- The stores rebuild a session through a private restore path, not `Session.set`.
- An owner record that exists but cannot be read refuses every principal (fail closed).

### 13.5 An existing policy system, in its own names (added 2026-11-30)

- Requirement (2026-11-30): Open Agent Kernel plugs into an enterprise authorization system that
  already exists, holds the policy and has its own role pattern. Its subjects, resources and
  actions are not Open Agent Kernel's names.
- Motivation:
  - 13.1 fixes the names an engine is asked in: the caller's forms (`SubjectMatcher.forms`,
    `identity/authz/subjects.py:66`), `agent:<id>`, `tag:<name>` and `admin`, `write`, `read`
    (spec 10.2). An existing model would have to be rewritten in them.
  - 13.1 keeps every tool decision in Open Agent Kernel (`TieredAuthorizer.check_tool`,
    `identity/authz/tiered.py:140`). A policy that gives a role a permission ("this role may
    create refunds") has no place in the `tools` list, which only tiers a tool by level.
  - What already works and stays: an enterprise's roles reach the principal under their own names
    through the role mapper (`pass_through`, or a dotted-path `RoleMapper`; `_RoleMapperConfig`,
    `core/config.py:1525`), where a `static` grant names them; and a bring-your-own `Authorizer`
    decides everything itself.
- Mapping: each engine section takes an optional `mapping`. Its defaults are 13.1's names, so a
  deployment that sets none behaves as 13.1 says.
  - `subject`: one template per form (`everyone`, `authenticated`, `user`, `group`, `role`,
    `provider`), with placeholders `{subject}`, `{namespace}`, `{provider}` and `{name}`. A form
    set to null is never sent, for a model that has no notion of it.
    - A messaging or realtime sender still has no `user` form, whatever the template.
  - `resource`: a template for `agent` (`{id}`) and one for `tag` (`{name}`); `tag` set to null asks
    about the agent alone.
  - `levels`: the engine's own action or relation for `read`, `write` and `admin`. A level set to
    null is never answered. Asked highest first, as in 13.1.
  - One template form for every engine, `type:id`, split at the first colon where an engine takes a
    type and an id apart (`openfga`, `authzen`).
  - An unknown placeholder, an empty template or no level at all is an `AKConfigError` at load.
  - Refined while building (2026-12-01, spec 10.2a): a brace outside a placeholder is refused too,
    since it cannot be escaped, and the type of a `type:id` template is literal text, so a value
    never chooses the type it is checked as.
- Engine-decided tools, opt-in (Q26, settled): a `mapping.tool` block hands tool decisions to the
  engine, for that section only.
  - `resource` and `action` templates with `{agent}` and `{tool}`; defaults `tool:{agent}/{tool}`
    and `call`.
  - `names`: a tool's name to the engine's own (a permission such as `refunds:create`), applied
    before the templates, so a tool can be a resource or an action on the agent, as the model has it.
  - With the block, the section's `tools` list must be empty: one side decides tools, never both
    (`AKConfigError`).
  - The engine's own default applies: a tool it holds no rule for is refused. The refusal names the
    tool and the engine, nothing about another principal.
  - Built-in tools keep their declared tier against the level the engine answers (Q27, settled).
  - A principal with no level on the agent is refused every tool, whatever the engine says of the
    tool: the rule the contract already holds every backend to.
  - A `names` entry for a tool no registered agent has is a startup warning. Refined while
    specifying (2026-11-30, spec 10.2a): the map is not per agent, so another process may host the
    tool, and stopping the process would be wrong.
- Components:
  - `AuthorizerMapping` (`identity/authz/mapping.py`): renders a principal's subjects, an agent's
    resources, the level names and a tool question from the section's `mapping`; validates at
    construction.
  - `EngineAuthorizer(TieredAuthorizer)`: what the engines share: the mapping, the highest-first
    walk over subjects and resources, the engine-decided tool path and `AuthorizerError` on
    failure. An engine implements one question (may this subject do this action on this resource)
    and a batch form where its API has one.
    - Refined while building (2026-12-01, spec 10.2a): the question carries the principal as well
      as its subjects in the engine's names, for an engine that decides on attributes (`authzen`
      sends them as subject properties, 13.1); only an answer that is true approves.
  - A proprietary system is a dotted-path `EngineAuthorizer` subclass with that one method. It reads
    `mapping` and its own settings from the block (`model_extra`).
- Configuration: `_AuthorizerMappingConfig` (new) on `_EngineAuthorizerConfig(_TieredAuthorizerConfig)`
  (new), which the three engine sections subclass. New fields because the names are facts about an
  external system and cannot be derived from anything configured. `static` takes none: its policy
  is already written in its own YAML.
- Tests:
  - `AuthorizerContract` passes for each engine twice: with no mapping, and with every name remapped
    and the contract's policy loaded in the remapped names.
  - `EngineToolContract` (new, `identity/authz/testing.py`) for the engine-decided path: allowed when
    the engine says yes; refused with a reason when it says no or holds no rule; `filter_tools`
    equal to the walk; built-in tools decided by tier.
- House pattern 1 (adapters wrap the native API as-is, with no intermediate abstraction for
  consistency): `TieredAuthorizer`'s default path departs from it, deliberately. The contract
  already demands one tool behaviour from every backend, and tiers are Open Agent Kernel's own
  concept, which an engine cannot express (refinement 26). `mapping` and `mapping.tool` are the way
  back: with them an engine is asked in its native model.
- Non-goals: writing or syncing policy into an engine; a Casbin model whose request is not
  (subject, resource, action), such as one with domains, which is a dotted-path `EngineAuthorizer`;
  request context for attribute rules (time, network); chaining two authorizers.

## Component diagram

```mermaid
graph TD
    S[Surfaces: REST, pipeline, WebSocket,<br/>AG-UI, MCP, A2A, messaging, CLI] --> RA[RequestAuthenticator]
    RA --> IPF[IdentityProviderFactory<br/>oidc, cognito, entra, firebase, static, dotted]
    IPF --> P[Principal]
    P --> G[AccessGate]
    REG[AgentRegistryFactory<br/>in_memory, redis, valkey, dynamodb, dotted] --> G
    AZ[AuthorizerFactory<br/>static, casbin, openfga, cedar, authzen, dotted] --> G
    G -->|authorize_agent| AS[AgentService.ensure_agent_available]
    G -->|visible_agents| CAT[Catalog routes]
    G -->|tool_filter| RT[Runtime.run / stream]
    RT --> TG[Adapter tool gates:<br/>is_enabled, prepare_tools, before_tool_callback,<br/>before_tool_call, wrappers]
```

## Non-goals

- A token vault for refresh tokens and third-party consent, and asynchronous approval (CIBA):
  round 2. The exchange flows `entra_obo` and `id_jag` and the adapter MCP client header wiring:
  built when a deployment requires them, on the retention architecture section 3.1 ships (Q19;
  `rfc8693` moved into Phase H, Q22). The descriptor's `identity` block gains only the
  client-credential key names, which narrows the Q7 decision.
- Migrating OKF roles and the capability `agents:` scopes (`sandbox.agents`, `schedule.agents`,
  `multimodal.agents`, `agui.state.agents`, `agui.client_context.agents`) onto tool grants: a
  separate round (settled, Q8). They keep attaching tools exactly as today; the tier gate applies
  on top.
- Management routes for descriptors and grants, ownership enforcement and a `registry_admin` role:
  round 2. `owner` is catalog metadata in this change.
- An `impersonate` grant letting a service caller act as another user (settled, Q3).
- Canonical identity resolution for messaging sender ids (#243) and session or thread lookup by
  user; the recorded session owner is the hook for both.
- Absorbing thread and schedule ownership checks, or sandbox policy, into the authorizer.
- Authenticated extended A2A cards and A2A card signing.
- A `cedar` adapter (a reserved name; `casbin`, `openfga` and `authzen` ship in Phase H, Q21); no
  remote registry discovery (A2A well-known crawling, curated registries).
- Per-run filtering of the system-prompt text about tools.

## Open questions

- Q11 (settled 2026-11-05). `casbin` is the first engine after `static` (in-process, runs in CI
  with no service); `openfga`, `cedar` and `authzen` follow as named branches. Which of them ship
  in Phase H is Q21.
- Q12 (settled 2026-11-05). Refuse to start: with `authorization` configured, an agent on
  LangGraph or smolagents that has natively bound tools fails configuration validation with
  `AKConfigError`. Once-per-runner warnings remain only for a framework's hosted or built-in
  tools, which no deployment can rebind.
- Q13 (settled 2026-11-05). Any level creates a thread or a schedule; a schedule is re-checked at
  fire time and skipped when its owner has lost access.
- Q14 (settled 2026-11-05). The Firebase groups claim path defaults to `roles`, a custom-claim
  list set by the application; boolean flag claims need a dotted-path mapper (section 3).
- Q15 (settled 2026-11-05). Catalog entries hide tools above the caller's level (section 4).
- Q16 (settled 2026-11-05). Static provider credentials come only through the `secret`
  capability, never as literals in YAML; the `env` default serves the dev loop.
- Q17 (settled 2026-11-05, refined 2026-11-09). Messaging principals carry
  `provider="messaging:<platform>"` and realtime principals `provider="realtime:<gateway>"`; a
  shared-channel principal is recorded as the session's owner like any other, and the ownership
  gate admits a principal with the owner's `provider` and `namespace` when the owner carries one
  of those prefixes, so no platform list leaks into the gate. The 2026-11-05 form (no owner for
  shared sessions, the prefix exempt on either side) let any caller with agent access continue a
  platform conversation by its session id, which review found.
- Q18 (settled 2026-11-05). An `agents` entry accepts `tag:<name>`, resolved through the registry
  against `AgentDescriptor.tags`; a tag no descriptor carries matches nothing and warns once at
  validation.
- Q19 (settled 2026-11-04; reopened 2026-11-27 by Q22 for `rfc8693` only). Token exchange is
  built when a deployment requires it, not in this change; what this change delivers is the architecture that allows it: the inbound credential
  retained by `credential_ref` in a shared, encrypted `CredentialStore` and read through the
  `CredentialBroker` seam, so no token rides the queue and a later exchanger plugs in at the
  runner, lazily, without touching the surfaces, the queue or the runners. Eager exchange at the
  edge for declared audiences stays possible on the same store if ever needed.
- Q20 (settled 2026-11-05). Alignment with the omnichannel requirements (#243, "Omnichannel:
  Functional Requirements", 2026-10-26): the identity key omnichannel links on is `provider`,
  `namespace` and `subject`, so `namespace` is a Principal field set by every provider and
  adapter and is carried on `SessionOwner`; the owner key is enforcement, not the
  identity-to-sessions index, which omnichannel keeps in its own mapping store; roles never carry
  across a link; `provider:<name>` joins the subject grammar because `authenticated` includes
  unverified messaging senders. The channel a turn arrived on derives from `provider`
  (`messaging:<platform>` and `realtime:<gateway>` name it, everything else is the shared direct
  channel) and needs no further plumbing in this change.
- Q21 (settled 2026-11-27). `casbin`, `openfga` and `authzen` ship in Phase H; `cedar` stays
  reserved: one in-process engine, one relationship-based (the case `lists_resources` exists for),
  one standard protocol that reaches many decision points.
- Q22 (settled 2026-11-27; reopens Q19 for this flow only). `rfc8693` ships in Phase H: an exchange
  example needs a real exchange, and `passthrough` forwards the user's own token, which the MCP
  specification forbids and an API that checks its audience refuses.
- Q23 (settled 2026-11-27). Two phases: H is the code (the session owner record, the engines, the
  exchanger), I the examples, one branch and one PR each.
- Q24 (settled 2026-11-27). The exchange's client credential is the agent's own (descriptor
  `identity`, section 3.1), with an exchanger entry's default for an agent that declares none.
- Q25 (settled 2026-11-27). The `authzen` example runs against a published decision point: Cerbos,
  which documents the Authorization API's `/access/v1/evaluation` endpoint and took part in the
  AuthZEN interoperability round.
- Q26 (settled 2026-11-30). Engine-decided tools (`mapping.tool`, 13.5) ship in Phase H, opt-in. A
  system that holds the policy for an enterprise role model gives roles permissions per action,
  which a level on an agent cannot express.
- Q27 (settled 2026-11-30). When the engine decides tools, built-in tools keep their declared tier
  against the engine's level, since an existing policy cannot know Open Agent Kernel's own tools.
- Q28 (open, 2026-11-30). The first system to plug into. One that speaks Casbin, OpenFGA or the
  Authorization API is served by a built-in engine with a `mapping`; a proprietary one by an
  `EngineAuthorizer` subclass. It blocks nothing: 13.3's `existing-model` example runs on OpenFGA
  until a system is named, and is retargeted then.
- Settled by the 13.5 requirement (2026-11-30): the fixed names of 13.1 become defaults. The shared
  tool policy (`TieredAuthorizer`) stays the default path.
