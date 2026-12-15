# ak-bench-app

The Agent Kernel app that `ak-bench` deploys and loads. One code base for every host; each host's deployment folder
under [deploy/](deploy/) packages and configures it.

- **Agent:** a mock agent (`MockAgent`) when both `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` and
  `AK_BENCH_MOCK_AGENT_MAX_DELAY_S` are set (by `ak-bench deploy`, from `ak-bench.yaml` `mock_agent`): it waits a random delay in that
  range and echoes the prompt, so the benchmark measures Agent Kernel rather than a model. With neither set, a real
  OpenAI agent under the same name (`bench`) that repeats the message (needs `OPENAI_API_KEY`, resolved through
  Agent Kernel's secret capability). Setting only one of the two is an error at startup.
- **Auth:** `BenchIdentityProvider` accepts only tokens of the form `<user>.<hex HMAC-SHA256(secret, user)>`, signed
  with the deployment's secret (`AK_BENCH_AUTH_SECRET`, resolved through Agent Kernel's secret capability).
- **Config:** [config.yaml](config.yaml) sets the in-memory session, `TRACE` logging, `execution.mode: websocket`
  and the identity provider. Host-specific keys come from the deployment folder.
- **Entry points:** [agent.py](agent.py) only registers the agent; it starts no server. Each deployment folder has
  its own entry files, one per tier, that hand over to the host's entry point (Lambda:
  `handler = ServerlessAgentRunner.handle`, ...; ECS: `agent_runner.py` runs `AgentRunner.run()` and
  `rest_service.py` runs `AWSWebsocketAPI.run()`). Only the agent runner's does `import agent`: the request handler
  (Lambda) leaves an agent its registry doesn't know to the runner, and the rest service (ECS) queues every chat
  frame without checking the agent.
- **Dependencies:** one [pyproject.toml](pyproject.toml) extra per tier (`request_handler`, `agent_runner`,
  `response_handler`, `ws_connection_handler` for Lambda; `rest_service` and `agent_runner` for ECS), installed by the
  deployment folder with `uv export --extra <tier>`, like the examples. Only `agent_runner` has the `openai` extra,
  and only `request_handler` and `rest_service` the `api` extra; `rest_service` also adds `python-multipart`, which FastAPI
  needs at startup for the multipart chat route AK always registers. Tests and
  local runs take `agentkernel` from this branch's `ak-py/`; a deployment takes the PyPI release pinned in `dependencies` (`agentkernel==<version>`; the path source ignores
  the pin), or with
  `--build-ak-local` from the `ak-py/` working tree.

## Test

```bash
cd benchmark/app
uv run pytest -q
```
