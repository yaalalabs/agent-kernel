# Identity and Access (`ak-py/src/agentkernel/identity/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Who a request acts as (#603, spec set `docs/specs/603-identity-rbac-registry/`). Phases A to D
are in the tree: the identity contract, the providers, every surface establishing the
principal, the agent registry (`core/registry.py`, `identity/registry/`; see Runtime), and
authorization: the authorizer contract, the static backend, its factory and the
**access gate** in `identity/authz/` (the Authorization and Access gate bullets below). An
`authorization` block gates every run (`Runtime._admit`), the pre-run check
(`AgentService.ensure_agent_available`), the queue pipeline's precheck before anything is enqueued,
a scheduled occurrence at fire time, the REST catalog (iteration 19) and the MCP, A2A, AG-UI and
realtime surfaces (iteration 20, the Protocol surfaces bullet below). Phase E gates tools from the published tool filter (the Tool gates bullet below): the OpenAI,
Pydantic AI, MAF and Claude adapters since iteration 21, ADK and CrewAI since iteration 22,
LangGraph, smolagents and realtime calls since iteration 23. Phase F adds credentials (the Credentials bullet below): iteration 24 the encrypted credential store, iteration 25 retention, release, exchange and the broker, so `Principal.credential_ref` names the request's retained credential; iteration 25b the AWS adapters and per-frame renewal. Authentication is
configuration: one identity provider per deployment, named by the `identity` block, and no
handler or entry point takes a validator or authoriser argument any more (`agentkernel.auth` is
deleted).

