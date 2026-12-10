# #912: Benchmark harness (`ak-bench` core)

Builds the shared, cloud-independent part of the #786 benchmark system: the `ak-bench` CLI in a new top-level
`benchmark/` project, the mock agent app, the load generator with the WebSocket complete driver, the `BaseFetcher`
base and its five families, the step runner and step-end check, the commands and their state, the per-step CSVs
and graphs. Nothing here calls a cloud API; every part is tested with a mock host (mock deployment folder, mock
fetchers) and a local mock WebSocket server. The AWS deployment folders and fetchers come in their own issues and plug in
without harness changes.

The system design is `docs/specs/786-benchmark-system/design.md` (PR #893); this document cites its sections instead
of restating them, and only adds what the harness build needs to pin down. Part of #917; uses the trace parser from
#911.

## Motivation

- #786 defines what the benchmark measures and how a run flows; nothing of it exists yet (no `benchmark/` directory).
  The AWS host issues under #917 need the shared harness first, so they only add deployment folders and fetchers.
- Precedent for a standalone project outside the `agentkernel` package: `e2e/app/pyproject.toml` (uv,
  `package = false`, depends on published `agentkernel[...]`, `:8`).
- The trace parser the `TraceFetcher` family needs is in place from #911 (on `develop` since #1002):
  `TRACE` (`ak-py/src/agentkernel/core/logger.py:12`), `TraceStage` (`:16`), `TraceLine.parse()` (`:49`), which
  returns `None` for non-trace lines and unknown stages.
- The harness and the app import only AK's public API (`agentkernel.core`, `agentkernel.identity`,
  `agentkernel.secret`, `agentkernel.<framework>`), never AK internals such as `core/util/` or private config classes.
- The mock agent needs no AK change:
  - `Runner` ABC (`core/base.py:337`) with abstract `run()` (`:491`) and `stream()` (`:574`).
  - `Runtime.run` calls `agent.runner.run()` (`core/runtime.py:631`, `Runtime.run`), then saves the session (`:640`, `sessions().store`), so hooks and
    the session save still run around the mock delay.
  - Same shape as `DummyRunner` / `DummyAgent` (`ak-py/tests/test_pipeline_request_handler.py:36,52`); reply type
    `AgentReplyAny` (`core/model.py:216`).
- The client can set `request_id` itself: the shared WS handler uses the frame's `request_id` when given
  (`pipeline/ws/handler.py:256`, `_handle_chat`); the Lambda WS path requires one (`deployment/aws/serverless/core/router/ws_lambda.py:430-431`).
- Replies are pushed to every connection of the reply's user (`pipeline/response_handler.py:286-288`, `ResponseHandler._broadcast`), and the user
  is the connection's authenticated principal (`pipeline/ws/handler.py:148-152`), so clients must never share a user.
- A WebSocket connection without a `token` query parameter, or with one the identity provider refuses, is closed
  (`pipeline/ws/handler.py:199-218`, `_authenticate`).
- Deploying with a `deploy.sh` next to the Terraform files is the repo's existing pattern
  (`examples/aws-serverless/websocket-openai/deploy/deploy.sh`), so a deployment needs no Python deployer class.
- The built-in `static` provider needs one stored secret per user (`identity/provider/static.py:43-56`, values must be
  unique, `:52-54`): 1000 clients would mean 1000 secrets. A bring-your-own provider is a dotted path in
  `identity.provider.type` (`identity/provider/factory.py:61-63`, `resolve_dotted`) and reads its own settings from the provider block
  (`core/config.py:1487-1491`, `_IdentityProviderConfig`, `extra="allow"`).

## Requirements

### Project

