---
name: ak-dev-new-authorizer
description: >
  Step-by-step guide for adding a new built-in authorizer to Open Agent Kernel's authorization layer
  (beyond static, casbin, openfga and authzen). Use this skill when a policy engine (Cedar, say)
  needs a short `authorization.type` name of its own; `cedar` is the one name still reserved. It
  starts with the check that a policy held somewhere else is a dotted-path Authorizer first, and
  that a decision point speaking the Authorization API is already reached by `authzen`. Covers the
  Authorizer contract (agent levels, tool decisions, the list forms, validate), the EngineAuthorizer
  base an engine adapter extends (one question, asked in the names a mapping gives), what the access
  gate does with the answers, the config section, replacing a reserved name with a factory branch,
  the AuthorizerContract and EngineToolContract test suites, and docs.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Adding a New Authorizer

This guide walks through adding a built-in backend to the authorization layer
(`ak-py/src/agentkernel/identity/authz/`). Four backends ship. `CasbinAuthorizer`
(`identity/authz/casbin.py`) is the reference for a policy engine that runs in the process: an
`EngineAuthorizer` that loads its files at construction and answers one question.
`OpenFGAAuthorizer` (`identity/authz/openfga.py`) is the reference for one that is a service: a client
built at construction, one batch request per decision, and names the service cannot take encoded by
the adapter. `AuthZENAuthorizer` (`identity/authz/authzen.py`) is the reference for one reached over
plain HTTP with no SDK: one `httpx` client kept for the life of the authorizer, the caller's facts sent
as attributes under names the section gives, and a batch endpoint the service may not have.
`StaticAuthorizer` (`identity/authz/static.py`) is the
reference for a backend that holds its policy itself: it reads it from the `authorization.static`
section, resolves `tag:` entries against the agent registry, and checks its policy when agents load. The
`ak-dev-architecture` skill's *Identity and Access* section covers the principal, the access gate and
the surfaces this guide builds on; `ak-dev-new-identity-provider` covers who the principal is, which an
authorizer never decides.

## Existing Backends

| Backend | `type` value | Policy lives in | Extra |
|---|---|---|---|
| Static | `static` | `authorization.static`: `grants` (subjects, agents, level) and `tools` (tiers, allow, deny per agent) | none |
| Casbin | `casbin` | a Casbin policy file (`authorization.casbin.policy`) under the packaged model or one of the operator's own (`model`); `tools` and `mapping` in the section | `casbin` |
| OpenFGA | `openfga` | tuples in an OpenFGA store (`authorization.openfga.api_url`, `store_id`) under the packaged reference model or the store's own, named through `mapping`; `tools` and `mapping` in the section | `openfga` |
| Bring-your-own | dotted path, e.g. `myapp.authz.TeamAuthorizer` | wherever the subclass keeps it; its own settings in the block's `model_extra`. A policy engine of the application's own is an `EngineAuthorizer` subclass with one method | the user's own |
| AuthZEN | `authzen` | a policy decision point that serves the OpenID Authorization API 1.0 (`authorization.authzen.pdp_url`), whatever its product; `subject_properties`, `tools` and `mapping` in the section | `auth` (for `httpx`) |
| Reserved | `cedar` | refused with `AKConfigError` ("not shipped yet; use a dotted path") until a branch lands | |

## Do You Need a Built-in?

Answer this before writing code: **a policy held somewhere else is a dotted-path `Authorizer`
before it is a built-in.** `authorization.type: myapp.authz.TeamAuthorizer` hands the subclass the
whole `authorization` block, which keeps keys it does not define (`_AuthorizationConfig` is
`extra="allow"`, and its validator refuses unknown keys only for a built-in type), so the subclass reads
its own settings from `config.model_extra`. That path is documented for users under *Bring your own
authorizer* in `docs/docs/advanced/identity-and-access.md` and needs no core change.

