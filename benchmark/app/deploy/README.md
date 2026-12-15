# Deployment folders

One folder per host × mode, at `<platform>/<host>/<mode>/` (for example
`aws/lambda/websocket/`), where `<platform>` is the host's `platform` in its `HostRegistry` entry.
`ak-bench deploy` picks the folder and runs its scripts; the harness does not check what a script does inside.

```
deploy/
├── aws/
│   ├── modules/                 # Terraform modules shared by every AWS host (when one exists)
│   ├── lambda/
│   │   ├── modules/
│   │   │   └── lambda_insights/ # the Lambda Insights layer ARN per region, for every lambda folder
│   │   └── websocket/           # a deployment folder
│   └── ecs/
│       └── websocket/           # a deployment folder
├── gcp/
└── azure/
```

Files a host's folders share go in that host's folder (`aws/lambda/`); files every host on a platform shares go in
`<platform>/modules/`. Only the `<mode>/` folders are deployment folders.

## Files

| File | Required | Purpose |
|---|---|---|
| `deploy.sh` | yes | Packages and deploys [the app](../), then writes `deployment.json` |
| `destroy.sh` | yes | Tears down everything `deploy.sh` created |
| entry files | as the host needs | One per tier: the host's entry point, and only the agent runner's does `import agent` (registers the agent) first (Lambda: `handler = ServerlessAgentRunner.handle`, ...; ECS: `AgentRunner.run`, `AWSWebsocketAPI.run()`) |

Both run as `bash <script>` with the folder as the working directory, stdout / stderr shown to the user, and no
timeout. A non-zero exit code is a failure. If `deploy.sh` fails, the harness runs `destroy.sh` to clean up. On
Ctrl-C during `deploy.sh` it runs nothing; a later `ak-bench finish` runs `destroy.sh` with the same inputs. So
`destroy.sh` must cope with a partial deployment, and must not need `deployment.json`.

## Inputs (environment variables)

Both scripts get the same variables, on top of the caller's environment:

| Variable | Value |
|---|---|
| `AK_BENCH_DEPLOYMENT_ID` | `<run-id>-<host>-<mode>`; name every cloud resource and the Terraform state after it, so two deployments never collide |
| `AK_BENCH_AUTH_SECRET` | The token signing secret for this deployment. Empty for a `destroy.sh` run after a finished teardown |
| `AK_BENCH_HOST_SETTINGS` | JSON of the keys of `host_settings.<host>` in `ak-bench.yaml` other than `max_cooldown_s`, `{}` when absent. Every other `AK_BENCH_*` variable of the caller's shell is dropped before the script runs |
| `AK_BENCH_OUTPUT` | The deployment's results directory; `deploy.sh` writes `deployment.json` here |
| `AK_BENCH_BUILD_AK_LOCAL` | `true` with `--build-ak-local`, else `false`: where `deploy.sh` takes agentkernel from (see Rules) |
| `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `AK_BENCH_MOCK_AGENT_MAX_DELAY_S` | Only with the mock agent; pass both to the app unchanged |

## Output: `$AK_BENCH_OUTPUT/deployment.json`

Written by `deploy.sh` on success. A missing or unreadable file is a failure.

| Field | Meaning |
|---|---|
| `endpoint` | The URL clients connect to |
| `resources` | What the host's fetchers read for scaling and resource usage (service / cluster names, ...) |
| `queues` | The transport's queues, for the queue depth fetcher |
| `logs` | Where the app's `TRACE` lines are written, for the trace fetcher |
| `settings` | Host settings as deployed, recorded in the run metadata. The #786 run-metadata fields go under `region`, `tiers` (per tier: worker size, min / max workers, autoscaling), `transport`, `session_store`, `resource_usage` and `front_door`; a missing one is recorded as `null`, other keys are recorded as given |

## Rules

- **Terraform state per deployment id.** Keep state keyed by `AK_BENCH_DEPLOYMENT_ID` so `destroy.sh` removes exactly
  what its `deploy.sh` created.
- **The auth secret goes into the cloud's secret store, never onto a component's environment.** Store
  `AK_BENCH_AUTH_SECRET` in the host's secret store (on AWS: SSM, with `secret.provider.type: aws_ssm` in the app's
  config) and let the app resolve it from there. **No component may set an `AK_BENCH_AUTH_SECRET` environment
  variable**: an environment variable wins over the store in Agent Kernel's secret resolution, so it would bypass the
  store.
- **agentkernel is installed the way the examples do.** With `AK_BENCH_BUILD_AK_LOCAL=false`, the PyPI release
  pinned in `benchmark/app/pyproject.toml` (`agentkernel==<version>` in `dependencies`). With `true`,
  rebuild `ak-py/dist` from the working tree first (`rm -rf dist && uv build` in `ak-py`), pin `agentkernel` to the
  built wheel's version (so a higher PyPI release can't win), install with `--find-links <ak-py>/dist
  --upgrade-package agentkernel --reinstall-package agentkernel`, and fail if the package's `agentkernel` folder
  differs from `ak-py/src/agentkernel`.
  Never install from the app's path source for ak-py: uv reuses a cached build of it.
- **Host-specific config belongs to the folder.** Transport, secret provider, `secret.prefix` and deployment blocks
  are set here (environment variables or the folder's own config), not in the app's `config.yaml`.
