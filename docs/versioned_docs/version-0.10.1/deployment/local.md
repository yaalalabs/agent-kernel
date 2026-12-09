---
sidebar_position: 2
---

# Local Deployment

:::warning Direct mode is removed in a later release
A later release of Agent Kernel runs every agent behind a queue: direct mode, the `queue_mode`
Terraform variable, `RESTAPI.run()` and `IOHandler` are removed. See
[Migrate to queue mode](https://kernel.yaala.ai/docs/next/deployment/migrate-to-queue-mode).
:::

Run Open Agent Kernel locally for development and testing.

## CLI Mode

The simplest way to run agents locally:

```python
from agentkernel.cli import CLI

if __name__ == "__main__":
    CLI.main()
```

Run:

```bash
python my_agent.py
```

### Running as an authenticated caller

With an `identity` block in `config.yaml`, give the CLI a credential for the configured provider,
either as `--token <credential>` or in the `AK_CLI_TOKEN` environment variable (used when `--token`
is absent). Prefer the variable: it keeps the credential out of `ps` and your shell history. The
token is authenticated once, when the CLI starts, and that principal runs every prompt of the
session; a token the provider refuses exits with `Authentication failed: <reason>`. Without a token
the CLI runs as the anonymous principal, and without an `identity` block a token is ignored with a
warning. See [Identity and Access](../advanced/identity-and-access.md).

```bash
export AK_CLI_TOKEN="$ALICE_TOKEN"   # the value a static provider entry resolves, or an OIDC access token
python my_agent.py
```

`--token` is matched exactly (no abbreviations such as `--to`), so the script embedding the CLI can
keep flags of its own.

## CLI Features

- Agent selection
- Session management
- Conversation history
- Error display

## REST API Mode

Run as a local API server:

```python
from agentkernel.api import RESTAPI

if __name__ == "__main__":
    RESTAPI.run()
```

Run:

```bash
python my_agent.py
```

Test with curl:

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "agent": "general",
    "prompt": "Hello!",
    "session_id": "test-123"
  }'
```

### How it executes: the in-process queue pipeline

`RESTAPI.run()` boots OAK's [queue execution
pipeline](../architecture/overview#the-queue-execution-pipeline) with the default `in_memory`
transport: all five pipeline components run as threads in this one process:

```mermaid
graph LR
    C[curl / client] --> RH[rest-api thread<br/>RequestHandler]
    RH --> IQ[/in-memory<br/>input queue/]
    IQ --> AR[agent-runner threads<br/>Runtime.run]
    AR --> OQ[/in-memory<br/>output queue/]
    OQ --> RSH[response-handler thread]
    RSH --> RS[(in-memory<br/>response store)]
    RS -.->|reply| RH

    style RH fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style AR fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style RSH fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

You get the production queue semantics locally: per-session FIFO ordering with parallel
sessions, bounded retry with a permanent-failure error path, and request deduplication: with
zero backing services, and the same wire responses as before. The same app moves to a durable
broker (SQS on AWS; Pub/Sub on GCP; Kafka/NATS on-prem or Kubernetes via the
[Helm chart](./onprem-kubernetes)) purely by configuration. See the
[Queue Mode Guide](../advanced/queue-mode-guide#running-queue-mode-locally-in_memory) for the
config knobs and
[`examples/api/openai`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/openai)
for curl walkthroughs of all three modes.

### Async REST locally

Set `execution.mode: rest_async` (or `AK_EXECUTION__MODE=rest_async`) for accept-then-poll:
`POST /api/v1/chat` returns a `request_id` immediately, and
`GET /api/v1/chat?request_id=...` retrieves the reply once (subsequent polls return 404).
Previously an AWS-only mode, now identical locally.

### Streaming locally

Set `execution.message_type: delta` in `config.yaml` (or `AK_EXECUTION__MESSAGE_TYPE=delta`), with `execution.mode` unset or `rest_sync`, and the same endpoint returns a Server-Sent Events stream of token chunks, handy for testing streaming UIs locally. See [REST API: Streaming](../api/rest-api#streaming).

## Configuration

```bash
# Log level
export AK_LOGGING__AK__LEVEL=DEBUG

# Session storage
export AK_SESSION__TYPE=in_memory

# Port (API mode)
export AK_API__PORT=8000
```

## Development Workflow

1. **Write agent code**
2. **Test in CLI** - `python my_agent.py`
3. **Test API locally** - `python my_agent.py --mode api`
4. **Deploy to cloud** when ready
5. **Optionally create docker image** (Refer to `containerized` examples)

## Best Practices

- Use CLI for rapid iteration
- Test with API mode before deployment
- Use in-memory sessions for development
- Enable DEBUG logging during development