When that somewhere else is a policy engine (it answers "may this subject do this action on this
resource"), the dotted path names an `EngineAuthorizer` subclass (`identity/authz/engine.py`), not a
bare `Authorizer`: it sets `name`, implements `_allowed`, and passes `block.model_extra.get("mapping")`
and `block.model_extra.get("tools", [])` to `super().__init__` with `section="authorization"`.
`AcmeAuthorizer` in `ak-py/tests/test_authorizer_engine.py` is the whole of one.

A policy service that already speaks the OpenID Authorization API (AuthZEN: Cerbos, Topaz and
others) needs neither: `authorization.type: authzen` reaches it, with `mapping` and
`subject_properties` for the names its policy uses.

Add a built-in only for an engine broadly used enough to deserve a short name, tests and docs. The
one engine the design names that has not shipped has its name reserved in `_RESERVED_ENGINES`
(`identity/authz/factory.py`); a built-in for it replaces its reserved entry with a branch. A
further engine adds its name the same way.

## The Contract

`Authorizer` (`identity/authz/base.py`) answers two questions. The rules around them are what matter:

- **`async agent_level(principal, agent_id) -> AccessLevel | None`**: the highest level (`read`,
  `write` or `admin`, an ordered `AccessLevel`) the policy gives the principal on the agent, or `None`
  for none. `agent_id` is the descriptor's `id`. The anonymous principal is asked about too (a request
  nothing authenticated), and the policy may give it a level.
- **`async check_tool(principal, agent_id, tool) -> Decision`**: whether the principal may call one
  tool. `tool` is the name the agent's descriptor reports (`Agent.get_tool_names()`: the name the
  application declared, without a prefix an adapter adds to serve it, such as Claude's `mcp__ak__`).
  A refusal is `Decision(allowed=False, reason=...)`. The reason is what the model reads in place of the
  tool's result: name the tool and the rule that refused it ("Tool 'refund' requires level admin; the
  current principal has write"), never anyone else's access or the engine's internals. An approval
  needs no reason.
- **Answer levels, never refusals.** Return `None`; do not raise `PermissionError` or
  `AgentNotFoundError`. The access gate (`identity/authz/gate.py`, `AccessGate`) turns `None` into one of
  two answers by the agent's `visibility`, which is the descriptor's and not the policy's: an agent the
  principal may not see raises `AgentNotFoundError` (the 404 of an agent that does not exist, text
  included), one it may see and holds no level on raises `PermissionError` (a 403). `public` admits
  everyone, `internal` every non-anonymous principal, `private` (the default) nobody. Visibility never
  confers a level.
- **The list forms have defaults.** `filter_tools(principal, agent_id, tools)` asks `check_tool` per
  tool and `visible_agents(principal, candidates)` asks `agent_level` per candidate, each keeping the
  order given. Override them when the engine answers a list in one call, and keep the results equal
  to the walk: the contract asserts it. The gate builds every listing from these two
  (`visible_agents_async`, `narrow_async`).
- **A run's tools are one call.** `check_tools(principal, agent_id, tools, level=None)` returns the
  decision on every tool, each with its reason, and is what `tool_filter_async` builds a run's
  `ToolFilter` from. The gate hands it the level the run was admitted at. The default is
  `filter_tools` and then `check_tool` for the reason of each tool it left out; a backend that
  decides tools from the level (`TieredAuthorizer`, `EngineAuthorizer`) uses the level it is handed,
  so a run asks for its level once. A backend of your own that subclasses `Authorizer` directly and
  pays for each question overrides it too. Both contracts assert that it agrees with `check_tool`.
  A subclass of `TieredAuthorizer` or `EngineAuthorizer` that changes a tool decision overrides
  `check_tools`: one that overrides only `check_tool` or `filter_tools` is still obeyed, but through
  the base composition, which asks for the level again for each question (`_decides_lists()`).
- **`capabilities: ClassVar[AuthorizerCapabilities]`** declares `lists_resources` (the backend lists
  the agents a principal may see itself). Set it `True` when you override `visible_agents` with a
  native listing. Nothing branches on it today: the gate calls `visible_agents` either way, and the
  contract only checks that it is declared. No built-in sets it. Before you do, read what the
  engine's listing promises: OpenFGA's `list-objects` stops at a maximum and a deadline the server
  sets without saying it did, and lists every object of the type, so `OpenFGAAuthorizer` checks the
  candidates in one batch, which is exact (spec 10.4).
- **`validate(agents, descriptors=None) -> list[str]`**: called by
  `AccessGate.validate_configuration` as a module loads and when a surface mounts. Raise
  `AKConfigError` for what cannot work for a hosted agent (the static backend refuses a tool policy that
  names a tool its agent does not have, since a misspelt `deny` would deny nothing); return findings,
  each a full sentence naming the setting, for what only matches nothing yet (a grant on an agent id or
  a `tag:` no descriptor carries, a `role:` subject with no role mapper configured). The gate logs each
  finding once. `descriptors` is `None` while not every agent has registered (a module that is one of
  several), and the findings that need every descriptor are left out then. A backend whose policy lives
  in an engine it cannot read back keeps the default, which finds nothing.
