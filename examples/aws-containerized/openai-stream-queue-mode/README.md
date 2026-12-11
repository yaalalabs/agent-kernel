# Open Agent Kernel running OpenAI Agents SDK based agents in AWS ECS over WebSocket (queue mode, streaming)

This package demonstrates Open Agent Kernel's queue-based, scalable containerized architecture
exposed over a **WebSocket API with `websocket_streaming`** — the agent's reply is delivered
token-by-token as a sequence of `STREAM_CHUNK` messages instead of one final `CHAT_RESPONSE`.

- `openai-websocket` (direct WebSocket mode, `websocket`) — see that example for the auth/wire-protocol
  basics of non-streaming WebSocket mode
- `openai-stream` (direct WebSocket mode, `websocket_streaming`) — see that example if you don't need
  the Agent Runner to scale independently of ingress; same wire protocol, single ECS service
- `openai-websocket-scalable` (queue-based WebSocket mode, `websocket`) — see that example for the
  two-image / autoscaling pattern this one reuses unchanged

Chat frames are enqueued to SQS and processed by a separately-scalable Agent Runner service, same
as `openai-websocket-scalable` — the only difference is a streaming `execution.mode` in `config.yaml`
(and `execution_mode = "websocket_streaming"` in `deploy/main.tf`): the agent's reply is delivered as a sequence
of `STREAM_CHUNK` messages, one per stream event, instead of a single `CHAT_RESPONSE` once the
agent finishes.

No application code changes are needed to go from complete to delta replies — both `app_rest_service.py`
and `app_agent_runner.py` are identical apart from the custom echo route (`openai-websocket-scalable`'s
`app_rest_service.py` registers one via `@AWSWebsocketAPI.register`; this one registers none); only
`config.yaml` and `deploy/main.tf` differ.

## Architecture Overview

- **REST/IO Service ECS Task** (`app_rest_service.py`, started via `AWSWebsocketAPI.run()`, which hands off to `IOHandler.run()`):
  - Thread 1: authenticates `$connect`, and on the `chat` route enqueues the request to the Input
    Queue (never runs the agent itself)
  - Thread 2 (`ResponseHandler`): polls the Output Queue and pushes each streamed chunk back
    over the originating WebSocket connection as it arrives
- **Agent Runner ECS Task** (`app_agent_runner.py`, `AgentRunner` → `StreamAgentRunner`):
  polls the Input Queue, streams the agent's reply, and sends **each chunk** — with the
  `endpoint_url` forwarded — as a separate message to the Output Queue. Scales on SQS backlog per
  task, independently of the REST/IO service.
