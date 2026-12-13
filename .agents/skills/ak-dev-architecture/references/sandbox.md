# Sandbox (`ak-py/src/agentkernel/sandbox/`)

Reference file of `ak-dev-architecture`. Its `SKILL.md` says when to read this file.

Config-driven, pluggable code execution: agents run code, shell commands, and file operations in
an isolated, permission-bounded environment. Enabled via a `sandbox` block in `config.yaml`;
inert when disabled. To add a provider, use the `ak-dev-new-sandbox-provider` skill.

- **`SandboxProvider` / `Sandbox`** (`base.py`): the public ABCs a backend implements. `Sandbox`
  has two abstract methods, `execute_code` (`language="python"`) and `close`;
  `execute_command`/`upload_file`/`download_file`/`install_packages` are optional and raise
  `SandboxCapabilityError` unless the provider declares them.
  `install_packages(packages, ecosystem="python", timeout=None)` raises
  `SandboxCapabilityError(<handle>, "package_ecosystem:<e>")` for an ecosystem the instance does
  not declare. The built-in installing providers delegate validation and argv building to
  `PackageInstaller` (`packages.py`). `SandboxProvider` implements
  `create`/`destroy` (and `attach` when `capabilities.attach` is declared) and declares a
  `capabilities` class attribute.
- **`SandboxCapabilities`** (`model.py`): the honest per-provider declaration (isolation tier,
  shell, languages, files, package_ecosystems, stateful, attach, principal_user, policy_*).
  `package_ecosystems` is the source of truth for installs; a validator derives `package_install`
  from it. Instance overrides go through `capabilities.derive(**update)`, never `model_copy`
  (which skips that validator). On `docker` and `kubernetes`, `languages` is instance-declared
  too: the keys of the provider block's `language_runtimes` (`_SandboxProviderRuntimeConfig`, default
  `{python: [python, -c]}`, `python` required), set in the same single `derive()`; their
  `execute_code` execs `[*language_runtimes[language], code]`. `ec2_ssm` instead feeds the code on stdin via a
  collision-safe heredoc (default `{python: [python3, -]}`, each argv reads its program from stdin) so code never
  appears in the shared instance's process list. `daytona` keeps `python` on native `code_run`, always declared
  (`runtime_languages()`; its map defaults to `{}` and needs no `python` key), exec'ing only the other keys,
  `shlex.join`ed. `e2b` declares `languages` (kernels).
  The manager/worker consult it before routing; the worker enforces
  principal and policy **fail-closed** against it (unenforceable + `strict` → `SandboxPolicyError`).
- **`SandboxPermissionGuard`** (`permission.py`): decides what a profile **permits**, from the
  request's own `SandboxPolicy` (`languages` for `execute_code`, `package_install` for
  `install_packages`), never from `AKConfig` or capabilities. A denial raises
  `SandboxPermissionDeniedError` after exactly one audit `WARNING` on `ak.sandbox.broker`. It runs
  authoritatively in `BrokerWorkerCore` and, as defence in depth, in `ExecutionManager` before
  session resolution (with package-spec validation), so a denied request has no side effects.
  Not permitted (`SandboxPermissionDeniedError`) and not supported (`SandboxCapabilityError`)
  stay separate.
- **`ExecutionManager`** (`manager.py`): process-wide singleton (like `ConversationThreadManager`).
  Resolves the workload **profile** → provider, owns sandbox **sessions** (nv_cache registry,
  namespace-isolated per OAK session; `per_call`/`per_session`/`per_runtime` scopes), and records
  promoted tasks. `ExecutionManager.get()` returns `None` when disabled.
- **`SandboxProviderFactory` / `ExecutionBrokerFactory`** (`factory.py`): the #541 house pattern:
  built-in short names are `if/elif` real-import branches listed in `_BUILTIN_PROVIDER_NAMES`; a
  dotted-path `type` resolves via `resolve_dotted` (bring-your-own). Providers: `local_subprocess`
  (no isolation), `docker` (container), `kubernetes` (pod per sandbox; RBAC impersonation for
  user identity), `e2b` (micro-VM), `daytona` (cloud container), `ec2_ssm` (attach-only), `boxd` (micro-VM machine per sandbox). Broker
  flavors: `thread` (default, dedicated loop thread), `embedded` (inline/synchronous), and
  `queue` (#503, transport-backed, below); `BrokerWorkerCore` is the shared engine.
- **The `queue` broker flavor** (#503: `broker/queue.py`, `broker/queue_worker.py`,
  `broker/wire.py`): `QueueExecutionBroker` (client) sends `BrokerWireCodec`-encoded requests
  over the `sandbox.broker.queue` block's INPUT queue (`group_id = sandbox_session_id` carries
  the per-session serialization across a worker fleet) and bounded-polls the shared
  `sandbox.broker.response_store` (`wait=None` is bounded by `wait_timeout` on this flavor;
  destroys are fire-and-forget). `QueueBrokerWorker` (public export) hosts two `ConsumerLoop`s:
  the request loop executes via `BrokerWorkerCore`, truncates oversized results at
  `inline_payload_max_bytes`, and queues the ready-to-store record on the OUTPUT queue; the
  output loop persists it verbatim and maintains the idle-sweep inventory (a third task sweeps
  idle managed sandboxes via the response-store key-scan capability). Recovery is
  wait-then-`check_sandbox_task`, which returns the bounded outcome captured on
  `SandboxTask.result_summary`; there are no completion events and no agent re-invocation.
  **Coupling amendment**: these three modules may import
  `pipeline.envelope`/`transport`/`consumer`/`thread_runner`/`response_store` (all core-only
  imports); the rest of `sandbox/` keeps the #494 core-only rule.
- **Agent surface**: `tools.py` provides eight system tools, plus `install_packages` when any
  profile's policy sets `package_install` (attached via `SystemToolFactory` when enabled, optionally
  scoped to `sandbox.agents`); `hooks.py`'s `SandboxPreHook` ingests
  task-completion events (the third system pre-hook). `principal.py` maps the run to a
  `SandboxPrincipal`: the default `AgentPrincipalResolver` resolves an authenticated run
  (`session.get_principal()`) to `user` mode with the caller's subject and groups, and an anonymous
  or shared-channel run (`Principal.is_shared_channel`: a `messaging:` or `realtime:` sender, whose
  subject is a platform id) to `agent` mode, so a `user`-mode profile fails closed for messaging and
  realtime runs and a profile with `identity.mode: user` needs no custom resolver for an authenticated caller;
  `principal_resolver` (dotted path) overrides it. `ExecutionManager._resolve_principal` holds
  whatever a resolver returns to the profile: a `user` principal under an `agent`-mode profile
  becomes the agent's own, so `ec2_ssm` keeps its default chain and `kubernetes` never
  impersonates the caller; a sessionless operation passes `session=None` to the resolver. `testing.py` ships
  `FakeSandboxProvider` and the reusable `SandboxProviderContract`.