- **Decide from the principal you are handed and store nothing about it.** Its `subject`, `provider`,
  `namespace`, `groups`, `roles` and `claims` are what there is. `roles` come only from the configured
  role mapper (`identity.role_mapper`); a backend is free to ignore them. A messaging sender
  (`provider: messaging:<platform>`) carries a platform id as its subject, which can collide with a user
  subject, so the static backend never matches a `user:` subject for one; an engine that maps subjects
  keeps the provider in the key for the same reason.
- **No configuration reads in methods.** `from_config(cls, config: _AuthorizationConfig)` turns the
  block into constructor arguments, and the constructor raises `AKConfigError` on unusable settings, so
  a bad policy stops the process at startup, not on the first request.
- **One instance, more than one event loop.** `AuthorizerFactory.get()` shares one authorizer per
  process. It is awaited on the server's loop for a run, and on a short-lived loop when synchronous code
  asks from inside a coroutine: `AccessGate._wait` runs the question with `asyncio.run` on a worker
  thread (and `run_async_sync` outside any loop). A backend that talks to an engine must not bind a
  client to the loop it was first awaited on: no `httpx.AsyncClient` (or an SDK's async client) held on
  the instance. Use a synchronous client off the loop (`asyncio.to_thread`) or one opened per call.

## What an Engine Adapter Inherits

`EngineAuthorizer(TieredAuthorizer)` (`identity/authz/engine.py`) is what the engines share, so an
adapter is its client and little else. Do not re-implement any of this in a backend:

- **One question.** `async _allowed(question: EngineQuestion) -> bool`: may any of
  `question.subjects` do `question.action` on `question.resource`. Every name is already the engine's
  own. `question.principal` is there for an engine that decides on attributes (claims, the namespace);
  who the principal is to the engine is `subjects`, which already leaves out what must not be sent (an
  edge sender has no `user` subject, the anonymous principal is everyone and nothing more).
  `_allowed_many(questions)` asks each in turn; override it when the engine has a batch call.
- **The names are the section's `mapping`** (`AuthorizerMapping`, `identity/authz/mapping.py`, built
  from `_AuthorizerMappingConfig`): a template per subject form, for an agent and for a tag, a name per
  level, and an optional `tool` block. The defaults are OAK's own (`user:{subject}`, `agent:{id}`,
  `read`), so an engine loaded with a policy written for OAK needs no mapping, and one that already
  holds a policy is asked in that policy's names. Null leaves a form, the tags or a level out. An engine
  that takes a name apart into a type and an id calls `self._mapping.require_typed("subject.user", ...)`
  in its constructor and `AuthorizerMapping.typed(value)` when it asks.
- **Levels and listings are one batch each.** `agent_level` asks every mapped level over the agent
  and each tag it carries (read through `AgentTags`, not at all when the mapping has no tags) and
  answers the highest yes. `visible_agents` reads the candidates' tags once and asks one batch, a
  question two candidates share asked once. Override `visible_agents` only for a native listing.
- **An engine's own default names.** `MAPPING_MODEL` is the configuration model the `mapping` is read
  as. An engine that cannot take one of the defaults sets a subclass of `_AuthorizerMappingConfig`
  that changes that default and nothing else (`_OpenFGAMappingConfig`: no `everyone`, and
  `access:authenticated`), so the defaults hold however the authorizer is built.
- **Tools stay OAK's unless the mapping hands them over.** Without `mapping.tool`, `check_tool`,
  `filter_tools` and `check_tools` are `TieredAuthorizer`'s: the section's `tools` list (tiers, allow, deny, the tier a
  system tool declares) applied to the level. An engine cannot express those defaults: a relationship
  store denies an object it holds nothing about, which would refuse every tool with no tier. With
  `mapping.tool`, the level is asked first (no level refuses every tool), a system tool keeps its
  declared tier, and any other tool is one question, refused as "Tool '<tool>' is refused by the
  <name> policy". The two never combine: `tools` beside `mapping.tool` is an `AKConfigError`.