- **SQS Queues**: FIFO input and output queues
- **DynamoDB**: session memory table + WebSocket connections table (one row per connection, keyed by the
  principal's subject with the principal stored beside it)
- **WebSocket API Gateway + ALB**: routes `$connect` / `$disconnect` / `chat` / `$default` to the
  REST/IO service via VPC Link

```
Client --(wss, ?token=...)--> WS API Gateway --> REST/IO service ($connect / enqueue chat)
                                                        |
                                                        v
                                                  Input SQS Queue
                                                        |
                                                        v
                                    Agent Runner (StreamAgentRunner, scales on backlog)
                                                        |
                                          one Output SQS message PER chunk
                                                        |
                                                        v
                                     REST/IO service's Response Handler
                                                        |
                                       one STREAM_CHUNK push PER chunk
                                                        v
                                          pushed back over the WebSocket connection
```

## WebSocket wire protocol

Connect with `wss://<endpoint>/<stage>?token=<credential>`, then send:

```json
{
  "route": "chat",
  "body": {
    "session_id": "<any client-generated id>",
    "agent": "triage",
    "prompt": "Who won the 1996 cricket world cup?"
  }
}
```

The chat frame's own HTTP response (from the WS API Gateway integration) just confirms the
request was queued — the reply arrives later as a **sequence** of pushes, one per stream event,
terminated by a chunk with `"done": true`:

```json
{"type": "STREAM_CHUNK", "event": {"type": "message_start", "message_id": "m1", "role": "assistant"}, "session_id": "..."}
{"type": "STREAM_CHUNK", "delta": "Australia", "event": {"type": "text_delta", "message_id": "m1", "content": "Australia"}, "session_id": "..."}
...
{"type": "STREAM_CHUNK", "delta": " Cup.", "event": {"type": "text_delta", "message_id": "m1", "content": " Cup."}, "session_id": "..."}
{"type": "STREAM_CHUNK", "event": {"type": "message_end", "message_id": "m1"}, "session_id": "..."}
{"type": "STREAM_CHUNK", "done": true, "session_id": "..."}
```

A client should append `delta` values in the order received (SQS FIFO ordering + `session_id` as
the message group id keeps chunks for one request in order) until it sees `"done": true`, testing for
the key rather than assuming it: every chunk carries `event`, but `delta` appears only on a
`text_delta`, so the boundary and tool-call chunks have no `delta` at all. If the
agent run fails, a single chunk with `"error": "<message>"` and `"done": true` is pushed instead —
there is no partial `error` + separate `done` chunk.

## Auth

The `$connect` handshake authenticates the `?token=` query parameter through the identity provider
named by the `identity` block in `config.yaml`, and the connection is keyed by the principal's
subject, which is how replies are routed back to the right client. The block here selects the
`static` provider with one credential mapped to the principal `demo-user`. The credential's value is
not in the file: the key `DEMO_AUTH_TOKEN` names a secret the secret capability resolves at startup,
and Terraform passes it to the container as an environment variable from `var.demo_auth_token`.
Connect with that value:

```
wss://<endpoint>/<stage>?token=<the demo_auth_token value>
```

A missing or refused token closes the connection before it opens. To validate real tokens, swap the
provider for `oidc` (Auth0, Keycloak, Okta or any other OIDC issuer), `cognito`, `entra` or
`firebase`; [`examples/aws-serverless/openai-auth`](../../aws-serverless/openai-auth/README.md)
shows an Auth0 block. No code changes: the handshake is the framework's.

## Execution mode

`config.yaml` sets `execution.mode: websocket_streaming`. There is no REST
response store in the websocket modes — replies are always pushed over the connection, never
polled.

## Agent Runner Auto Scaling

Enabled in `deploy/main.tf` via `scaling_config`, identical mechanism to
`openai-websocket-scalable`: a target-tracking policy scales the Agent Runner service on
`BacklogPerTask` (queue depth / running tasks) — note that with delta replies the Output Queue sees
many more messages per request (one per chunk instead of one per reply), so size
`backlog_target`/queue throughput accordingly. See the [containerized deployment
README](../../../ak-deployment/ak-aws/containerized/README.md#agent-runner-autoscaling) for
details on tuning `backlog_target` and cooldowns.

## Prerequisites

- AWS CLI configured with appropriate credentials
- Terraform (`1.9.5` or higher) installed
- Docker installed (for building container images)
- UV package manager installed

## Deployment Steps

1. Store the OpenAI API key in SSM Parameter Store (`<prefix>` is `prefix` in `deploy/terraform.tfvars`) and configure the deployment:
    ```bash
    aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
        --type SecureString --value "$OPENAI_API_KEY" --overwrite
    export TF_VAR_demo_auth_token=<any secret string: the token clients connect with>
    export TF_VAR_vpc_id=<VPC_ID>
    export TF_VAR_private_subnet_ids='["subnet-xxx","subnet-yyy"]'
    ```
    The deployment sets `ssm_enabled = true` and `config.yaml` selects the `aws_ssm` secret provider, so the app reads the key from SSM at startup; no secret passes through Terraform.

2. Update `deploy/terraform.tfvars` if you want different naming (`prefix`, `region`).

3. Build and deploy from the `deploy/` directory:
    ```bash
    cd deploy && ./deploy.sh          # ./deploy.sh local for a locally built agentkernel wheel
    ```

    This builds **two** separate Docker images — `dist-rest-service/` (`app_rest_service.py`) and
    `dist-agent-runner/` (`app_agent_runner.py`) — then runs `terraform apply`.

4. Note the `websocket_api_endpoint_url` and `websocket_api_stage_name` outputs, then connect to
   `wss://<websocket_api_endpoint_url>/<websocket_api_stage_name>?token=<credential>` with a WebSocket
   client of your choice and send frames per the wire protocol above.

## Cleanup

From `examples/aws-containerized/openai-stream-queue-mode/deploy/` run:

```bash
terraform destroy
```