- **`Principal`** (`core/model.py`): `subject`, `kind` (`user` | `agent` | `service`), `provider`
  (the provider's short name, or `messaging:<platform>` / `realtime:<gateway>` for the shared
  channels, `Principal.SHARED_CHANNEL_PREFIXES`), `namespace` (the scope the subject is unique
  within: an OIDC issuer, `static`, a Slack team id), `groups`, `roles`, `claims`, `actor` (the
  agent principal `Runtime` attaches: `kind="agent"`, `subject=agent.name`,
  `provider=AGENT_PRINCIPAL_PROVIDER`, that is `"agentkernel"`) and `credential_ref` (the reference of the
  request's retained credential, never the token; see Credentials).
  Frozen; `Principal.anonymous()`, `is_anonymous`, `is_shared_channel`, `with_actor(actor)`,
  `Principal.subject_of(principal)`. `SessionOwner` (`subject`, `provider`, `namespace`) is the
  principal a session was first used by. Every `BaseChatRequest` carries `principal`, set by the
  surface that authenticated it and overwritten when a client sends one.
- **Where it is read**: `session.get_principal()` (published for the run), `session.get_owner()`,
  `ToolContext.get().principal` in tools and `Session.get_principal()` in hooks; the Session
  section's Identity publication bullet covers the `ak.`-prefixed reserved keys that make it
  unforgeable.
- **`IdentityProvider`** (`identity/provider/base.py`): the ABC a backend implements. `name` (a
  class attribute: the factory's short name and `Principal.provider`), `async
  authenticate(credential, context=None) -> Principal` (raise `AuthenticationError`,
  `identity/errors.py`, to refuse: the reason goes to the log and the client sees only
  `public_detail`, `Unauthorized` unless the credential's shape itself is wrong),
  `security_scheme() -> (name, settings)` (`bearer` with no settings unless a provider says
  otherwise; `openIdConnect` with the discovery URL for the OIDC family) and `async close()`.
  Providers never write `roles` (the role mapper is the one producer; `static` alone sets the
  roles an operator listed, which a mapper replaces) and read no configuration in their methods:
  the factory hands every setting to the constructor, which raises `AKConfigError` on an unusable
  one. `RequestContext`
  (`path`, `http_method`, `headers`) says where the credential was presented.
  `ClaimPath.read(payload, path)` tries the whole path as one claim name first (Auth0
  namespaces custom claims as URLs, which contain dots but are single keys) and only then walks
  dotted segments (`realm_access.roles`).
- **Built-ins and the factory** (`identity/provider/factory.py`, `IdentityProviderFactory`): the
  `core/util/factory.py` shape. `create(identity_config)` resolves `identity.provider.type` by
  `if/elif`: `oidc`, `cognito`, `entra`, `firebase` (each behind `require_extra("auth", ...)`;
  the `auth` extra is PyJWT, cryptography and httpx), `static` (no extra), else a dotted path to
  an `IdentityProvider` subclass that receives the whole `identity.provider` block
  (`resolve_dotted`; `_IdentityProviderConfig` is `extra="allow"`, so the class reads settings of
  its own, such as a `keys_table`, from `config.model_extra`), else `AKConfigError`; with an
  `identity.role_mapper` block the provider is
  wrapped in a `MappedIdentityProvider`. `get()` is the process-wide, lock-guarded instance built
  on first use, and `None` without an `identity` block: that `None` is the enabled-check every
  surface reads. `reset()` for tests.
- **`StaticIdentityProvider`** (`static.py`): the development, test and CLI provider. Each key of
  `identity.provider.static.principals` names a secret resolved through the secret capability
  (`SecretManager`, environment layer first) at construction, so a credential value is never in
  YAML; an empty `principals` map (a typo such as `static: {principal: ...}` leaves it empty), a
  missing secret, a malformed key or two keys resolving to one value is an `AKConfigError` at
  startup. `authenticate` compares the presented credential against every
  entry in constant time (`hmac.compare_digest`, no early exit) and yields the entry's principal
  in the `static` namespace.
- **The OIDC family** (`oidc.py`, `cognito.py`, `entra.py`, `firebase.py`): one validation path.
  `OIDCIdentityProvider` decodes a bearer JWT with PyJWT against the issuer's JWK set, checking
  the signature, `iss`, `aud` (`_verifies_audience`), `exp`/`nbf` within `leeway`,
  `required_claims` and the subject claim, then reads the principal through the claim paths
  (`claims.subject`, `claims.groups`; a string group is one group, a missing claim none) with
  `namespace` the validated issuer; every claim but the subject stays in `claims`, the groups claim
  included, so `role_mapper.pass_through` can lift it. `algorithms` is checked at construction
  (`_check_algorithms`): an empty list, `none`, a name PyJWT does not know and any `HS*` entry are
  `AKConfigError`.
  `JWKSCache` fetches discovery (`<issuer>/.well-known/openid-configuration`, skipped when
  `jwks_uri` is given) and the key set, and is loop-agnostic, because one provider serves every
  caller in the process and a sync host (Azure's thread-pooled functions) runs each call on a
  fresh loop: a cached key is selected with no lock (the key dict is swapped whole); a load runs
  on a worker thread (`asyncio.to_thread`) through a short-lived `httpx.Client` with an injectable
  transport (tests hand in `httpx.MockTransport`), serialized by a `threading.Lock`, and a caller
  that waited re-checks a load generation instead of fetching again. A failed first load is
  retried only after `failure_cooldown` (5 s), an unknown `kid` forces at most one refresh per
  `refresh_cooldown` (30 s), a failed refresh keeps the previous keys, and any fetch failure is an
  `AuthenticationError` (401), never a 500. The subclasses
  derive the issuer from their sub-block and add one check each (`_check`, `_groups`): Cognito
  (`region`, `user_pool_id`, `token_use`, a `Literal["access", "id"]` in config that the
  constructor checks too; an access token is checked on `client_id` instead of `aud`), Entra
  (`tenant_id`: v2.0 tokens only, issuer `https://login.microsoftonline.com/<tenant>/v2.0`, `tid`
  must match; a groups overage marker naming the configured groups claim in `_claim_names` yields
  no groups with one warning, so `claims.groups: roles` for app roles is unaffected), Firebase
  (`project_id`: Google's issuer and key set). Auth0, Keycloak and Okta are
  `oidc` configurations, not subclasses: a new OIDC issuer is a configuration before it is a class
  (`ak-dev-new-identity-provider`).
- **Roles** (`roles.py`): `RoleMapper.map(principal) -> list[str]` is the one producer of
  `Principal.roles`. `MappingRoleMapper` (`type: mapping`) looks up `principal.groups` in
  `mapping`, plus the string or list values of the claim paths listed in `role_mapper.claims`
  (default `[]`), and appends a `pass_through` claim path verbatim. Only groups by default: a user
  sets many of their own claims (a display name, a sign-up username, an email), and matching
  every claim value would let one of them grant a role. Boolean flags and nested claim objects are not
  mapped (bring a `RoleMapper` by dotted path, which receives the whole `identity.role_mapper`
  block through `RoleMapperFactory`; `_RoleMapperConfig` is `extra="allow"`, so its own settings
  arrive in `config.model_extra`). `MappedIdentityProvider` wraps any provider and replaces, never
  merges, the roles it set. Nothing enforces roles yet (authorization is a later phase).
- **`RequestAuthenticator`** (`request.py`): the one place a surface turns a credential into the
  request's principal, so header parsing, the anonymous rules and the 401 details exist once.
  `from_config()` builds it over `IdentityProviderFactory.get()`. `authenticate_bearer(header,
  context)`: no header, or no provider, is `Principal.anonymous()` without parsing the header; a
  header that is not `Bearer <token>` raises `AuthenticationError` with public detail
  `Invalid authorization header`; otherwise
  `authenticate_token(token, context)`, which is anonymous when there is no provider or no token
  and the provider's answer otherwise. `dependency()` is the FastAPI dependency
  `RESTAPI.build_app` puts on every router (`_get_router_dependencies`, `api/http.py`; `/health`
  stays outside, and so does the router of a handler declaring `authenticates_itself`:
  `WebhookRESTRequestHandler`, because a platform token such as Teams' arrives in `Authorization`
  and the adapter's `verify` is the delivery's check; `PipelineWebSocketHandler`, whose handshake
  authenticates its own `?token=`; and `PushEndpointHandler`, which checks the shared push token, so
  a single-process websocket mode co-hosts `/ws` and `/internal/push` without the HTTP dependency). It
  takes Starlette's `HTTPConnection`, so it serves WebSocket routes on a guarded router too: it sets
  `connection.state.principal` and a request-scoped contextvar read back by `current()` (the A2A
  executor's fallback), and answers an `AuthenticationError` with the public detail only, logging
  the reason with the path: over HTTP a 401 carrying `WWW-Authenticate: Bearer`
  (`BEARER_CHALLENGE`, RFC 6750 section 3), on a WebSocket a `WebSocketException` closing with 1008
  (`WS_POLICY_VIOLATION`). FastAPI is imported inside
  `dependency()`: the Lambda authorizer and the WebSocket connection handler authenticate through
  this class too and their packages carry no FastAPI. Authenticating keeps nothing; with
  `identity.credentials` the dependency then retains the credential of an HTTP request that can start a
  run (`CredentialManager.retain`, the constructor's `credentials` argument, which `from_config` fills
  with `CredentialManager.get()`), so `state.principal` carries a `credential_ref`. It retains nothing
  for `READ_ONLY_METHODS` (`GET`, `HEAD`, `OPTIONS`: a listing or a poll, which no run would release)
  and nothing on a WebSocket handshake (a run's reference would die with the first frame's run).
  `from_config(retains=False)` builds no manager, for a surface that never starts a run (the Lambda
  authorizer). `bearer_token(header)` is the one bearer parser (public, never raises), which the Lambda
  REST router uses too, and `authorization_header(headers)` the one rule for finding the header in an
  event that keeps the client's name case (the authorizer and the router; two names that disagree are
  None, so the authorizer denies). `release(principal)` deletes it through the manager, off the loop.
- **Which routes refuse the anonymous principal** is the handlers' decision, not the
  authenticator's. `AuthorisedRESTRequestHandler` (`api/handler.py`) reads
  `request.state.principal` back in `_resolve_user` and answers 401 `Authentication required`
  (with `WWW-Authenticate: Bearer`) to the anonymous principal, and refuses to construct without an
  `identity` block (`AKConfigError`):
  it is the base of `ThreadRESTRequestHandler`, `ScheduleRESTRequestHandler` and
  `AGUIRequestHandler`, and `AgentThreadRequestHandler` and `ThreadRequestHandler` apply the same
  rule in their own `__init__`. The chat routes run an anonymous caller as the anonymous
  principal. A `user_id` in a request body is a 400 (`user_id is not a request field; the acting
  user comes from the credential`).
- **The other surfaces**: WebSocket handshakes (`pipeline/ws/handler.py`, the ECS
  `ECSWebSocketSystemRequestHandler`, the Lambda `WebsocketConnectionHandler`) authenticate the
  `?token=` query parameter through `authenticate_token`, key the connection by the principal's
  subject and keep the whole principal for the frames that follow; a WebSocket mode without an
  `identity` block is an `AKConfigError`. The pipeline gateway accepts the socket and then closes it
  with 1008 (`Authentication token is required` / `Authentication failed`); the ECS and Lambda
  `$connect` handlers answer HTTP 401 with the same reasons. MCP (`api/mcp/auth.py`): `AKMCPAuthProvider.from_config()`
  hands FastMCP an `AKTokenVerifier` whose `AKAccessToken` carries the principal, so FastMCP's own
  HTTP layer answers 401 to a missing or refused token and the executor reads the principal off
  the access token onto the queued body; without an `identity` block `auth` is `None` and MCP
  stays open. For a provider whose `security_scheme()` is `openIdConnect` the verifier is wrapped
  in a `RemoteAuthProvider` built from `mcp.url` (the public MCP URL, default
  `http://localhost:8000/mcp`, never the bind address): the 401's `resource_metadata` points at
  `<origin>/.well-known/oauth-protected-resource/mcp/`, and `RESTAPI.build_app` mounts that RFC 9728
  route at the app root (`auth.get_well_known_routes(mcp_path="/")`; inside the `/mcp` mount no
  client would look it up), naming `<mcp.url>/` as the resource and the issuer as the authorization
  server. A2A (`api/a2a/handler.py`): the routers are included by `RESTAPI`, so the dependency
  has already run; `AKCallContextBuilder` copies `request.state.principal` into the SDK call
  context's state and the executor reads it from there, then `RequestAuthenticator.current()`,
  then anonymous. The CLI (`cli/cli.py`) authenticates `--token` (or `AK_CLI_TOKEN`) once at start
  and the principal rides every prompt; a refused token exits, a token without an `identity`
  block is ignored with a warning. Messaging and realtime principals are built at the edge by
  `IntegrationProducer` (see Messaging Integrations); the sandbox's default
  `AgentPrincipalResolver` runs an authenticated run as the user under a `user`-mode profile, while
  an anonymous or shared-channel (`messaging:` / `realtime:`) run stays in agent mode (see Sandbox).
- **Deployment adapters** (`deployment/`): `APIGatewayAuthorizer(bypass=None).handle` (AWS
  Lambda, `serverless/akauthorizer.py`) finds the `Authorization` header whatever its case (REST
  v1 events keep the client's casing), logs only the method, path, effect and `principalId` (never
  the event, the token or the policy context; a validation failure names the field locations
  only), authenticates the bearer header and answers an Allow
  policy whose `principalId` is the subject and whose `context.principal` is the principal as
  JSON; an `AuthenticationError` (a refused, expired or malformed token) raises
  `Exception("Unauthorized")`, which API Gateway answers with 401 so an OAuth client refreshes,
  and anything else it cannot evaluate (no header, a malformed event, an unexpected failure) is a
  Deny (403); a webhook bypass (`WebhookRouteMatcher.for_integrations("slack")`) lets a
  platform route through by method and path with `principalId` `integration:<name>`; no
  `identity` block is an `AKConfigError`. The REST Lambda router rebuilds the principal onto the
  body (`DefaultEndpointsHandler.principal_from_event`) and `Lambda.principal(event)` gives a
  `Lambda.register` route the same. `WebsocketConnectionHandler.handler` is the `$connect` /
  `$disconnect` entry point; in WebSocket mode `WSLambdaRouter` injects the connection's principal
  into `requestContext.authorizer.principal` before calling a custom `Lambda.register` route, so
  `Lambda.principal(event)` works there too; the wrapper resolves only that principal
  (`LambdaWSHandler._connection_principal`) and hands the frame over unparsed, since a custom
  frame is not a chat request (the ECS and gateway custom routes behave the same). `AWSWebsocketAPI.run()` refuses to start without an
  `identity` block and `AWSWebsocketAPI` custom routes receive `{"message", "principal"}` (a
  `Principal` model: a route returning it must dump it to JSON). `AzureFunctions.handler`
  authenticates the header before parsing the body (a 401 JSON body on refusal) and passes and
  logs only the URL path, never the query string (`?code=` carries the function key). The GCP
  `GCPAuthorizer` is deleted: the GCP examples authenticate at the API Gateway.
  Sync handlers reach the async authenticator through `run_async_sync`
  (`core/util/async_bridge.py`).
- **Authorization** (`identity/authz/`, #603 phase D).
  `Authorizer` (`base.py`) is the ABC: `async agent_level(principal, agent_id) -> AccessLevel |
  None` and `async check_tool(principal, agent_id, tool) -> Decision` (`allowed`, `reason`) are
  abstract; `filter_tools` and `visible_agents` default to asking those per tool and per candidate,
  and `capabilities` (`AuthorizerCapabilities.lists_resources`) says a backend lists agents
  natively (no built-in does). `check_tools(principal, agent_id, tools, level=None) -> dict[str,
  Decision]` decides every tool of a list with its reason, which is what a run's tool filter is
  built from; its default is `filter_tools` and then `check_tool` for the reason of each tool left
  out, and a backend that decides tools from the level overrides it to use the `level` it is
  handed. `TieredAuthorizer` and `EngineAuthorizer` take that one-call path only while
  `check_tools` is the most derived of the three (`_decides_lists()` reads the class's order of
  resolution): a subclass that overrides `check_tool` or `filter_tools` alone is asked through the
  base composition, so its override decides a run's tools. An authorizer decides from the
  principal it is handed and stores nothing about it.
  Three pieces every built-in backend shares (spec 10.2): `TieredAuthorizer` (`tiered.py`)
  implements `check_tool`, `filter_tools`, `check_tools` (one level for the whole list, the
  caller's when it holds one) and the tool half of `validate` from the section's
  `tools` policy applied to the level its subclass's `agent_level` answers, so an engine decides
  levels only (an engine cannot express the tier defaults); `AgentTags` (`tags.py`) reads an
  agent's tags for a `tag:` grant; `SubjectMatcher` (`subjects.py`, re-exported from `static.py`)
  is the subject grammar, and `SubjectMatcher.forms(principal)` lists exactly the forms that
  match a principal, which an engine is asked about. The section's config model subclasses
  `_TieredAuthorizerConfig` (`tools`).
  `EngineAuthorizer(TieredAuthorizer)` (`engine.py`, spec 10.2a) is what the policy engines share
  and what a policy system of an application's own subclasses by dotted path: a subclass sets
  `name` and answers one question, `_allowed(EngineQuestion)` (may any of these `subjects` do
  this `action` on this `resource`; the question carries the `principal` too, for attributes),
  with `_allowed_many` for a batch API. The names are the section's `mapping`
  (`AuthorizerMapping`, `mapping.py`, from `_AuthorizerMappingConfig` on
  `_EngineAuthorizerConfig(_TieredAuthorizerConfig)`): a template per subject form, for an agent
  and for a tag, a name per level, each with a fixed set of placeholders checked at construction
  and rendered in one pass with no `str.format`. The defaults are OAK's own names; null leaves a
  form, the tags or a level out. `agent_level` and `visible_agents` are one batch each (every
  mapped level over the agent and its tags, the highest yes). Tools stay `TieredAuthorizer`'s
  unless the mapping has a `tool` block: then the level is asked first, a system tool keeps its
  declared tier and any other tool is one question to the engine (`tools` beside `mapping.tool`
  is an `AKConfigError`, raised by `_AuthorizationConfig` so it names the section). An engine that
  takes a name apart requires a type and an id (`require_typed`), and reads a name that takes no
  placeholder with `AuthorizerMapping.literal(setting)` to check it when built. Only an answer that is `True` approves, and an engine that cannot
  answer raises `AuthorizerError` (`identity/errors.py`), which names the engine and the kind of
  failure and never carries the engine's own exception; the gate does not catch it.
  `CasbinAuthorizer(EngineAuthorizer)` (`casbin.py`, spec 10.3, the `casbin` extra) is the first
  engine: `authorization.casbin` names a `policy` file and optionally a `model`
  (`_CasbinAuthorizerConfig`), read once into a `casbin.SyncedEnforcer` at construction. The
  packaged model (`casbin_model.conf`, shipped in the wheel) takes `p, <subject>, <resource>,
  <action>` rules and `g` rules that give one subject what another holds; it orders no levels,
  since the highest yes is the level. The one question is `enforce(subject, resource, action)`
  per subject until one is allowed, run for a whole batch in one `asyncio.to_thread` hop because
  Casbin scans its policy on every call. Construction refuses, naming the setting, what Casbin
  would drop or only report when asked: a line of an unknown rule type, a policy or grouping rule
  of the wrong length, and (by one probe question) a request of another shape or a matcher that does not
  evaluate.
  `OpenFGAAuthorizer(EngineAuthorizer)` (`openfga.py`, spec 10.4, the `openfga` extra) asks an
  OpenFGA store through the SDK's synchronous client, on a worker thread: `authorization.openfga`
  names `api_url` and `store_id`, and optionally `authorization_model_id`, `api_token_key` (a
  secret name), `timeout` and `membership_relation` (`_OpenFGAAuthorizerConfig`). The questions of
  one decision are one batch check, each matched to its answer by correlation id. The caller's
  user is the user of each check and everything else it is travels as contextual tuples (`user`,
  `member`, `group:<name>`), never written to the store, at most the 100 a request carries. A
  caller with no user (anonymous, a messaging sender) is asked as a reserved placeholder user of
  the same type (`<type>:%no-user`), which a public tuple still reaches. An id is percent-encoded
  where OpenFGA cannot take it (`OpenFGAAuthorizer.encode`: `%`, `:`, `#`, `*`, whitespace,
  control characters), so a store names `provider:messaging:slack` as
  `provider:messaging%3Aslack`. Its mapping model (`_OpenFGAMappingConfig`, set as
  `MAPPING_MODEL`) changes two defaults: `everyone` is null and `authenticated` is
  `access:authenticated`. A check OpenFGA will not evaluate (a type or relation its model lacks)
  is an `AuthorizerError`, never a no, and the error carries the HTTP status and OpenFGA's code
  but none of its text. A listing is the base class's batch of checks, not `list_objects`, which
  stops at a server-side maximum without saying so. A request is made once
  (`RetryParams(max_retry=0)`, and `retries = 0` on the configuration so urllib3 does not try a
  connection again): the SDK's own retries wait out a `Retry-After` on the worker thread, far past
  `timeout`. `timeout` bounds a request; the SDK splits a decision into 50-check requests, ten at a
  time. Construction refuses an `api_url` that carries credentials, a mapped
  level or fixed tool action OpenFGA could not hold as a relation, and an empty token secret. The
  reference model ships as `openfga_model.fga` and `openfga_model.json`.
  `AuthZENAuthorizer` (`authzen.py`, the `auth` extra for `httpx`) asks a policy decision point over
  the OpenID Authorization API 1.0, whatever its product (`authorization.authzen.pdp_url`, the API's
  default paths under it). A question is an access evaluation and the questions of one decision one
  batch (`/access/v1/evaluations`), sent in requests of `batch_size` (50) since a decision point
  limits a request in its own way; one that answers the batch with 404, 405 or 501 is asked one
  evaluation at a time from then on. The subject is the caller's user (the type and id of the `user`
  template), and what else the caller is travels as the subject's properties under the names
  `subject_properties` gives (`subjects`, every name it goes by; `groups`; `roles`; `provider`;
  `namespace`; `anonymous`; null leaves one out, and Cerbos reads roles from `cerbos.roles`). A
  caller with no user is asked as the same reserved placeholder (`<type>:%no-user`) and its own
  subject is never sent. Only a 200 with a boolean `decision` is an answer; anything else is an
  `AuthorizerError` with the status and none of the body. One synchronous `httpx.Client` is kept
  and asked on a worker thread; the decision point's metadata and a decision's `context` are not
  read.
  `ServiceHttp` (`identity/http.py`) is what the components that send a credential to a service
  share: `no_cookies()`, the jar a kept client is built with so nothing one answer set travels with
  the next caller's request (`authzen`, `rfc8693`), `quoted(address)`, which an address error repeats
  the address through and which leaves out one with an `@` in it, and `is_plain_to_another_host(address)`, on which
  `authzen`, `rfc8693` and `openfga` (when it sends a token) warn at construction about plain `http`
  to a host other than this machine. A warning and not a refusal: a mesh or a tunnel may encrypt
  the hop.
  `StaticAuthorizer(TieredAuthorizer)` (`static.py`) evaluates the policy in its own section of the block,
  `authorization.static` (`grants` and `tools`; the shape `identity.provider.static` has, so a
  later engine adds a sibling section and no key of the block belongs to one backend). A grant is
  `subjects`, `agents`, `level`, applying to every pair it names (`GrantTable`, which raises
  `AKConfigError` naming `authorization.static.grants[<index>]` for an entry it cannot use); the level held is the
  highest over the matching grants, and there are no negative grants. `SubjectMatcher` is the
  subject grammar: `*`, `authenticated`, `user:<subject>` (never a `messaging:` / `realtime:`
  sender, never the anonymous principal), `group:<name>`, `role:<name>`, `provider:<name>` (a
  name ending in `:` matches by prefix). An agent entry is an id, `*`, or `tag:<name>`, resolved
  **when the question is asked** and only for a principal one of whose grants selects by tag.
  An agent the process hosts answers with the tags of its own descriptor (the
  `hosted_descriptor` lookup), so no run reads the registry for a tag: over a shared registry
  the listing is a blocking store read, and the gate's synchronous form holds the event loop
  for its answer on the direct chat path. Only an agent hosted elsewhere is looked up in the
  registry's listing, at most once per question or listing and through `asyncio.to_thread`
  (`AgentTags`). Tools (`TieredAuthorizer`): `ToolPolicyTable`, built with the section it names in its errors,
  holds one policy per agent (`tiers`, `allow`, `deny`; a second policy for an agent is an
  `AKConfigError`); a tool is offered when it is not denied, is in the allow-list when there is
  one, and its tier is at or below the level; the tier is the policy's entry, else the tier the
  `SystemTool` of that name on that agent declares, else `read`. The deny list and the allow-list
  are decided before the level, so their reason is the same whoever asks. The static backend's
  constructor takes its lookups and reads no configuration: `descriptor_lookup` (every descriptor
  the registry knows), `hosted_descriptor` (agent id to the descriptor of an agent hosted here,
  else None) and `system_tiers` (agent id to tool name to tier).
  `StaticAuthorizer.from_config(block, descriptor_lookup=None, system_tiers=None,
  roles_mapped=None, hosted_descriptor=None)` reads the `static` section and supplies each lookup
  that is omitted: the current runtime's registry (resolved when asked, so it follows a
  context-managed runtime), its hosted agents for `hosted_descriptor` and its listing for
  `descriptor_lookup`, and `SystemToolFactory.get_all(agent_id)` for the declared tiers. The two
  registry lookups default together: a caller that hands in its own `descriptor_lookup` and no
  `hosted_descriptor` is answered from that lookup alone. `AuthorizerFactory` (`factory.py`)
  is the `core/util/factory.py` shape and builds **every backend from the block alone**:
  `create(authorization_config)` resolves `static`, `casbin`, `openfga` and `authzen` (the last
  three behind `require_extra`) through their `from_config`, refuses the reserved engine name
  (`cedar`: "not shipped yet; use a dotted path"),
  and hands a dotted-path `Authorizer` subclass the whole block (its own settings in
  `model_extra`). A new built-in backend follows the static one: a section named after it on
  `_AuthorizationConfig`, a `from_config` that reads it and finds whatever else it needs itself,
  and no backend-specific parameter on the factory (`ak-dev-new-authorizer` walks through it).
  `get()` is the process-wide, lock-guarded
  instance, `None` without the block; `reset()` for tests. The config models refuse a key they do
  not take (`_GrantConfig`, `_ToolPolicyConfig` and `_StaticAuthorizerConfig` always,
  `_AuthorizationConfig` unless the type is a dotted path), because a misspelt `deny` or `tools`
  would leave a tool more reachable than the configuration reads; and the static type is refused
  without its section (`authorization.type static requires the authorization.static block`), the
  identity provider block's rule, while an empty section is a policy with no grants (every agent
  denied, one warning). `Authorizer.validate(agents, descriptors=None) -> list[str]` is the hook
  the gate calls as agents load, a no-op by default: a backend that holds its policy raises
  `AKConfigError` for what cannot work for a hosted agent and returns findings worth a warning.
  The static backend refuses a tool policy naming a tool its agent does not report
  (`get_tool_names()`, which includes attached system tools), and finds a `role:` subject while no
  role mapper is configured (a third lookup, `roles_mapped`, filled from the `identity` block by
  `from_config`) and, when handed every descriptor, a grant naming an agent id or a `tag:` none
  carries. An authorizer may be awaited on more than one event loop (the gate's synchronous forms),
  so a backend does not bind a connection to the first.
- **Access gate** (`identity/authz/gate.py`, #603 iteration 18): `AccessGate` is the one consumer
  of the registry and the authorizer. `AccessGate.get()` is the enabled-check (`None` without the
  block; one lock-guarded instance over `AuthorizerFactory.get()`, rebuilt when that is; `reset()`
  for tests); `core` reaches it only through `Runtime.access_gate()`, which reads the
  configuration first, and everything outside `core` may import it directly. Questions:
  `authorize_agent(principal, agent_id, descriptor=None) -> AccessLevel` (`AgentNotFoundError` for
  an agent the registry does not know or the principal may not see, one text for both;
  `PermissionError` for one it sees and holds no level on; hand over the descriptor when you hold
  it, otherwise the hosted agent's own answers and only an agent hosted elsewhere reads the store);
  `visible(principal, descriptor)` and `visible_agents(principal, descriptors=None)` (a level, or
  `public`, or `internal` when signed in; visibility never confers a level; one authorizer listing
  for the whole registry, or among the candidates a surface that serves a fixed set hands in, in
  which case the registry is not read); `tool_filter(principal, agent, level=None) -> ToolFilter` (allowed names over
  `agent.get_tool_names()`, a reason per denied tool, the level; no level, no filter);
  `authorize_session(principal, session)` (no owner: open; a direct-channel owner: namespace and
  subject; a `messaging:` / `realtime:` owner: provider and namespace alone);
  `validate_configuration(agents, *, registry_wide=True)` (an agent reporting
  `ungated_tool_names()` is an `AKConfigError`, then `Authorizer.validate`, whose findings are
  logged once each; `Module.load` calls it with `registry_wide=False` and rolls the load back on
  an error, since a module loaded later has not registered yet; the registry-wide call is
  `RESTRequestHandler._validate_access()`, the first statement of the routers that run agents (the
  three that serve the chat and catalog routes, and AG-UI's), so a handler that builds a router of
  its own calls it too);
  `narrow(principal, descriptors) -> list[AgentDescriptor]` (iteration 19: each descriptor as the
  principal is shown it, `tools` kept to what `filter_tools` allows of the tools the descriptor
  records and `skills` following, a skill that names no tool staying; what any listing of agents
  publishes goes through it, after `visible_agents` and after the page is cut). The questions that
  reach the
  authorizer have `_async` forms, which coroutines await (`Runtime`); the plain forms are for
  synchronous callers and, called from inside a coroutine (`AgentHandler.initialize` under
  `ChatService.execute`), run the question on a thread of their own. A new surface asks the gate
  before it commits anything and maps `PermissionError` to 403 and `AgentNotFoundError` to 404;
  it never asks the authorizer directly.
- **Tool gates** (phase E, iterations 21 to 23; spec section 9 and refinements 20 to 22). Shape is consistent,
  behaviour is not: each adapter applies the run's filter through `ToolGate` at list time where its
  framework has a hook and at call time through a hook, AK's check first and the application's own
  hook, guardrail, middleware or capability kept behind it. A refused call is answered with the
  reason as the tool's result, never with an exception into the framework. A call approved while
  its run was paused is decided again by the filter of the resume.
  **OpenAI** (`OpenAIToolGate`): `is_enabled` becomes the gate AND the application's value, and an
  `ak_tool_gate` input guardrail goes first on every `FunctionTool`. Installed at wrap and in
  `attach_tool`, and only when the block is configured (`Runtime.access_gate()`), so no native
  object changes without it. A run keeps the filter of the agent it started with, so
  `reachable(root)` walks the agents it hands off to (`handoffs`, `handoff(agent)` through its
  `_agent_ref`) and uses as tools (`_agent_instance`): their tools are declared under the first
  agent and gated. `ungated_tool_names()` names an `mcp_servers` entry and a handoff that does not
  hold its agent, and a tool the SDK runs in this process without asking the gate (a local
  `ShellTool`, `LocalShellTool`, `ApplyPatchTool`, `ComputerTool`, `CustomTool`), which the access
  gate refuses at load. `OpenAIToolGate.provider_run(tool)` is what the provider runs (`HOSTED_TOOLS`,
  and a `ShellTool` whose environment is in `HOSTED_ENVIRONMENTS`): declared and not gated. Both are
  allowlists, so a type or environment a later SDK adds is ungated until classified, and
  `test_every_tool_type_the_sdk_defines_is_classified` fails on that upgrade. `tool_name(tool)` falls
  back to the type's name for a tool with no `name`.
  **Pydantic AI** (`AKToolGateCapability`): a per-run capability added by `PydanticAIRunner._gated`
  at all four native calls, ahead of the run options' `capabilities`; `prepare_tools` drops what
  the filter refuses and `wrap_tool_execute` returns the reason without running the handler.
  `_served_tools` reports each tool under the name its toolset serves it by (`<prefix>_<name>`,
  a renamed name). `_deferred_results` hands an approval of a tool denied by the resume to the
  SDK as `ToolDenied(reason)`. A toolset listed only inside a run is left out of a gated run.
  **MAF** (`AKToolGateMiddleware`, `AKToolOfferMiddleware`): both put first on the native agent's
  `middleware` by `MAFAgent._gate_tools` at wrap time, under the block only, so the application's
  own agent middleware never sees a refused call. The function middleware sets `context.result` to
  the reason and returns without `call_next()`; the chat middleware hands each model request a copy
  of the options without the refused tools (a denied `approval_mode="always_require"` tool would
  otherwise pause before any function middleware runs). The function loop keeps the full list, so a
  stray call to a hidden tool still gets the reason. `_prepare_session` adds no middleware.
  **Claude**: in `_native_options(..., session=)` a refused `mcp__ak__<name>` leaves
  `allowed_tools` (the application's own entry included), joins `disallowed_tools` once, and the
  one `PreToolUse` hook denies it with the reason ahead of its approval and resume branches. Only
  the tools the adapter serves are gated.
  **Three rules every gate follows.** (1) What a run can reach is declared under the agent it
  started with, because the run's filter is that agent's: handoff targets and agents used as
  tools (OpenAI), sub-agents, workflow nodes and agent tools (ADK), the coworkers of a delegating
  agent (CrewAI). (2) A framework's own control-flow tools are not gated: no agent declares
  them, and refusing them would stop a run from moving (ADK's `TransferToAgentTool` and
  `SetModelResponseTool` and, where the SDK has it, `FinishTaskTool`, CrewAI's `BaseAgentTool` delegation tools; an OpenAI handoff is not a
  function tool at all). (3) A gate that changes a native object or a process-wide list is put
  in place only when an `authorization` block is configured (`Runtime.access_gate()`).
  **ADK** (`GoogleADKToolGate`): `before_tool` is a `before_tool_callback` put first on every
  `LlmAgent` that `agents(root)` reaches (the walk `get_tool_names` shares: agents used as tools,
  the nodes of a workflow and of one nested in it, each level of `sub_agents`; a workflow keeps
  copies of its agents, so inspect `agents(workflow)`, not the objects handed to it). It returns
  `{"error": reason}`, which ADK gives the model as the call's result. The run is found through
  `tool_context.state["ak_tool_context"]`, which an `AgentTool`'s nested run inherits; no id
  means no run of ours (not gated), an id that cannot be fetched refuses the call. A bare
  callable is declared under the name of the `FunctionTool` ADK wraps it in. ADK's live flow
  calls the same callbacks.
  **CrewAI** (`CrewAIToolGate`): two hooks in CrewAI's process-wide lists, registered once from
  `CrewAIModule.load`. `before_tool_call` returns `False` to block; `after_tool_call` returns the
  reason, which replaces CrewAI's own blocked-by-hook line because CrewAI runs after hooks for a
  blocked call. A hook gets the sanitized name a tool is served under (`sanitize_tool_name`), so
  the call is decided by the declared name of the tool on the context (`context.tool.name`), and only
  without one matched to the declared name that sanitizes to it (more than one: refused as
  ambiguous). The before hook is inserted first in CrewAI's global list, the after hook appended
  last. The hooks never raise: CrewAI lets a call through when a hook fails, so a failure refuses
  the call.
  **LangGraph** (`LangGraphToolGate`): a compiled graph cannot be changed, so the gate is inside
  the tools `LangGraphToolBuilder.bind` makes: each function is wrapped (`functools.wraps`, so the
  schema is unchanged) and the tool marked `metadata={"ak_gated": True}`; the wrapper returns the
  reason. `tool_nodes(graph)` covers compiled subgraphs (`get_subgraphs(recurse=True)`), for
  `get_tool_names` and for `ungated_tool_names`, which names every unmarked tool instance in every
  node (a native tool sharing a bound tool's name is still named); under the block
  such an agent does not load (Q12). An interrupted tool runs again on resume, so it is asked again.
  **smolagents** (`SmolagentsToolGate`): `forward` wrapped on each tool instance (marked
  `__ak_gated__`) under the block, at wrap and in `attach_tool`; managed agents are walked
  (`agents`), `final_answer` and managed-agent calls left alone; a code agent whose
  `python_executor` is not a `LocalPythonExecutor` is not wrapped and is ungated as a whole. The
  local executor runs the model's code on a `timeout` worker thread that drops context variables,
  so `carry_the_run_into_code()` replaces `local_python_executor.timeout`, once for the process and
  under the block, with one that runs the code in a copy of the caller's context.
  **Realtime**: no pool-side check. `RealtimeConnection.publish_principal` publishes the room's
  filter (`_room_tool_filter`: the intersection of every participant who has spoken, the lowest
  level, no tool while one holds no level; a participant the authorizer raises for is kept in
  `_unanswered` with a `tool gate failed: <type>` reason, the room is offered nothing while any is
  unanswered, whoever speaks, and that participant's next input asks again once
  `RETRY_PAUSE_SECONDS` (1 s) have passed, since every audio chunk is an input), and the gates on the
  native agents act on it (ADK's live
  flow calls `before_tool_callback`; OpenAI's realtime session asks `is_enabled` per call and answers
  a denied tool `Tool <name> not found`). **Provider-run tools**: `Agent.provider_tool_names()`
  (OpenAI hosted tools, ADK tools with no function declaration, Claude Code built-ins and
  other MCP servers) is logged once per agent by `validate_configuration`, never refused.
- **Protocol surfaces** (iteration 20). Each answers for the caller in its own protocol's terms,
  and a hidden agent is never told apart from one the surface does not serve.
  **MCP** (`api/mcp/akmcp.py`): every agent tool is registered with
  `auth=MCP._visible_to_the_caller(descriptor)`, an `async` FastMCP `AuthCheck` that reads the
  request's token and asks `gate.visible_async` at each request; FastMCP leaves a tool whose
  check fails out of `tools/list` and answers a call to it `Unknown tool`. A reply with a
  refusal status (`Executor.REFUSED_STATUSES`, 403 and 404, from the precheck or the runner) is
  `ToolError("Agent not available")`.
  **A2A** (`api/a2a/`): `A2A._descriptors` keeps the descriptor each card was mounted with and
  everything is decided from it, with no registry read per request. The cards and their
  descriptors are one record: `A2A.reset()` (for tests) drops them together with the executors
  and the client, and a fixture never clears one of them alone. `get_cards(principal)` and
  `card_for(principal, name)` are the caller's catalog and card (`gate.visible_agents` among
  the mounted descriptors, then `gate.narrow`; a narrowed card is a copy without the skills the
  caller is not offered). The card route is the SDK's with a `card_modifier`, so the SDK's own
  `ETag` is over the card as served; the wrapper adds the bare 404 for a hidden agent and
  `Vary: Authorization`. Each protocol route carries `_usable_by_the_caller(agent)`, a
  dependency that asks `authorize_agent_async` before the SDK runs: 404 with the body of an
  unmounted path, or 403 (the a2a-sdk has no permission error, so the executor could not
  answer it). A2A is the one surface whose routes are mounted per agent, so the router itself
  answers a mounted name differently before any check runs (405 for a wrong method, 401 for a
  refused credential, a redirect for a trailing slash). `get_agent_routers()` therefore ends
  with a fallback router: `UnservedA2ARoute`, at `/a2a/{agent_name}/{rest:path}`, claims
  whatever no A2A route served, whatever the method, and answers the bare 404 behind the
  identity dependency; it stands aside without an `authorization` block and for a path with
  nothing after the name. Include that router last, and give any new surface that mounts routes
  per agent the same fallback. **AG-UI** (`integration/agui/handler.py`): `_resolve_agent(agent_name,
  principal)` asks the gate with the descriptor it read, before the streaming check; `/agents`
  is `gate.visible_agents(principal, self._descriptors())`; the bare route does not name a
  default the caller cannot have; both handlers share it. **Realtime** (`realtime/pool.py`):
  `dispatch` catches the refusal of the agent check and calls `_refuse`, which sends the edge
  one terminal error chunk and holds the session back with the reconnect back-off; it is never
  raised, since every audio frame is an input and the queue would retry each. A new surface
  follows the same three rules: ask the gate before committing anything, answer a hidden agent
  exactly as an agent it does not serve, and decide among the agents it serves
  (`visible_agents(principal, descriptors)`) when that set is fixed.
- **The precheck before the queue** (`pipeline/request_handler.py`, iteration 19):
  `RestHandler._availability_refusal(body)` asks `ensure_agent_available(body.agent,
  body.principal, surface=body.surface)` in the registry-wide form, off the event loop, and
  returns the status and message the runner would have answered; `_reject_unavailable` raises it
  as `HTTPException(status, detail={"error", "session_id"})`, and `RestHandler.request` (the A2A
  and MCP path) returns it as a `QueuedReply`. It runs once per request, before a file is
  offloaded or anything is enqueued (`RequestHandler.run_chat`, and `_enqueue_and_wait` unless
  its caller asked: `admitted=True`). Two requests are left to the runner, which asks in any
  case: one naming no agent, and a named agent when this process's registry knows no agent at
  all, so a split deployment whose accepting process loads no agent module and shares no registry
  keeps enqueueing. A handler that asks earlier itself overrides `_reject_unavailable` so the
  registry is not read twice (`ThreadRequestHandler` asks before its first thread write).
- **Declared tiers**: `SystemTool.tier` is what the static backend applies when a policy's `tiers`
  names no other. Every sandbox tool and all five schedule tools are `write`, as are `write_kb` and
  `update_agui_state`; everything else keeps the `read` default. A new system tool that changes
  anything outside the conversation declares `tier=AccessLevel.WRITE`.
- **Credentials** (`identity/credential/`, #603 phase F, iteration 24; spec section 5 and
  refinement 23). `CredentialStore` (`store.py`) keeps one value per key until it expires, and the
  **store encrypts**: `put(key, value, expires_at)` refuses an `expires_at` that has passed
  (`ValueError`) and seals the value with its `CredentialCipher` (AES-GCM, a fresh 12-byte nonce
  prefixed, the store key as associated data), `get` opens it (`CredentialError`,
  `identity/errors.py`, for a value under another key or reference, or changed), and `delete` /
  `clear` remove; `touch(key, expires_at)` extends a live entry without reading it and never revives
  one that expired or was deleted. A backend implements only `_write` / `_read` (None for missing or
  expired) / `_touch` (one step: a class-level lock in memory, `EXPIRE` on Redis and Valkey, a
  conditional `update_item` on DynamoDB) / `_remove` / `_clear` over ciphertext, so no caller handles
  ciphertext. `shared` (class attribute,
  default `True`) makes the base constructor refuse a store without a cipher (`AKConfigError` naming
  `identity.credentials.encryption_key`), a bring-your-own one included; `InMemoryCredentialStore`
  (`shared = False`, a class-level dict, expiry checked on read) is the one that may run keyless,
  keeping plaintext in memory with one warning. `RedisCredentialStore` / `ValkeyCredentialStore`
  over `_RedisLikeCredentialStore` write value and expiry in one `SET ... PX`
  (`_RedisLikeDriver.set_with_expiry`, new beside `rpush_with_expiry`), under `ak:cred:`;
  `DynamoDBCredentialStore` keeps `credential_key`, `value`, `expires_at` (checked on read, since
  DynamoDB's TTL removes items late) and `expiry_time` (rounded up, for that TTL), and reads with
  `DynamoDBDriver.get(..., consistent=True)`, since another process wrote it a moment earlier. Neither driver has
  a store-wide TTL, and the config blocks refuse one. `CredentialCipher.from_config` reads the key
  named by `encryption_key` through `SecretManager`, decodes base64url strictly and requires 32
  bytes, never quoting the value; None without a key. `CredentialStoreFactory.create(credentials)`
  builds the cipher, then `in_memory` / `redis` / `valkey` / `dynamodb` from explicit settings (a
  shared type without its block is an `AKConfigError`, the registry's rule), else a dotted path
  through `CredentialStore.from_config(store_config, cipher)`. `CredentialStoreFactory.is_shared(store)`
  answers without building: False for `in_memory` (short name or dotted path), a dotted class's `shared`.
  **Retention, exchange and the broker** (iteration 25, refinement 24). `CredentialManager`
  (`manager.py`) is the process's store and exchangers, built once (`get()` None without the block,
  `reset()`), and owns the lifecycle. `retain(principal, credential, connection=False)` keeps the token
  under a fresh `uuid4().hex` reference until `min(exp, now + inbound_ttl)` (a connection's under
  `conn:<hex>` until `exp`, else `now + inbound_ttl`, not renewed), returns the principal with
  `credential_ref`, keeps nothing for the anonymous principal or an expired token, and on a store failure
  logs (no token) and returns the principal unchanged. `release` deletes a run's reference, `forget` a
  `conn:` one (a failed delete logs the error's type only), `release_for` is the never-raising
  classmethod, and `release_unclaimed` (async) and `released_on_error` (an async context manager) are
  what a surface uses for a request it answers without a run: the pipeline router wraps everything
  before the send to the queue, the direct REST and thread routes release once the in-process reply is
  in (`AgentRESTRequestHandler._reply`) or the stream never starts (`_stream_reply`), and AG-UI's
  `_run` (direct and queued) before its hand-off. Only a `422` (FastAPI refuses the body after the
  dependency ran) or a request that changes a record without a run leaves an entry to its TTL. **Retention is explicit at each surface**, never inside authentication: the identity
  dependency (HTTP requests that can start a run: REST, A2A, AG-UI, threads), the MCP
  executor (each tool call, from the verified access token's token, deleted once the reply is in and
  left to the runner on a timeout; never `AKTokenVerifier`, which FastMCP asks on every HTTP request of
  a session), the pipeline WebSocket gateway and the CLI (both for the connection, forgotten
  when it ends). On AWS (iteration 25b, refinement 25): the Lambda REST router retains where a run
  starts (`_send_to_queue`, `_handle_agent_chat`) from the event's own `Authorization` header, never in
  `_parse_body` (a poll) and never in the authorizer, whose result is cached per token, and the direct
  route releases in a `finally` (a request refused before its run keeps nothing); the Lambda and ECS
  `$connect` handlers retain for the connection (forgetting it again when the connection row cannot be
  written), and `AWSWebSocketHandler.on_disconnect` forgets for both. `renew(principal)` keeps a `conn:` credential whose principal has no `exp` another `inbound_ttl`
  through `CredentialStore.touch` (so an expired or forgotten one stays gone, even when a disconnect in
  another process races the frame; never raising), so any process renews it: the pipeline gateway's
  `_dispatch`, the Lambda frame's `_connection_principal` and the ECS `build_route_context` (via
  `renew_for`) call it on every frame, and the CLI before each prompt's run. `forget_for` and
  `renew_for` are the never-raising classmethods. The serverless runners release in `process_message`'s
  `finally`. `CredentialManager.require_shared_store(config, where)` refuses a store that is not shared
  (`CredentialStoreFactory.is_shared`) wherever one process keeps and another reads: a broker transport,
  the queued Lambda router, the Lambda connection routes, the ECS WebSocket API.
  **Release**: `Runtime.run` / `Runtime.stream` call `release_for` off the loop in their `finally`
  (after a gate refusal too); `AgentRunner.process` in its `finally`, reading the body principal only
  when it names a `credential_ref`, so a redelivered message finds none. `AgentRunner._validate_credential_store`
  (from `AgentRunner.run` and `IOHandler._validate_topology`) refuses an `in_memory` store on a broker,
  through `require_shared_store`. `AgentRunner._build_credentials()` then builds the capability
  (`CredentialManager.get()`) before the worker takes a message, so a missing encryption key or
  default client secret stops it at startup; the GCP agent runner calls both too.
  `TokenExchanger(config)` (`exchange.py`) keeps `audience` and `scopes`, and `cacheable` (class
  attribute, True) says whether the broker may cache what it issues. Its one method is
  `exchange(inbound, audience, scopes, actor, agent)`: `agent` is the `AgentIdentitySpec` of the run's
  agent (its subject always set, and the client it exchanges as when its descriptor declares one), so
  an exchange can be made as the agent. `issued_to(agent)` says which client a token is issued to
  (the agent's `client_id` by default), and `issued_by()` where and how (empty by default; for
  `rfc8693` the endpoint and the token types); the broker keys its cache by both.
  `PassthroughTokenExchanger` (warns
  at construction, `cacheable = False`) forwards the inbound token, expiring at `min(exp, now + inbound_ttl)`.
  `RFC8693TokenExchanger` (`rfc8693.py`, spec 10.7, the `auth` extra for `httpx`) is OAuth 2.0 Token
  Exchange at the entry's `rfc8693.token_endpoint`: a form with the inbound credential as
  `subject_token`, the audience and the scopes asked for, and no `actor_token`. It asks as the agent's
  own client (`identity.client_id`, the secret named by `identity.client_secret_key`), else the
  entry's default client; an agent that declares half a client, or none where the entry names no
  default, is refused with `CredentialError` and nothing is sent (read by presence: an empty id
  or secret key is a declared client, never the default). Secrets are read through
  `SecretManager` per exchange (the default client's once more at startup). `basic` client auth
  form-encodes the id and the secret before Base64 (RFC 6749 section 2.3.1, which Keycloak decodes),
  `post` puts them in the form. The token expires by a finite `expires_in`, else its own `exp`, else
  now (never cached). The answer is held to what was asked: an `issued_token_type` other than the
  one requested, or a token presented as anything but `Bearer` (`N_A` only when something else than
  an access token was asked for), is a `CredentialError`. A refusal carries the endpoint's `error`
  code only when it looks like a code and shares nothing with what was sent (no credential inside it,
  it inside none, no run of 8 characters in common), else the HTTP status; the description goes to the debug log with the token and the secret
  struck out in every form they travelled in. One synchronous `httpx.Client` is kept, with no
  cookies, and asked on a worker thread; no redirect is followed.
  `_ExchangerConfig` requires the `rfc8693` block for that type and refuses it under any other (the
  default type forwards the user's token).
  `TokenExchangerFactory.create(config, inbound_ttl)` builds `passthrough` and `rfc8693` (the second
  behind `require_extra("auth", ...)`), refuses the reserved `entra_obo` and
  `id_jag`, builds a dotted path with its entry, and `create_all` keys by audience (duplicates refused);
  `IssuedToken` hides its token from `repr`. `CredentialBroker` (`broker.py`, no cipher):
  `token_for(audience, scopes=None)` raises `CredentialError` for no store ("not configured", or
  "unavailable" when `for_run` could not build the manager), a run without `credential_ref`, no
  exchanger, an inbound entry that is gone (read before the cache, so a released or expired run is
  served nothing), a failed exchange (type only, never the token) or an unreachable store; when the
  exchanger is `cacheable` it caches issued tokens under `cred:issued:<sha256 of [subject, provider,
  namespace, agent_id, the exchanger's `issued_to` and `issued_by`, audience, sorted scopes, sha256 of the inbound credential]>` until 30 s before
  expiry. It hands every exchange the agent's identity, a copy whose `subject` falls back to the agent
  id (`for_run` and `CredentialManager.broker` take `identity`). `ToolContext.credentials`
  is `CredentialBroker.for_run(principal, descriptor.id, descriptor.identity)` and never raises.
- **Contract suites** (imported from test code only): `identity/provider/testing.py` has
  `IdentityProviderContract` (fixtures `provider`, `valid_credential` as `(credential, expected
  fields)`, `invalid_credentials`) and `RoleMapperContract` (`mapper`, `cases`);
  `identity/authz/testing.py` has `AuthorizerContract`, which states one policy (`GRANTS`, `TOOLS`,
  over `DESCRIPTORS`) and a set of principals and asserts what each may do, so a new backend
  overrides the `authorizer` fixture with one holding that policy; `identity/credential/testing.py`
  has `CredentialStoreContract` (override `make_store`, a function from a cipher to a store over one
  shared backend) and `TokenExchangerContract` (override `exchanger` and `inbound`, and `agent` for an
  exchanger that reads the agent's client). The `static_identity` fixture
  in `tests/conftest.py` installs a recording static provider on `IdentityProviderFactory.get`.
- **Exports**: `agentkernel.identity` resolves lazily (PEP 562): `IdentityProvider`,
  `RequestContext`, `AuthenticationError`, `IdentityProviderFactory`, `RequestAuthenticator`,
  `StaticIdentityProvider`, `OIDCIdentityProvider`, `JWKSCache`, `CognitoIdentityProvider`,
  `EntraIdentityProvider`, `FirebaseIdentityProvider`, `RoleMapper`, `MappingRoleMapper`,
  `MappedIdentityProvider`, `RoleMapperFactory`, `Authorizer`, `AuthorizerCapabilities`,
  `Decision`, `AuthorizerFactory`, `StaticAuthorizer`, `CredentialError`, `CredentialCipher`,
  `CredentialStore`, `CredentialStoreFactory`, `InMemoryCredentialStore`, `CredentialManager`, `CredentialBroker`,
  `TokenExchanger`, `IssuedToken`, `PassthroughTokenExchanger`, `TokenExchangerFactory`.

### Configuration (`_IdentityConfig` in `core/config/identity.py`)

```yaml
identity:                      # optional: absent means every request is anonymous and headers are ignored
  provider:
    type: oidc                 # oidc | cognito | entra | firebase | static | a dotted path to an IdentityProvider
    issuer: https://<tenant>.<region>.auth0.com/   # required by oidc; derived by cognito, entra and firebase
    audience: <the API identifier of your API>     # required by oidc
    jwks_uri: null             # discovered from the issuer when omitted
    algorithms: [RS256, ES256] # empty, none, unknown or symmetric (HS*) is an AKConfigError
    leeway: 30                 # seconds of clock skew on exp and nbf
    required_claims: []
    claims:
      subject: sub
      groups: https://<your namespace>/roles       # a claim name, or dotted segments (realm_access.roles)
    cognito: {region: eu-west-1, user_pool_id: ..., token_use: access}
    entra: {tenant_id: ...}
    firebase: {project_id: ...}
    static:
      principals:
        ALICE_TOKEN:           # a secret key resolved through the secret capability, never a value
          subject: alice
          kind: user
          groups: [ops]
          claims: {}
  role_mapper:                 # optional; absent leaves only a static entry's own roles
    type: mapping              # or a dotted path to a RoleMapper
    pass_through: null
    mapping: {ops: [admin]}    # group name, or a value of a listed claim -> roles
    claims: []                 # claim paths looked up beside the groups; only groups by default
authorization:                 # optional: absent means nothing is restricted
  type: static                 # static, or a dotted path to an Authorizer
  static:                      # the static authorizer's policy; required by type static
    grants:                    # subjects and agents take one entry or a list
      - {subjects: role:admin, agents: "*", level: admin}
      - {subjects: [group:support, authenticated], agents: [support-triage, tag:frontline], level: read}
    tools:                     # one entry per agent
      - agent: support-triage
        tiers: {create_ticket: write, refund: admin}   # unlisted: the system tool's own tier, else read
        allow: null            # when set, the only tools offered
        deny: [delete_ticket]  # refused at every level
```

Auth0, Keycloak and Okta are `oidc` blocks (the one above is an Auth0 tenant: the issuer with its
trailing slash, the API identifier as the audience, the namespaced roles claim an Action sets).
The example tests seed the static credentials through the environment (`ALICE_TOKEN`/`BOB_TOKEN`,
`DEMO_TOKEN`, `DEMO_AUTH_TOKEN`); see `examples/aws-serverless/openai-auth` for the static and
Auth0 configurations side by side.
Each provider, authorizer and the downstream credentials have an example of their own:
`examples/api/identity/*` and `examples/api/authorization/*` run in the e2e tier
(`.github/test-config.yaml`, the container ones skipping without docker), and the cloud providers'
(`aws-serverless/openai-cognito`, `azure-containerized/openai-entra`,
`gcp-containerized/openai-firebase`) in the weekly tier. Behind GCP API Gateway the caller arrives in
`X-Forwarded-Authorization`, which `examples/gcp-*/openai-auth` verify with a dotted-path
`OIDCIdentityProvider` subclass.