- **Failure approves nothing.** Only an answer that is `True` approves. Raise `AuthorizerError`
  (`identity/errors.py`) naming the engine and the kind of failure; any other exception from
  `_allowed` or `_allowed_many` is raised as `AuthorizerError("<name> could not answer: <type>")`
  with the original neither its cause nor its context, so a token in an SDK's error text never reaches
  a traceback. The gate does not catch it: the run does not start.

## Step-by-Step

### 1. Create the Backend File

`identity/authz/<name>.py`, a subclass of `EngineAuthorizer` that sets `name = "<name>"`, implements
`_allowed` (and `_allowed_many` when the engine's API has a batch), and has a `from_config` classmethod
that passes `section="authorization.<name>"` and the section's `mapping` and `tools` to
`super().__init__`. Build the engine's client in the constructor (an `AKConfigError` naming the setting
for a file or a value that cannot be used) and hold nothing bound to an event loop. Override
`visible_agents`, and set `capabilities`, when the engine lists objects natively.

Two things `CasbinAuthorizer` does that every engine adapter needs an answer for:

- **Find at construction what the engine would only report when asked.** Read the engine library's
  loader before trusting it: pycasbin drops a policy line of an unknown rule type without a word, and
  raises for a malformed rule, a request of another shape or a broken matcher only on `enforce`.
  `CasbinAuthorizer._load` checks the lines and the rules itself and then asks the loaded files one
  question no rule names, so each is an `AKConfigError` naming the setting at startup, not a grant that
  silently does nothing or a failure on every request.
- **Measure what a question costs before deciding where it runs.** `_allowed_many` is called for every
  level and listing, with one question per level and resource and several subjects in each. Work that
  blocks (a network call, or CPU: Casbin scans its policy per subject) goes through
  `asyncio.to_thread`, one hop for the whole batch, with a client that is safe across threads.

Five more that `OpenFGAAuthorizer` answers, for an engine that is a service:

- **Read the service's rules for a name before sending it one.** OpenFGA takes one colon in an
  object, reads a `#` as a relation and an id of `*` as everyone, so the adapter percent-encodes an
  id (`OpenFGAAuthorizer.encode`) and operators write tuples under the encoded name. Take the rules
  from the service's source or a running instance, not from memory, and give the fake the same rules,
  so a name the service would refuse fails in a unit test.
- **Decide who a caller with no user is.** The anonymous principal and an edge sender have no `user`
  subject. An engine whose question needs one is asked as a reserved placeholder that no subject can
  render to, and that the engine's "everyone" still reaches.
- **An answer the engine did not give is not a no.** A batch answers each question or reports an
  error in its place. Match answers to questions by an id, raise `AuthorizerError` for an error or a
  missing answer, and put the status and the engine's error code in the message, never its text
  (log that at debug level).
- **Check at construction what needs no request.** An address (one that carries credentials is
  refused without repeating it), an id's format, a timeout the client would misread, a secret that
  is missing or empty, and every name the engine has rules for that is known without a question
  (`AuthorizerMapping.literal(setting)` gives a mapped level or a fixed tool action): each an
  `AKConfigError` naming the setting. What needs a request (that the model has the names the mapping
  uses) is left to the first question, where the engine says so itself.