- New top-level `benchmark/` directory, its own `pyproject.toml` (uv), not part of the `agentkernel` package.
  - Console script `ak-bench`.
  - Depends on `agentkernel` from the repo's `ak-py/` (uv path source), for `TraceStage` and `TraceLine`, so the
    harness and its CI tests always use the parser that matches the branch's log format. Data and plotting libraries
    (numpy, matplotlib) are this project's dependencies only. No cloud SDK is needed by anything in this issue.
  - Layout (one file per implementation, per #786 Hosts):
    - Split by role: `fetchers/` is the only code that calls a cloud SDK, `results/` only reads and writes files. A `core/` folder only where there
      are contracts, a `common/` folder for shared helpers that aren't contracts; neither is created empty.
    - `fetchers/core/`: `base.py` (`BaseFetcher`), one file per family with its dataclasses (`scaling.py`,
      `resources.py`, `trace.py`, `queue_depth.py`, `cost.py`), `fetcher_schedule.py` (`FetcherSchedule`). No platform folder
      (`fetchers/aws/`, ...) in this issue; they come with the AWS issues.
    - `hosts/`: `host.py` (`Host`, `Deployment`, `RunInfo`), `registry.py` (the host registry).
    - `load/`: load generator, `ClientDriver`, the WebSocket complete driver, the driver factory.
    - `run/`: `commands.py` (one class per command), `state.py` (`DeploymentState`), `step_runner.py`
      (`StepRunner`), `step_end_check.py` (`StepEndCheck`), the deployment folder runner, the run log.
    - `results/`: `common/` (results layout, keyed CSV, percentiles); `csv/`, the per-step CSV generators
      (per-request, per-window, `scaling_columns.py`, `resource_columns.py`);
      `metadata.py`; `graphs/` (step and cost graphs, and `FetcherGraphs`, which picks the graphs `post-run` draws).
    - `app/`: the benchmarked AK app with the mock agent, a separate uv project with its own `pyproject.toml`
      (like `e2e/app/`), since it is deployed and the harness is not. One Python code base for every host.
    - `app/deploy/<platform>/<host>/<mode>-<message-type>/`: one deployment folder per host × mode × message type (e.g.
      `aws/lambda/async-complete/`), holding its Terraform files, `deploy.sh` and `destroy.sh` (see Deployment folders).
      The real folders come with the AWS issues; this issue adds a mock one for the tests.
    - `tests/`: mirrors `ak_bench/`; plus the mock host, mock fetchers, mock deployment folder, local mock WebSocket
      server and recorded CSV fixtures.
- Every component is a class with one responsibility; module-level functions only for small stateless helpers
  (e.g. percentile computation), each justified in `spec.md`.

### Configuration (`ak-bench.yaml`)

- Its own config file, not `AKConfig` (departure from the config-reuse house pattern already accepted in #786:
  benchmark settings, not AK runtime config).
- Loaded into `BenchConfig` the way `AKConfig` is loaded (pydantic-settings' own `YamlConfigSettingsSource`, not AK's internal loader: the YAML file plus
  `AK_BENCH_`-prefixed environment variables, a `get()` singleton), with every key of the #786 example (Benchmark project) and the
  defaults listed there, plus two new keys under `step_run` (below), and no others.
- New keys for the step-end check (were fixed values in `StepEndCheck`):
  - `step_run.cooldown_poll_interval_s`, default `10`: time between two cool-down polls.
  - `step_run.cooldown_lookback_s`, default `180`: how far back each `cooldown_checks` `fetch()` reads
    (window `(now − lookback, now)`), so sources that report per period (e.g. 1-minute metrics) still return their
    latest value.
  - Keys marked "no default" there (`step_run.throughput_latency_window_s`, renamed from `time_window_s` 2026-12-07, and
    `fetchers.default.poll_interval_s`, `>= 0`) are required;
    a missing one is a load-time error naming the key.
  - Unknown keys are refused, naming the key.
- The poll interval of the fetcher registered as `<name>` when it runs in `during_step`: `fetchers.<name>.poll_interval_s`
  when set, else the fetcher's own constructor `poll_interval_s`, else `fetchers.default.poll_interval_s`.
  - A `<name>` that no fetcher of any registered host has (e.g. a typo, `aws.ecs-api`) is refused before anything is
    deployed, naming the key and the known fetcher names. Checked against every host, so one `ak-bench.yaml` can hold
    keys for every host.
- `host_settings.<host>.max_cooldown_s`, when set, overrides `step_run.max_cooldown_s` for that host.
- `mock_agent`:
  - both `min_delay` and `max_delay` set → mock agent;
  - block left out, or neither set → real agent;
  - only one set → `deploy` refuses before deploying, naming the missing key;
  - `min_delay > max_delay` or a negative value → `deploy` refuses, naming the key.
- `hosts`, `modes`, `message_types`, `test_types`, `load_steps` stay in the config and the CLI (#786 L3: drop one side
  during implementation only if it proves redundant, and record it).

### Registries

- Host registry and driver factory: **built-in names only**, no bring-your-own (decided 2026-11-23): only the AK team
  runs the benchmark, so a new host or driver is added as a new built-in. Departure from the pluggable-by-default
  house pattern.
  - An unknown name raises an error naming the built-ins.
- Host registry: name → `Host`. No built-in hosts in this issue (`ecs` / `lambda` come with the AWS issues); the
  registry and its error are tested with a mock host registered by the tests.
- Driver factory: keyed by mode × message type; one built-in, `async` + `complete` (WebSocket complete).

### Mock agent app

- `MockRunner(Runner)` and `MockAgent(Agent)` in `benchmark/app/`, registered with the runtime like any agent. No AK
  code change.
- The delays are owned by `ak-bench.yaml` `mock_agent` (checked by `ak-bench`); `deploy` passes them to the app as
  `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` and `AK_BENCH_MOCK_AGENT_MAX_DELAY_S`. `MockRunner` reads the two variables once, at
  creation; the app has no settings class of its own.
- `run()`: `await asyncio.sleep(random.uniform(min_delay, max_delay))`, drawn per request, then returns
  `AgentReplyAny(content={"echo": <prompt>})`.
- `stream()`: the same delay, then the echo as stream events (unused by WebSocket complete; for delta later).
- No per-request state on `self`; no timing; adds nothing to the session.
- The app registers `MockAgent` only when both variables are set, otherwise its real agent.
- App config: `session.type: in_memory`, `logging.ak.level: TRACE`, queue execution, WebSocket delivery, no hooks
  configured on the agent.

### Client authentication (signed tokens)

- `BenchIdentityProvider(IdentityProvider)` in `benchmark/app/`, named in the app's config as
  `identity.provider.type: <its dotted path>`. No AK code change.
- **One auth token per user, one user per token.** A client (one simulated user with its own WebSocket
  connection) is numbered 1..N; its user (the `user id` column in the CSVs) is `bench-<N>`; its token is
  `<user>.<signature>`, where `signature` = hex HMAC-SHA256 of the user name with the deployment's signing secret.
  - The same user always gets the same token; the user name is inside the token, so a token maps to one user only.
- **Signing secret:** one random secret per deployment (at least 32 bytes), made by `deploy`.
  - Stored in the cloud's secret store, never as an environment variable on the deployed components: `deploy`
    passes it to `deploy.sh`, whose Terraform creates the secret resource (AWS: an SSM Parameter Store
    `SecureString`) and gives every component read access to it.
  - The app reads it through AK's secret capability (AWS: `secret.provider.type: aws_ssm`): the provider block names
    the key (`secret_key: AK_BENCH_AUTH_SECRET`), resolved once when the provider is built. No component may set an
    `AK_BENCH_AUTH_SECRET` environment variable, since a set variable wins over the store (`core/config.py:1411`).
  - Every component gets read access, not only the WebSocket handler: AK builds the identity provider on demand in
    other places too (`api/handler.py:84`, `IdentityProviderFactory.get()`), and this provider fails at build without its secret.
  - The load generator gets it from `state.json`, so `step` can sign tokens without redeploying.
  - It only opens a deployment that `finish` tears down, so it is not kept anywhere after the run.
- `authenticate(credential)`:
  - splits the token at the last `.` into user and signature;
  - recomputes the signature and compares it with `hmac.compare_digest` (constant time);
  - match → `Principal(subject=<user>, kind="user", provider="bench", namespace="bench")`;
  - no `.`, an empty part, or a wrong signature → `AuthenticationError`, so the connection is closed.
- A missing or empty secret is a startup error of the provider (raises when built), not a provider that refuses
  every connection.
- `TokenSigner` (harness side, in `load/`): makes `<user>.<signature>` from the secret. The app and the harness are
  separate projects, so each writes the one-line signing rule; a test checks that a `TokenSigner` token is accepted
  by `BenchIdentityProvider`.
- Each client's session id is new per step; users repeat across steps (`bench-1` in step 1 and step 10), which is fine
  because steps never overlap.

### Load generator and client driver

- `ClientDriver` ABC: `connect()` → `send(request)` → receive response events → `close()`.
  - Every driver reports the same timing events per request: sent, first chunk, complete. For a mode with no chunks,
    first chunk = complete.
  - Built-in: the WebSocket complete driver, speaking AK's WebSocket chat frame.
- `LoadGenerator` (asyncio), shared by every mode:
  - Opens all N client connections **before the step's `before` part starts** (`connect()` per client), so connect
    time is never part of latency and `before` records the idle values with the sockets already open. `before`
    starts once every connect has finished or failed. Connections stay open until the cool-down ends, then close.
  - Starts the N clients' sends at the same moment; each client has its own user identity and its own session id.
    Clients never share a user.
  - **One auth token per user, one user per token** (decided 2026-11-23): each client authenticates with exactly
    one token, the same one for its whole connection, and no other client gets a token for that user. So N clients
    = N users = N tokens.
  - Sets each `request_id` itself (unique per request) and puts it in the prompt the mock agent echoes.
  - Sending and receiving run separately; responses are matched to requests by `request_id`. A send never waits for
    a response.
    - A reply without a request id is matched by the id in its text (the echoed prompt). AK's enqueue-failure and
      agent-error replies carry neither, so they go to the connection's only in-flight request (always the case in a
      burst step). With several in flight (steady steps) they can't be attributed: logged at `WARNING`, and those
      requests show as `timeout`.
  - Records per request, on the client clock: scheduled send, sent, first chunk, complete, status
    (`ok` / `error` / `timeout`).
    - Timestamps are UTC wall-clock time (so they line up with AK's UTC trace lines); latency and every other
      duration on the client side come from a monotonic clock, so a clock adjustment during a step can't distort
      them.
  - One load-generator process runs all N clients (asyncio); "client" means one simulated user with its own
    connection, not one process.
  - After `client_timeout_s` from sent with no complete, stops waiting and records `status = timeout`.
  - A failed connect or send records `status = error` for that client's requests; the step carries on.
- Burst: each client sends one request.
- Steady: each client draws its own gaps, uniform between `min_send_interval_s` and `max_send_interval_s`
  (min = max = fixed interval), for `load_time_s` from the first send.
  - Next send = previous **scheduled** send + gap; a late send doesn't shift later ones.
  - No send is scheduled after `load_time_s`.
- Fetcher work never runs on the load generator's event loop (see Step runner), so polls don't delay sends.

### `BaseFetcher` and families

- `BaseFetcher[T]` (ABC, generic):
  - constructor: `poll_interval_s` (the host's default for it; `fetchers.<name>` in `ak-bench.yaml` overrides it, None
    = `fetchers.default`), `settle_window_s` (default 0);
  - `name`: the registered name, used in CSV column names and `fetchers.<name>` config;
  - abstract `fetch(run, deployment, start, end) -> T`: the only method a platform subclass writes; reads, stores
    nothing; synchronous;
  - abstract `store(result, results)`: written once per family;
  - `is_settled(now, start) -> bool`: not implemented on the base;
  - `fetch_and_store(run, deployment, start, end, results)`: `fetch()` then `store()`; raises an error naming the
    fetcher, the expected and the returned type when `fetch()` returned another type.
- A value the source gives per period is stored with `ts` = the end of that period (#786 Hosts); set in `fetch()`.
- Family bases, each fixing `T` and writing `store()` once:

  | Family | `T` (dataclass) | `store()` writes | `is_settled()` |
  |---|---|---|---|
  | `ScalingInfoFetcher` | `ScalingInfo` (`CountSample`s) | `scaling-samples.<fetcher>.csv` | every tier's latest `running` count == its starting count |
  | `ResourceUsageFetcher` | `ResourceUsage` (`ResourceSample`s) | `resource-usage.<fetcher>.csv` | – |
  | `TraceFetcher` | `TraceInfo` (`{request_id: {stage: ts}}`) | `stage-timestamps.<fetcher>.csv` | – |
  | `QueueDepthFetcher` | `QueueInfo` (`QueueDepth` samples) | `queue-depth.<fetcher>.csv` | every queue's latest reading has 0 waiting and 0 in flight (start unused) |
  | `CostFetcher` | `CostInfo` (`CostItem`s) | `cost.<fetcher>.csv` | – |

  - `ScalingInfoFetcher` also has `count_types` (e.g. `{"desired", "running"}`).
  - Dataclass fields as in #786 Scaling, Resource usage and Cost.
- One CSV per fetcher, `<family>.<fetcher>.csv` (2026-12-07): `store()` appends its rows without reading the file;
  a read in `after_step`, `after_all_steps` or `after_teardown` first deletes that fetcher's file (only once the read
  succeeded, so a re-run replaces instead of adding). Readers take every fetcher's file of the family, plus a shared
  `<family>.csv` from before the split for fetchers without a file of their own.
- `store()` is thread-safe (`during_step` tasks run in parallel threads).
- `FetcherSchedule`: the five lists `during_step`, `cooldown_checks`, `after_step`, `after_all_steps`, `after_teardown`; one
  fetcher object can be in several. Each list passes its own window to `fetch()`:
  - `during_step`: (last poll, now); `cooldown_checks`: (now − `cooldown_lookback_s`, now);
  - `after_step`: (step start, step end); `after_all_steps`: each step's (start, end) for a per-step fetcher,
    (deploy start, now) for a whole-run one; `after_teardown`: (deploy start, teardown end).
- `BaseFetcher.per_step` (decided 2026-12-06): a class flag, `True` by default, set by the family (`CostFetcher`:
  `False`); whether a fetcher's data belongs to one step or to the whole run. `fetch()` doesn't change.
- Which list a fetcher goes in: current value only → `during_step`; history kept longer than the run, arriving
  within minutes → `after_all_steps` (one wait for the whole run instead of one per step); arriving in hours (cost)
  → `after_teardown`; arriving late and deleted quickly (sub-minute CloudWatch metrics) → `after_step`.
- `FetcherSchedule.in_step_lists(family)`: the per-step fetchers of a family in the step lists and
  `after_all_steps`, so the step CSVs and graphs lay out columns for fetchers read at the end of the run.
- `FetcherSchedule.validate(host)`, run before anything is deployed and before each step (not on teardown, so a changed
  host never blocks `finish`); refuses the host, naming the host and the fetcher, when:
  - a fetcher in `cooldown_checks` doesn't override `is_settled()`;
  - a `ScalingInfoFetcher` in `cooldown_checks` doesn't have `"running"` in `count_types`;
  - two distinct fetchers share a `name` (rows are keyed by name);
  - a whole-run fetcher (`per_step = False`) is in `during_step`, `cooldown_checks` or `after_step`, which only get
    one step's range.
- A fetcher that raises in a storing list leaves its columns empty, writes a run-log entry (fetcher, list, error),
  and the run carries on. This includes the wrong-type error from `fetch_and_store()`.

### Deployment folders, deployment and hosts

- **No deployer class** (decided 2026-11-23, replaces #786's `Deployer` ABC): deploying is the job of the deployment
  folder's scripts. `deploy` picks `app/deploy/<platform>/<host>/<mode>-<message-type>/` and runs its `deploy.sh`; `finish`
  runs its `destroy.sh`. A missing folder or script is refused before anything runs, naming the path.
- Script contract, the same for every folder:
  - inputs as environment variables of the script process: `AK_BENCH_DEPLOYMENT_ID` (the tag value
    `<run-id>-<host>-<mode>-<message-type>`), `AK_BENCH_AUTH_SECRET`, `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` /
    `AK_BENCH_MOCK_AGENT_MAX_DELAY_S` (only for the mock agent), `AK_BENCH_HOST_SETTINGS` (JSON of
    `host_settings.<host>`'s extra keys, without `max_cooldown_s`; also the name of `BenchConfig`'s env var for
    `host_settings`, so don't leave it exported in the shell that runs `ak-bench`), `AK_BENCH_OUTPUT` (where `deploy.sh` writes its result);
  - `deploy.sh` writes `deployment.json` to `AK_BENCH_OUTPUT`: `endpoint` (URL), `resources` `{tier: ids}`,
    `queues` `{"input": ids, "output": ids}`, `logs` `{component: source}`, `settings` (the host values for
    `run-metadata.json`);
  - exit code 0 = done; anything else = failed (see Commands and state);
  - Terraform state is kept per deployment id (e.g. a workspace named after it), so two deployments of the same
    folder never share state.
- `Deployment` dataclass, read from `deployment.json`: `endpoint` (URL only; tokens come from Client
  authentication), `resources`, `queues`, `logs`, `settings`; saved in `state.json` and read back unchanged.
- `Host` dataclass: `platform`, `fetchers` (`FetcherSchedule`). The harness never branches on host kind.
- The harness imports no cloud SDK; it only runs the scripts and reads `deployment.json`.

### Step runner (`StepRunner`)

- Runs one step: connect → `before` → `load` → `cool-down` → wait + fetch (#786 Step timeline, with the client
  connections opened first; see Load generator). The step start (and its graphs' time axis) is the start of `before`.
- `before` lasts `before_window_s`; live tracking starts at its start.
- Live tracking: one background task per `during_step` fetcher, from the start of `before`:
  - `fetch_and_store(last successful poll, now)` every `poll_interval_s`, start to start (the read's own time counts towards the
    interval), each in a worker thread (a failed poll's interval is read again by the next one);
  - at step end: stop flag, one last `fetch_and_store`, then any task not done within 30 s is cancelled.
- Starting values: at the end of `before`, one plain `fetch()` per `cooldown_checks` fetcher, kept in memory, nothing
  stored. A failed read here = no starting value; that fetcher's check is not met until the maximum cool-down.
- `load`: the load generator runs the test type. `t_load_up` = first send; `t_load_down` = end of load (steady: when
  `load_time_s` is up, i.e. `t_load_up` + `load_time_s`; burst: last response or timeout).
- `cool-down`: runs `StepEndCheck` every poll until it passes or the maximum is reached.
- After the step, only when `after_step` has fetchers: wait `after_step_wait_s`, then
  `fetch_and_store(step start, step end)` once per `after_step` fetcher.
- At the end of each step with at least one timed-out request, a `WARNING` in the run log: "responses for `<count>`
  requests were not received within the timeout of `<client timeout>`". Log only.
- Then writes the step's CSVs and `step-metadata.json`, and releases the deployment lock.

### Step-end check (`StepEndCheck`)

- Runs every `cooldown_poll_interval_s`; the step ends when every check holds in the same poll, checked in order, a later check
  only once the earlier ones hold:
  1. built in, always first: every request of the step has a response or timed out;
  2. each `cooldown_checks` fetcher in list order: `fetch()` + `is_settled(now, start)`; nothing stored.
- `settle_window_s`: `is_settled()` must have held in every poll of the last `settle_window_s` (0 = this poll only).
- A read that raises or returns no value = not met in this poll, a run-log entry, and restarts that fetcher's settle
  window.
- Empty `cooldown_checks`: the step ends once every request is settled.
- Maximum cool-down (from `t_load_down`, `max_cooldown_s` with the host override): the step ends anyway and records
  `cooldown_max_reached = true`.
- Only decides when the step ends; never changes load or deployment.

### Commands and state

- One class per command (`Deploy`, `Step`, `AfterAllSteps`, `Plot`, `Finish`, `PostRun`, `Run`); `Run` calls the others.
- `DeploymentState` reads / writes `state.json`: the `Deployment`, the load steps, step windows, the deployment lock,
  deploy start and teardown time.
- **One command at a time per deployment** (decided 2026-11-25): `deploy`, `step`, `after-all-steps`, `plot`, `finish`
  and `post-run` each hold the deployment lock in `state.json` (process id + machine) while they work, and release it on every exit
  (done, error, Ctrl-C). Another command on the same deployment is refused while a live process holds it, so e.g.
  `finish` can't tear down under a running step, and a step can't start on a deployment being torn down. A lock whose
  process is gone on the same machine is stale and taken over, with a run-log entry. `run` holds no lock of its own;
  each command it calls takes and releases it.
- `deploy --host --mode --message-type [--run-id] [--build-ak-local]`:
  - `--build-ak-local` deploys agentkernel built from the ak-py working tree instead of PyPI (#786 Deployment
    folders); `run` takes it too and passes it to every deploy;
  - new run id unless `--run-id`; refuses a host × mode × message type that already has a deployment in that run;
  - checks the `mock_agent` rules, `FetcherSchedule.validate()` and the deployment folder before deploying;
  - makes the signing secret, runs `deploy.sh`, reads `deployment.json`;
  - writes `run-metadata.json` and `state.json`; prints the deployment id `<run-id>-<host>-<mode>-<message-type>`;
  - if `deploy.sh` fails, runs `destroy.sh` for what it may have created, records the failure in the run log, and
    exits with an error.
- `step --deployment --test-type steady|burst --step <N> [--replace]`:
  - `--step` must be one of the load steps saved in `state.json`;
  - `step --deployment <id> --force-unlock` (decided 2026-11-23) clears a lock held from **another machine**, which
    this machine can't check: it prints who held the lock and since when, asks for confirmation (`--yes` skips the
    prompt), clears it, writes a run-log entry, and runs no step. Documented in the command's `--help` and in
    `benchmark/README.md` (when to use it: only once the command on the other machine is known to be dead);
  - refuses an existing step folder unless `--replace` (which replaces the folder);
  - writes the fetchers' raw files, `client-requests.csv` and `step-metadata.json`, not the step CSVs (decided
    2026-12-06: `plot` builds them; see Results and graphs);
  - no warm-up option, and `run` runs no warm-up step (decided 2026-11-23); if a run needs one, it's added by hand
    to the run script (#786 Selecting what to run).
- `plot --deployment` or `--run-id`: for each step so far, builds `per-request.csv` and `per-time-window.csv` from
  the files in its folder, then draws its graphs into the same `graphs/` folders (decided 2026-12-06):
  - a step folder with `client-requests.csv` and `step-metadata.json` gets its CSVs built (replaced, never merged,
    so a rebuild keeps no row or column of an earlier one); one with only `per-request.csv` (made before this
    change) is drawn from the CSVs it has; any other is skipped with a run-log line;
  - a step whose CSVs fail to build is logged as an `ERROR` naming the step, and the other steps go on (as a
    failing graph does).
- `after-all-steps --deployment` (decided 2026-12-05, per-step reads 2026-12-06); refuses a deployment already torn
  down, then:
  1. waits what is left of `after_all_steps_wait_s` since the last step ended (since the deploy started if no step
     ran), in `run` and by hand alike; no wait without `after_all_steps` fetchers. The wait runs under the deployment
     lock, so Ctrl-C during it is handled like any other Ctrl-C (`WARNING` with the `finish` command, lock released);
  2. for each step in `state.json`, runs every per-step `after_all_steps` fetcher over that step's (started, ended)
     into its step folder, so the next `plot` fills the step CSVs; a step folder without `client-requests.csv` is
     skipped with a run-log line;
  3. runs every whole-run fetcher once over (deploy start, now) into the deployment folder;
  4. records `after_all_steps_at` in `state.json`.
  Can be run again (after `step --replace`, say): it re-reads every step, each fetcher's file replaced by its new read. Runs before `plot`.
- `plot` and `finish` warn, never refuse, naming the steps `after-all-steps` hasn't read yet (ended after
  `after_all_steps_at`, or all of them when it isn't set), only when the host has per-step `after_all_steps`
  fetchers. `finish` warns before tearing down, since teardown can delete what `after-all-steps` reads.
- `finish --deployment`: runs `destroy.sh`, records the teardown time, prints whether `post-run` is needed
  (non-empty `after_teardown`). It reads no data and draws no graphs. A `destroy.sh` failure is recorded in the run
  log and `finish` exits with an error, so the person knows resources may be left running.
- `post-run --deployment` or `--run-id`: runs `after_teardown` for (deploy start, teardown end), fills its CSVs, then
  draws only those fetchers' graphs (a fetcher family → graph map; today cost → `cost-by-service.png`; a fetcher with
  no graph is logged and nothing is drawn for it); can be run again (each fetcher's file replaced by its new read).
- `run [--host] [--mode] [--message-type] [--steps] [--build-ak-local]`: each list flag repeatable, default the config's
  list, else all; every `--steps` value checked
  against `load_steps` before anything is deployed; then per host × mode × message type: deploy → steps in the default
  order (steady N, then burst N, then the next N, for the configured test types) → after-all-steps (with its wait)
  → plot → finish.
- **Failures never leave a deployment running unnoticed** (decided 2026-11-23):
  - `run` (decided 2026-12-05): a failed step, after-all-steps or plot stops the run and tears nothing down, so the
    deployment can be looked at; the error (`RunStopped`) and a run-log `ERROR` print
    `ak-bench finish --deployment <id>` to tear it down. A failed `deploy.sh` still runs `destroy.sh` (inside `deploy`).
    Risk: the resources keep running, and costing, until someone runs `finish`;
  - **Ctrl-C ends only the current command** (decided 2026-11-26): it tears nothing down (`destroy.sh` is not started,
    the teardown time stays unset), releases the deployment lock, leaves `state.json` whole, writes a run-log `WARNING`
    naming the deployment id, saying its resources may still be running and that `ak-bench finish --deployment <id>`
    tears them down (not for a deployment already torn down), and exits with 130. `run` stops at once and runs `finish`
    for no deployment. Ctrl-C during `deploy.sh` still leaves the deployment in `state.json` (id, auth secret, deploy
    inputs), so a later `finish` runs `destroy.sh` for it.
  - every command releases the deployment lock on every exit (done, error, Ctrl-C); a failed step leaves its partial
    folder.
- `run.log` per run (`results/<run-id>/run.log`); every command appends to it.
- `run-metadata.json` (from `deploy`, host values from `deployment.json` `settings`, a missing value stays empty) and
  `step-metadata.json` (per step) carry the fields in #786 Run flow → Run metadata.

### Results and graphs

- Folder layout `results/<run-id>/<platform>/<host>/<mode>/<message type>/<test type>/step-<N>/` (#786 Results):
  - `step-<N>` zero-padded to the digits of the largest load step saved in `state.json`;
  - only what ran gets a folder.
- Percentiles: p0 / p25 / p50 / p75 / p99 / p100 only, numpy `method='linear'`, over requests (never per worker
  first).
- Every source writes only its own raw file as soon as it has its data; only `plot` joins them into the step CSVs
  (decided 2026-12-06), so it doesn't matter when a fetcher's data arrives, and `plot` run again rebuilds the CSVs
  with any newer data.
  - `client-requests.csv`, written by `step`, one row per request: request id, session id, user id, scheduled send,
    sent, first chunk, complete, latency (worked out by the step from the monotonic clock), status, settled (when it
    ended as an error or timeout), error text.
  - `plot` lays out the windows from the step's own `step-metadata.json` (step times, `throughput_latency_window_s`, or
    `time_window_s` for a step recorded before the rename, poll intervals), not from the current `ak-bench.yaml`, which can change between steps.
  - The client times in `client-requests.csv` and the step times in `step-metadata.json` are saved to the
    microsecond (every other file keeps milliseconds), so `plot` puts each request in the same window as the step's
    own clock would, and the client-side stage durations keep the client's precision.
- `per-request.csv`: request id, session id, user id, scheduled send, sent, first chunk, complete, latency
  (`complete − sent`), status, raw stage timestamps, one `<STAGE>_s` per request-path `TraceStage` (not
  `RESPONSE_POLL_START` / `RESPONSE_FOUND`) plus `CLIENT_RECEIVED_s`.
  - Duration = previous request-path stage → this stage; `CLIENT_RECEIVED_s` = `RESPONSE_DELIVERED` → complete;
    empty when either point is missing.
- `per-time-window.csv`, one row per window start (windows of `throughput_latency_window_s` from the step start) and
  one per reading time, keyed by `ts`: `ts`, `window_start` (window rows only), step part, Tx, Rx, errors, timeouts,
  latency percentiles of requests completed in the window (window rows only), each queue's depth, worker counts per
  tier × count type × fetcher (e.g. `runner.running.aws.ecs_api`), CPU / memory per tier × metric × stat × fetcher.
  - Every value is stored and drawn at the time it describes (decided 2026-12-07, replaces the carry-forward): a
    point reading on the row at its `ts`, a span value (`period_s`) on the row at its period start, clipped to the
    step start; nothing carried forward; the workers' values combined per row.
- Raw fetcher files in the step folder, written by the family `store()` and read by the collectors:
  - `scaling-samples.<fetcher>.csv` (`ts, tier, count_type, value, fetcher`);
  - `queue-depth.<fetcher>.csv` (`ts, queue, waiting, in_flight, fetcher`);
  - `stage-timestamps.<fetcher>.csv` (`request_id, stage, ts`);
  - `resource-usage.<fetcher>.csv`: raw samples, long form (`ts, tier, worker, metric, stat, value, fetcher`).
- No `summary.csv`, no derived scaling numbers, no time to answer all N and no graphs comparing the steps (decided
  2026-11-25): #786 moved them to its "Later: summary CSV and graphs comparing the steps" section. The per-step
  CSVs and graphs are enough for now.
- Graphs (PNG), as listed in #786 Graphs, with its drawing rules:
  - per step: `01-stage-times`, `02-stage-breakdown`, `03-timeline`, `04-every-request` (steady only),
    `05-resource-usage`;
  - billed cost per run by service (`results/graphs/cost_graph.py`), drawn when `cost.<fetcher>.csv` exists.
  - A graph whose data is all empty (e.g. no CPU source) is still drawn with empty panels, not skipped.

### Testing

- All tests run without a cloud account: a mock deployment folder (scripts that write a `deployment.json` pointing
  at the local mock server), mock fetchers of each family, a mock host, a local mock WebSocket server that echoes by
  `request_id` with a set delay (and can drop replies).
- Covered (the issue's acceptance criteria):
  - a full deploy → step → after-all-steps → plot → finish → post-run cycle against the mock host;
  - burst sends one request per client, all N at once; steady follows the scheduled-send rule;
  - step-end order, settle window, failed read restarting the window, max cool-down, stale-lock takeover, `--force-unlock`;
  - `FetcherSchedule.validate()` refuses an invalid host before deploy;
  - a failing fetcher → empty columns, run-log entry, run carries on;
  - the missing-responses `WARNING`;
  - `step` refusals (existing folder without `--replace`, step not in saved load steps, concurrent step);
    `run --steps` refuses an unknown value before deploying;
  - `store()` replaces a row with an existing key;
  - every CSV and every phase 1 graph produced from recorded data;
  - `MockRunner` delay bounds, echo content, and mock-vs-real selection;
  - `BenchIdentityProvider`: a signed token gives its user; a changed user name, a changed signature, a token without
    `.` and an unsigned token are refused; a missing secret fails at build; `TokenSigner` gives the same token for the
    same user every time;
  - connections are opened before `before` starts, and a failed connect records `status = error`;
  - a `run` whose step, after-all-steps or plot fails tears nothing down and names the `finish` command; teardown
    runs when `deploy.sh` fails; Ctrl-C in `deploy`, `step` and `run` starts no
    `destroy.sh`, releases the lock, leaves the teardown time unset, logs the `WARNING` and exits with 130; `finish`
    tears down a deployment whose `deploy.sh` was interrupted; the deployment lock is released on a failed command,
    and every command is refused while another holds it;
  - an unknown `fetchers.<name>` key and a missing deployment folder are refused before anything runs.
- The harness and app tests run in CI: two steps in `.github/workflows/test-reusable.yaml` (called by `test.yaml` on
  every PR and push to `develop`) run `uv run pytest` in `benchmark/` and in `benchmark/app/`. Only the cloud-free
  tests; no benchmark run.

## Non-goals

- Real deployment folders and fetchers, and the `ecs` / `lambda` host entries (AWS issues).
- WebSocket delta and `rest_async` drivers (later; new driver class + factory branch, no harness change).
- Any AK change (the `TRACE` level and trace points are #911).
- Running the benchmark itself in CI (only the harness and app tests run there).
- Everything #786 lists as a non-goal (flagging, early stops, load-generator health, cross-host graphs, ...).
- The summary CSV and the graphs comparing the steps (#786 Later; may be added later, after all the step runs and
  before `plot`).

## Open questions

Resolved 2026-11-23: O1 (connect before `before`), O4 (raw file names), O5 (two new `step_run` keys with defaults),
O6 (`benchmark/app/` as its own project), O7 (harness tests in the test workflow), O3 (no bring-your-own driver:
built-ins only), O2 (signed tokens, one per user; see Client authentication); written into the requirements above.

Resolved 2026-11-25: O8 (the app's tests run in CI too: a running benchmark would not catch a mock agent with wrong
delays, only a crashing one); written into Testing above.