- **Read the client library's defaults for a retry.** OpenFGA's SDK retries a 429 or a 5xx three
  times and waits out a `Retry-After` on the worker thread, so a decision would outlast its
  `timeout` many times over. The adapter asks once (`RetryParams(max_retry=0)`); a decision that
  cannot be had fails, like any other. Look below the SDK too: its synchronous client sends through
  urllib3, which tries a connection three more times unless the configuration's `retries` is 0.
  Count the attempts against a refused connection rather than trusting a setting's name. And check
  how the SDK splits a batch (OpenFGA's: 50 checks to a request, ten at a time) before saying what
  `timeout` bounds.

Five more that `AuthZENAuthorizer` answers, for an engine that decides on attributes over HTTP:

- **Never send a sender as a user.** An engine that takes one subject per question is tempted to
  render the `user` template for every caller. A policy that names a user by id would then reach a
  messaging sender whose platform id is that user's subject, and the anonymous principal's subject is
  the string `anonymous`. Send the placeholder, and say who the caller is in the attributes.
- **The names of attributes are the engine's too.** `mapping` names subjects, resources and levels.
  An engine that reads facts about the caller (groups, roles, the provider) reads them under names
  its policy already has (Cerbos takes roles from `cerbos.roles` alone), so the section names each
  fact (`subject_properties`) and null leaves one out. These are new fields for the reason `mapping`
  has them, and they live in the engine's own section, not in the shared mapping model.
- **Read a batch's limits from the service's source, and split.** An API with no stated limit still
  has one per product (Cerbos refuses more than 50 resources in a request). A listing is one decision
  over every candidate, so it is sent in requests of a size the section sets. An endpoint the API
  makes optional is tried once and, when the service says it is not there, never again.
- **Keep one client when the transport has no event loop.** A client per call is a TLS context and a
  handshake for every decision, and a level is asked for every run. A synchronous client is bound to
  no loop and its pool is shared safely between worker threads; an async one is neither.
- **A kept client carries nothing between callers.** Build it with `cookies=ServiceHttp.no_cookies()`
  (`identity/http.py`), so a cookie one answer set is not sent with the next caller's question, and
  with `follow_redirects=False`. Warn at construction, not refuse, when
  `ServiceHttp.is_plain_to_another_host(address)`: a mesh or a tunnel may encrypt the hop. Repeat an
  address in an error only through `ServiceHttp.quoted(address)`, which leaves out one with an `@`:
  an address that cannot be parsed cannot say it carries a password.

A backend that is not a policy engine (it holds its policy itself, as `static` does) subclasses
`TieredAuthorizer` (`identity/authz/tiered.py`) with `agent_level` instead, and still gets the tool
policy. A bring-your-own authorizer may subclass `Authorizer` directly and decide everything itself.

### 2. Configuration

In `ak-py/src/agentkernel/core/config.py`:

- Add a `_<Name>AuthorizerConfig(_EngineAuthorizerConfig)` (which brings `tools`, `mapping` and the
  refusal of the two deciding tools together) with the engine's settings, every field with a real
  `description` and defaults that keep existing YAML working, and a `<name>:
  _<Name>AuthorizerConfig | None` field on `_AuthorizationConfig`, beside `static`. Subclass
  `_AuthorizerMappingConfig` only to change a default the engine cannot take (a name it has no form
  for), never to add fields.
- Extend `_check_authorizer_settings`: the section is required when `type` names the backend (as
  `static` requires `authorization.static`), and the unknown-key message names the block's settings
  ("it takes type and static"), so add the new section to it.
- Update the `type` field's description, which lists the built-ins and the reserved names and
  surfaces in generated docs: move the name from reserved to built-in.

### 3. Register with the Factory

In `identity/authz/factory.py`, add an `elif key == "<name>":` branch beside `static`, with the import
inside `require_extra("<extra>", "authorization.type: <name>")` (`core/util/factory.py`) when the
engine needs an SDK, add the name to `_BUILTIN_AUTHORIZERS`, and remove it from `_RESERVED_ENGINES`.
The dotted-path branch stays last: it hands a bring-your-own authorizer the whole block
(`resolve_dotted(authorizer_type, base=Authorizer)(authorization_config)`).

Export the class through the lazy table in `identity/__init__.py` (`_LAZY_EXPORTS` and the
`TYPE_CHECKING` imports), as `StaticAuthorizer` is, so `import agentkernel.identity` stays free of
optional imports.

### 4. Optional Dependency Extra

An engine SDK goes in an extra of its own in `ak-py/pyproject.toml` (or `auth`, when it is small and
identity-related), matched to its `require_extra(...)` call, with the bounds develop pins every
dependency with.

### 5. Tests

- **Contract:** subclass `AuthorizerContract` (`identity/authz/testing.py`, deliberately not exported
  from `agentkernel.identity`) and override the `authorizer` fixture. The suite states one policy in
  the static backend's terms (`GRANTS` and `TOOLS` over the agents in `DESCRIPTORS`) and asserts what
  each of its principals may do; load the equivalent policy into the engine (a fake of it, never the
  network) and leave the assertions as they are. `ak-py/tests/test_authorizer_static.py` runs it twice
  (`TestStaticAuthorizerContract` with the policy handed over, `TestStaticAuthorizerContractFromConfig`
  through `from_config`); a new backend's file does the same.
- **An engine loads the policy as rows.** `AuthorizerContract.policy_rows(mapping)` returns `GRANTS` as
  (subject, action, resource) rows in the mapping's names (a level implying the lower ones, `*` and an
  unmapped tag expanded to agents); the fixture writes them wherever the engine keeps a policy and builds
  the authorizer with `tools=self.TOOLS` and tags read from `DESCRIPTORS`. Run the contract twice: in
  OAK's names, and with every name remapped, so the adapter is shown to send the mapping's names and
  never OAK's. Then subclass `EngineToolContract` for the engine-decided tool path, built with a
  `mapping` that has a `tool` block, `system_tiers=self.system_tiers` and its own `policy_rows(mapping)`.
  `ak-py/tests/test_authorizer_engine.py` does all of it over a table of rows (`TableAuthorizer`),
  `ak-py/tests/test_authorizer_casbin.py` over real policy files, and
  `ak-py/tests/test_authorizer_openfga.py` over a fake of the SDK's client that applies the service's
  own rules, with `...Live` classes that run the same contracts against a real server when an
  environment variable names one, and `ak-py/tests/test_authorizer_authzen.py` over a decision point
  behind an `httpx.MockTransport` that reads a request the way the API's specification says one is
  read; the four are the reference for an engine's test file. Where the engine decides on attributes,
  run the contract once more with the policy working out who the caller is from the attributes alone
  (`ByAttributes` there), so each fact is shown to arrive under its name. A file that needs the engine's SDK starts with `pytest.importorskip`, and what
  needs no SDK (the config section, the factory naming the missing extra) lives in `test_config.py` and
  beside `TestAuthorizerFactory`. A subject form the mapping never sends writes no row, so
  an engine that expresses it its own way loads that in the fixture.
- **Backend-specific:** the engine's own corners, the way `TestStaticAgentLevels`,
  `TestStaticToolDecisions`, `TestSystemToolTiers` and `TestStaticFromConfig` cover the static backend:
  how a registry read happens (once, off the loop, none for a hosted agent), each refusal reason, and
  what `validate` raises and finds.
- **Factory and config:** beside `TestAuthorizerFactory` in `test_authorizer_static.py` (the short
  name, matched whatever its case; the extra named on a failed import; the reserved names that remain;
  the dotted path receiving the whole block) and `TestAuthorizationConfig` in `test_config.py` (the
  section required, its unknown keys refused, the environment form `AK_AUTHORIZATION__<NAME>__*`).
  `AuthorizerFactory` and `AccessGate` cache process-wide: reset both around a test that calls `get()`.
- **Through the gate:** `test_access_gate.py`'s `TestTheConfiguredGate` runs the real factory and the
  static backend's own lookups; add the same for the new backend when its lookups differ. The
  `authorization` fixture in `ak-py/tests/conftest.py` installs a `static` block on the live
  configuration for the surface tests, which need no change.

### 6. Documentation

- `docs/docs/advanced/identity-and-access.md`, *Authorization*: a row in the table under *Policy
  engines* and a subsection of its own beside *Casbin*, *OpenFGA* and *AuthZEN* (the block, how a grant
  is written in the engine, who a caller is to it, what it costs and what it does not check), the
  engine's defaults under *An existing policy system* when its mapping model changes any, and its checks
  in the engines point of *Startup checks*; drop the name from the reserved list at the end of *Bring
  your own authorizer*. The same page names the backends in three more places: the *Authorization* and
  *Extra* rows of the overview table, the comment on `type` in the first `authorization` block, and the
  Authorizer node of the Mermaid diagram under *How it fits together*.
- `docs/docs/core-concepts/configuration.md` (the reference YAML, the `AK_AUTHORIZATION__*` variables and
  the *Policy engines* point under *Authorization*) and `ak-py/README.md` (*Authorization*): the new
  section, its fields and the `type` value. The root `README.md` lists the backends in the
  *Authorization* row of its supported-backends table.
- `docs/docs/whats-new.md` (and the tip in `docs/docs/intro.md`) when the engine is worth announcing, and
  a `changelog.d/<issue>.added.md` fragment (`ak-dev-sync-changelog-from-branch`).
- `ak-dev-architecture/SKILL.md`, *Identity and Access*: the backend in the authorizers list and the
  factory mapping.
- The bundled skills: `ak-add-capabilities` (*Policy engines* under *Granting access* in its *Identity*
  section) and `ak-cloud-deploy` (what each process needs to reach the engine, in *Deploying the
  Identity Provider*), with an eval for the engine in each `evals/evals.json`.
- Landing page inventories: a third-party engine gets an item in the **Observability, safety &
  testing** row of `INTEGRATION_ROWS` (`docs/src/components/HomeSections/integrations.data.tsx`) with
  role `Authorization`, which the Guard stage shows in its *Identity and access* set, and the backend
  joins the engines point of the **Authorization** capability under Guard in
  `docs/src/pages/features.tsx` and `AUTHORIZERS` in `docs/src/components/AccessFlowDiagram`. Logo
  sourcing and the build check are in `ak-dev-sync-docs-from-branch`.
- An example, `examples/api/authorization/<name>`: the policy `static`, `casbin`, `openfga` and `authzen`
  share (the agents `triage` and `billing`, the users `alice` and `bob`) in the engine's own form, and
  the same test table. An engine that runs as a service starts its compose stack in a fixture and skips
  when docker is unavailable, as `openfga` and `authzen` do. Register it in `.github/test-config.yaml`
  and link it from the *Authorization* introduction and the *Examples* section of
  `identity-and-access.md`, `docs/docs/examples/overview.md`, and the examples line under *Granting
  access* in `ak-add-capabilities`.

## Gotchas

- **Fail closed.** When the engine cannot answer, raise `AuthorizerError`; never fall back to an
  approval, and never return an SDK's response object from `_allowed` (it is truthy whatever it says,
  and only `True` approves). A run whose level or tool filter cannot be decided does not start
  (`Runtime` asks before the pre-hooks), and a tool gate that cannot read the run's filter refuses the
  call (`tool gate failed: <type>`).
- **Send the mapping's names, not OAK's.** An adapter that spells `"read"`, `"agent:"` or `"user:"`
  itself works in every test that uses the default names and fails for the deployment that remapped
  them. The remapped run of the contract is what catches it.
- **The policy sees declared tools only.** A tool that exists only inside a run (an MCP server's, a
  toolset resolved per run) has no name a policy could offer; what each framework does with such a call
  under the block is the adapters' business (the identity page's *Tool policy* section lists it). Do not
  try to resolve those names in the backend.
- **A hosted agent's facts come from its own descriptor.** An overlaid `registry.agents.<id>` setting
  (tags included) reaches the hosted agent's descriptor, so reading the agent registry's store for a
  hosted agent can only be slower or staler.
- **`tag:` and `role:` that match nothing are warnings, not errors.** Another process may host the
  agent, or the role mapper may be configured there; `validate` raises only for what cannot work for an
  agent this process hosts.

## Checklist

- [ ] A dotted-path `Authorizer` ruled out first
- [ ] `identity/authz/<name>.py`: an `EngineAuthorizer` with `name`, `_allowed` (and `_allowed_many` for a batch API) and nothing of the level walk, the subjects or the tags re-implemented; `require_typed` called when names are split; a native `visible_agents` equals the walk and `capabilities` says so
- [ ] `from_config` builds from the block; the constructor raises `AKConfigError` on unusable settings; no client bound to an event loop
- [ ] `validate` raises for what cannot work for a hosted agent and returns findings for what matches nothing yet
- [ ] Config: `_<Name>AuthorizerConfig(_EngineAuthorizerConfig)` and its field on `_AuthorizationConfig`, `_check_authorizer_settings` and the `type` description updated (`core/config.py`)
- [ ] Factory branch behind `require_extra(...)`, name moved from `_RESERVED_ENGINES` to `_BUILTIN_AUTHORIZERS`, lazy export in `identity/__init__.py`
- [ ] `AuthorizerContract` twice on a fake engine loaded through `policy_rows` (OAK's names, and every name remapped), `EngineToolContract`, backend-specific tests (each `AuthorizerError`), factory and config tests
- [ ] For an engine that is a service: the fake refuses what the service refuses, and `...Live` classes run the contracts against a real one behind an `AK_TEST_<ENGINE>_URL` variable
- [ ] Docs: `identity-and-access.md`, `configuration.md`, `ak-py/README.md`, architecture skill, bundled skills and evals, landing inventories
- [ ] `examples/api/authorization/<name>` over the shared table, registered in `.github/test-config.yaml` and linked from the docs and `ak-add-capabilities`
- [ ] `cd ak-py && uv run pytest tests/test_authorizer_*.py tests/test_access_gate.py tests/test_config.py` and `make lint-check-all` clean
- [ ] Changelog fragment `changelog.d/<issue>.added.md` (`+<short-slug>.added.md` when the PR has no issue), written for users with `ak-dev-sync-changelog-from-branch`
