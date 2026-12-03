---
sidebar_position: 4
---

# AWS Containerized Deployment

Deploy agents to AWS ECS Fargate for consistent, low-latency execution.

Three topologies are supported:

| Mode | Containers | Selected by | Best for |
|------|-----------|-------------|----------|
| **Simple REST** | One (runs `RESTAPI`) | `queue_mode = false` (default) in Terraform; app entrypoint `RESTAPI.run` | Moderate traffic, simplest setup |
| **Scalable queue mode** | Two (IO container + Agent Runner service) | `queue_mode = true`, `execution_mode = "rest_sync"` or `"rest_async"` in Terraform; entrypoints `IOHandler.run` + `AgentRunner.run` (both `from agentkernel.pipeline`); `execution.queues.*` config | High throughput, long-running agents, backpressure control |
| **WebSocket mode** | One (direct) or two (queue, same split as above) | `execution_mode = "async"` in Terraform (`message_type = "delta"` for chunks) | Real-time, bidirectional, connection-based interactions |

:::note Protocol support
ECS containers serve JSON REST by default. **SSE event streaming** (`execution.mode: rest_sync` with `execution.message_type: delta`) is available in the **Simple REST** topology (single container running `RESTAPI`) with streaming-capable frameworks. It is also available in **queue mode**, where the gateway is a REST API with `responseTransferMode: STREAM` rather than an HTTP API that buffers; queue-mode SSE needs a Redis or Valkey response store, because DynamoDB cannot stream chunks. **WebSocket mode** is also available on ECS via a WebSocket API Gateway (see [WebSocket Mode](#websocket-mode) below) as `execution_mode = "async"` with either `message_type = "complete"` (one `CHAT_RESPONSE` push per reply, the default) or `message_type = "delta"` (one `STREAM_CHUNK` push per stream event). `execution_mode = "stream"` was removed and fails at `terraform plan`; use `execution_mode = "async"` with `message_type = "delta"`.
:::

## Simple REST Architecture

A single ECS service runs the built-in FastAPI server; request handling and agent execution happen in the same container.

```mermaid
graph TB
    A[User] --> B[API Gateway]
    B --> LB[Application Load Balancer]
    LB --> C[ECS Service]
    C --> D[Fargate Task 1]
    C --> E[Fargate Task 2]
    C --> F[Fargate Task N]

    D --> G["OAK<br/>RESTAPI + ChatService + Runtime"]
    E --> G
    F --> G

    G --> H[(Redis / Valkey<br/>ElastiCache)]
    G --> I[(DynamoDB)]

    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

**Entrypoint (`app.py`)**:

```python
from agentkernel.api import RESTAPI
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

runner = RESTAPI.run

if __name__ == "__main__":
    runner()
```

## Prerequisites

- Docker installed
- AWS CLI configured
- ECR repository created
- Open Agent Kernel (OAK) with AWS extras

## Deployment

Refer to [example ECS implementation](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/crewai) which leverages OAK's [terraform module](https://registry.terraform.io/modules/yaalalabs/ak-containerized/aws) for ECS deployment.

The module is provider-agnostic: it does not configure the `aws`/`docker` providers itself, so your root `main.tf` must configure them and pass them into the module explicitly:

```hcl
provider "aws" {
  region = var.region
}

# Docker authenticates against ECR to push the images this module builds
data "aws_caller_identity" "current" {}
data "aws_ecr_authorization_token" "token" {}

provider "docker" {
  registry_auth {
    address  = format("%v.dkr.ecr.%v.amazonaws.com", data.aws_caller_identity.current.account_id, var.region)
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}

module "containerized_agents" {
  source    = "yaalalabs/ak-containerized/aws"
  version   = "0.8.1"
  providers = { aws = aws, docker = docker }

  # ... other configuration
}
```

See the [ak-aws/containerized module docs](https://github.com/yaalalabs/agent-kernel/tree/develop/ak-deployment/ak-aws/containerized#providers) for details.

## Scalable Queue Mode

For high-throughput or long-running agents, use the two-container queue architecture.
The IO container and the Agent Runner are separate ECS services sharing SQS FIFO queues, so request ingestion and agent execution scale independently.

```mermaid
graph LR
    A[Client] --> B[API Gateway]
    B --> C[ALB]
    C --> D["IO Container<br/>(IOHandler)"]

    D -->|"enqueue (rest-api thread)"| E[/Input Queue<br/>SQS FIFO/]
    E --> G["Agent Runner container<br/>(AgentRunner)"]
    G --> F[/Output Queue<br/>SQS FIFO/]
    F -->|"response-handler threads"| D
    D --> H[(DynamoDB<br/>Response Store)]
    H -.->|poll| D

    G <--> S[(Session Store)]

    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style G fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

### Multi-Threading Design

Both containers are internally multi-threaded, managed by `ThreadRunner` (one daemon `threading.Thread` per task, gated by a semaphore, with uniform crash/shutdown handling):

```mermaid
graph TB
    subgraph IO["Container 1 - IO container (IOHandler.run, max_workers=2)"]
        T1["Thread rest-api<br/>uvicorn + RequestHandler<br/>POST /api/v1/chat · GET /api/v1/chat?request_id=..."]
        subgraph OC["Thread response-handler - ResponseHandler.start()"]
            OC1[response-handler-0]
            OC2["response-handler-1<br/>(output.no_of_consumers, default 2)"]
        end
    end

    subgraph AR["Container 2 - Agent Runner (AgentRunner.run, max_workers=N)"]
        AR1[agent-runner-0]
        AR2[agent-runner-1]
        AR3["agent-runner-N<br/>(input.no_of_consumers, default 5)"]
    end

    T1 -->|SendMessage| IQ[/Input Queue/]
    IQ -->|long poll| AR1
    IQ -->|long poll| AR2
    IQ -->|long poll| AR3
    AR1 -->|SendMessage| OQ[/Output Queue/]
    AR2 -->|SendMessage| OQ
    AR3 -->|SendMessage| OQ
    OQ -->|long poll| OC1
    OQ -->|long poll| OC2
    OC1 --> RS[(Response Store)]
    OC2 --> RS
    RS -.->|poll for request_id| T1

    style T1 fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style RS fill:#3F598A,stroke:#fff,stroke-width:2px,color:#fff
```

- Each `agent-runner-*` and `response-handler-*` thread runs an independent blocking long-poll loop (`poll → process → delete`), checking a shared `ThreadRunner.shutdown_event` between iterations.
- Consumer thread counts are configured per queue: `execution.queues.input.no_of_consumers` (default **5**, Agent Runner) and `execution.queues.output.no_of_consumers` (default **2**, IO container). These settings are ECS-only; Lambda ignores them.
- `execution.queues.batch_size` controls `MaxNumberOfMessages` per SQS receive call; it is injected by Terraform and should never be set in `config.yaml`.

**Failure and shutdown propagation**: if any consumer thread crashes, `ThreadRunner` triggers a graceful shutdown: it sets the shared `shutdown_event`, the sibling consumer threads finish their in-flight message and exit their loops, and then `os._exit(1)` is called so ECS restarts the task cleanly. The `rest-api` thread (uvicorn) never checks `shutdown_event` and is marked `awaited_on_shutdown=False`, so the drain doesn't wait on it; it is simply terminated when `os._exit(1)` fires. Per-message processing errors do **not** kill a consumer thread; the message is left undeleted and retried after the SQS visibility timeout.

### Container 1: IO container (`IOHandler`)

`IOHandler.run()` starts two peer tasks via `ThreadRunner`:

- **`rest-api` thread**: FastAPI/uvicorn serving the shared pipeline `RequestHandler` (`/api/v1/agents`, `/api/v1/chat`).
  - `POST /api/v1/chat`: validates `session_id` + `prompt`, generates a `request_id` (UUID), and enqueues to the Input Queue with `MessageGroupId = session_id` and `MessageDeduplicationId = request_id`. In `rest_sync` mode it then polls the response store for that `request_id` and returns the reply on the same connection (504 if it never arrives); in `rest_async` mode it returns `{"status": "ACCEPTED", "request_id": ...}` immediately.
  - `GET /api/v1/chat?request_id=...&session_id=...` (`rest_async` only, 404 otherwise): reads the response store by `request_id` and returns the body, or a `NOT_FOUND` error if nothing has been written yet; `session_id` is optional and used only for logging, not validated against the stored reply.
  - The IO container registers **no agents**; agent validation and execution happen only in the Agent Runner.
- **`response-handler` thread**: `ResponseHandler` spawns `execution.queues.output.no_of_consumers` (default **2**) long-poll threads on the Output Queue, each writing `{session_id, request_id, body}` records to the response store. On permanent failure (message exceeded `max_receive_count`), it writes an error record to the store so the waiting HTTP caller gets an error instead of hanging.

**Entrypoint (`app_rest_service.py`)** (no agent definitions):

```python
from agentkernel.pipeline import IOHandler

runner = IOHandler.run

if __name__ == "__main__":
    runner()
```

The REST routes authenticate through the `identity` block in `config.yaml`: the identity
dependency is bound onto every REST route before the `rest-api` thread starts (see
[Authentication](#authentication)), and `IOHandler.run(handlers=[...])` only adds REST handlers
beside the defaults. The same block authenticates the WebSocket `$connect` handshake when
[WebSocket Mode](#websocket-mode) is enabled, so one configuration covers both protocols; WebSocket
mode refuses to start without it.

### Container 2: Agent Runner (`AgentRunner`)

The shared pipeline `AgentRunner` (it dispatches to `StreamAgentRunner` for `message_type: delta` and to `RealtimeAgentRunner` for `realtime`) runs `execution.queues.input.no_of_consumers` (default **5**) independent threads, each polling the Input Queue in a blocking loop, executing the agent through the full `Runtime.run()` pipeline (hooks, guardrails, session persistence), and putting the result on the Output Queue with the same `request_id`. On permanent failure it forwards an error body to the Output Queue so the client still receives a response.

**Entrypoint (`app_agent_runner.py`)**:

```python
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner

OpenAIModule([...])  # register agents here only

handler = AgentRunner.run

if __name__ == "__main__":
    handler()
```

### Migrating from ECSAgentRunner/ECSIOHandler

The ECS-only queue classes were removed in favour of the shared pipeline classes. Container
commands, SQS message shapes and attributes are unchanged, so rolling deploys work either way.

| Removed | Use instead |
|---------|-------------|
| `ECSAgentRunner.run` (and `ECSStreamAgentRunner`, `ECSRealtimeAgentRunner`) | `AgentRunner.run` (`from agentkernel.pipeline import AgentRunner`) |
| `ECSIOHandler.run` | `IOHandler.run` (`from agentkernel.pipeline import IOHandler`) in REST modes; `AWSWebsocketAPI.run` (`from agentkernel.aws import AWSWebsocketAPI`) in WebSocket mode |
| `ECSOutputConsumer`, `AWSRestAPI`, `ECSQueueRequestHandler` | Nothing: `IOHandler.run` starts the shared `ResponseHandler` and `RequestHandler` itself |

**REST 400 error body changes shape.** A chat request refused before it reaches the queue (missing
`session_id` or prompt, or one the agent service would refuse) now returns the same body as direct mode.
`detail` is an object, not a string. Clients that read `detail` as a string must read `detail.error` instead:

| Case | Before | After |
|------|--------|-------|
| Missing `session_id` | `{"detail": "session_id is required"}` | `{"detail": {"error": "No session_id is provided in the request"}}` |
| Missing prompt | `{"detail": "prompt is required"}` | `{"detail": {"error": "No prompt provided in the request", "session_id": "..."}}` |
| Refused request | `{"detail": "<reason>"}` | `{"detail": {"error": "<reason>", "session_id": "..."}}` |

### Terraform

Enable queue mode in the `yaalalabs/ak-containerized/aws` module:

```hcl
queue_mode     = true
execution_mode = "rest_sync"   # or "rest_async"

rest_service = {
  package_path  = "../dist-rest-service"
  command       = ["python", "app_rest_service.py"]
  cpu           = 256
  memory        = 512
  desired_count = 1
}

agent_runner = {
  package_path  = "../dist-agent-runner"
  command       = ["python", "app_agent_runner.py"]
  cpu           = 1024
  memory        = 2048
  desired_count = 1
  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
}

scaling_config = {
  enabled            = true
  min_count          = 1
  max_count          = 10
  backlog_target     = 5
  scale_in_cooldown  = 180
  scale_out_cooldown = 60
}
```

For the full example see [examples/aws-containerized/openai-dynamodb-scalable](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-dynamodb-scalable).

For queue mode internals see [Queue Mode Guide](../advanced/queue-mode-guide.md).

## Scheduling (EventBridge Scheduler)

Deferred and recurring chats run on AWS EventBridge Scheduler, which delivers each occurrence as a
trigger message to the Input Queue. **Scheduling requires `queue_mode = true`**: there is no
non-queue path for it.

Two Terraform variables turn on the infrastructure, both `false` by default and fully `count`-gated:

| Variable | Description | Type | Default |
|---|---|---|---|
| `enable_scheduling` | Create the EventBridge Scheduler schedule group and the execution role Scheduler assumes to deliver triggers to the Input Queue, grant both ECS task roles `scheduler:*Schedule` + `iam:PassRole`, and inject their coordinates. Requires `queue_mode = true`. | `bool` | `false` |
| `create_dynamodb_schedule_table` | Create the DynamoDB schedule store table (partition `task_id`, no sort key, no GSI, TTL on `expiry_time`) and inject its generated name as `AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME` | `bool` | `false` |

```hcl
queue_mode                     = true
enable_scheduling              = true
create_dynamodb_schedule_table = true
```

**Terraform is only half of it.** The module injects the group, role, queue and table coordinates but
never `schedule.provider.type` or `schedule.store.type`, the same rule as `thread.type`. The
application's `config.yaml` must declare the backends:

```yaml
schedule:
  provider:
    type: eventbridge
  store:
    type: dynamodb
```

Setting the flags without that block leaves scheduling on the default `local` provider and `in_memory`
store, and the provisioned group and table sit unused with no error.

Two further consequences worth knowing:

- `enable_scheduling` flips the **Input Queue** to `content_based_deduplication = true` (an in-place
  update on an existing queue). EventBridge Scheduler cannot set a `MessageDeduplicationId`, so
  without it two occurrences carrying an otherwise identical trigger body would collapse into one
  inside the 5-minute dedup window. Application senders are unaffected: they always send an explicit
  `MessageDeduplicationId`, which takes precedence. The Output Queue is untouched.
- Both task roles get the schedule permissions: the REST service serves the `/api/v1/schedules`
  management routes (amend and cancel reach Scheduler), and the agent runner hosts the
  `create_schedule` / `update_schedule` / `delete_schedule` agent tools.

For the full example see [examples/aws-containerized/openai-schedule](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-schedule),
and for the application side see the [Scheduling guide](../advanced/scheduling.md).

## Cost Management (Spend Ledger)

[Cost management](../advanced/cost.md) needs a spend ledger when OAK checks budgets itself against a gateway that
cannot answer spend over a window (LiteLLM `end_user` with a budget the proxy does not enforce, or Langfuse). One
Terraform variable provisions a DynamoDB table for it:

| Variable | Description | Type | Default |
|---|---|---|---|
| `create_dynamodb_cost_ledger_table` | Create the DynamoDB cost spend-ledger table (partition `user_id`, no sort key, no GSI, TTL on `expiry_time`), grant the REST service and agent runner task roles `dynamodb:DescribeTable`, `GetItem` and `PutItem` on it, and inject its generated name as `AK_COST__BUDGETS__LEDGER__DYNAMODB__TABLE_NAME` | `bool` | `false` |

```hcl
create_dynamodb_cost_ledger_table = true
```

**Terraform is only half of it.** The module injects the table name but never `cost.budgets.ledger.type` or
any other `cost` field. The application's `config.yaml` must declare the ledger, with its `cost` block:

```yaml
cost:
  gateway:
    type: litellm
    base_url: https://litellm.internal.example.com
  budgets:
    default:
      amount: 5
      period: monthly
    ledger:
      type: dynamodb
```

Set the flag only together with that block: the injected table name alone creates a `cost` block with no
gateway, and every task fails at startup.

The gateway keys need no Terraform change: with `ssm_enabled = true` and `secret.provider.type: aws_ssm` they
resolve from `/ak/<prefix>/cost_gateway_api_key` (and `cost_gateway_admin_key`, or `agw_db_url` for
Agentgateway). The tiers that run agents must reach the gateway's `base_url` through the existing VPC and NAT;
open the gateway's security group to them.

Relevant outputs: `cost_ledger_table_name`, `cost_ledger_table_arn` (`null` unless the flag is set).

## Secret Resolution (SSM Parameter Store)

Application secrets such as `OPENAI_API_KEY` can be read from AWS SSM Parameter Store instead of being
passed through Terraform as environment variables. One variable, `false` by default and fully
`count`-gated, turns on the infrastructure:

| Variable | Description | Type | Default |
|---|---|---|---|
| `ssm_enabled` | Grant the ECS task roles that resolve framework credentials (the REST service; plus the agent runner when `queue_mode = true`) `ssm:GetParameter` (and nothing else) on `arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*` and inject `AK_SECRET__PREFIX = <prefix>` | `bool` | `false` |

```hcl
ssm_enabled = true
```

**Terraform is only half of it.** The module never injects `secret.provider.type`; the application's
`config.yaml` must declare the backend:

```yaml
secret:
  provider:
    type: aws_ssm
```

Terraform does not create the parameters either, so the key never passes through Terraform state. Create
each one yourself as a `SecureString` (AWS-managed `alias/aws/ssm` key), named after the key lowercased
under the prefix:

```bash
aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
    --type SecureString --value "$OPENAI_API_KEY" --overwrite
```

Do not also inject the key as an environment variable: a set, non-empty environment variable always wins
over SSM.

For the full example see [examples/aws-containerized/openai-dynamodb-scalable](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-dynamodb-scalable),
and for the application side (resolution order, caching, rotation) see the
[Secret Resolution guide](../advanced/secrets.md).

## WebSocket Mode

Set `execution_mode = "async"` to front the ECS service with a **WebSocket API Gateway**
instead of (or alongside) the REST API. Since WebSocket API Gateway only supports a
**VPC Link V1** integration, and V1 requires a Network Load Balancer target, the
`rest-service` module adds an internal NLB in front of the existing ALB whenever WebSocket
mode is enabled: the same ECS service serves both REST and WebSocket ingress.

Both queue topologies from above are supported:

- **Direct** (`queue_mode = false`): the single container authenticates `$connect`, runs the
  agent inline via `ChatService`, and pushes the reply back over the same connection.
- **Queue** (`queue_mode = true`): the same two-container split as [Scalable Queue
  Mode](#scalable-queue-mode): the IO container enqueues chat frames and its Response
  Handler pushes replies over the socket instead of writing to a response store; the Agent
  Runner is unchanged. The IO entrypoint is `AWSWebsocketAPI.run()`: with a queue configured it
  hands off to `IOHandler.run`, which pushes each reply through the API Gateway Management API
  to the message's `endpoint_url`, using the connection table `$connect` writes.

```mermaid
graph TB
    A[Client] -->|"wss://.../chat?token=..."| B[WebSocket API Gateway]
    B -->|VPC Link V1| N[NLB]
    N --> LB[ALB]
    LB --> C["ECS Service<br/>(AWSWebsocketAPI)"]

    C -->|"$connect / $disconnect"| D[(DynamoDB<br/>Connections Table)]
    C -->|"queue_mode=false: run inline"| E["ChatService"]
    C -->|"queue_mode=true: enqueue"| F[/Input Queue/]
    F --> G["Agent Runner<br/>(AgentRunner)"]
    G --> H[/Output Queue/]
    H -->|"push via PostToConnection"| C

    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

### Connection Lifecycle and Wire Protocol

1. Client connects to `wss://<websocket_api_endpoint_url>/<stage>?token=<jwt>`.
2. API Gateway routes `$connect` to the container, which authenticates the token through the
   identity provider in `config.yaml` (an `identity` block is mandatory for WebSocket mode:
   `AWSWebsocketAPI` raises `AKConfigError` without one). A missing token is a 401
   `Authentication token is required`, a refused one a 401 `Authentication failed`, and either
   rejects the socket. On success the connection is stored in the DynamoDB connections table keyed
   by the principal's subject (the table's `user_id` hash key), with the whole principal beside it.
3. The client sends JSON frames with a top-level `route` field, the API's
   `route_selection_expression` is `$request.body.route`:
   ```json
   {"route": "chat", "body": {"session_id": "...", "agent": "triage", "prompt": "..."}}
   ```
4. The framework resolves the connection's principal from `connection_id` (no re-auth per
   frame), runs the route, and pushes a reply via `PostToConnection`: `CHAT_RESPONSE` for the chat route, or
   `SYSTEM_RESPONSE` for custom routes that return a `dict`.
5. `$disconnect` removes the connection record. Unmatched route keys fall through to
   `$default`, which returns a `SYSTEM_RESPONSE` error (`"Route not found"`).

### Custom Routes

Register additional routes beyond the built-in chat route with `AWSWebsocketAPI.register`:

```python
from agentkernel.aws import AWSWebsocketAPI

@AWSWebsocketAPI.register("status")   # bare route name: no leading slash, no HTTP verb
async def status(ctx: dict) -> dict:
    # ctx = {"message": <raw JSON body>, "principal": <Principal>}: no BaseRequest schema imposed;
    # the principal is the one the $connect handshake authenticated
    return {"status": "OK", "subject": ctx["principal"].subject}
```

A `dict` return is broadcast as a `SYSTEM_RESPONSE`; `None` broadcasts nothing. Raising
`WSRouteError(status_code, message)` short-circuits with that HTTP status; any other exception
is logged, an error is best-effort broadcast to the client, and 500 is returned. Every custom
route must **also** be declared in Terraform via `ws_routes`, since Python cannot create the API
Gateway route/integration, so both sides must agree. `ws_chat_route` is Terraform-only: it
names the API Gateway route key that forwards to the container's hardcoded `/ws/chat`
endpoint; the container never reads it from config, so renaming it needs no Python change.

### Terraform

```hcl
module "containerized_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.8.1"

  # ... prefix / region / vpc_id / private_subnet_ids ...

  rest_service = {
    package_path   = "../dist"
    container_port = 8000
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  queue_mode     = false          # or true for the two-container queue variant
  execution_mode = "async"
  message_type   = "complete"     # "delta" delivers the reply as STREAM_CHUNK messages instead
  ws_chat_route  = "chat"         # optional, defaults to "chat"
  ws_routes = [                   # every @AWSWebsocketAPI.register(...) route, declared here too
    { route = "status" },
  ]

  create_dynamodb_memory_table = true
}
```

**What gets created in addition to the resources above:** a WebSocket API Gateway (routes
`$connect`, `$disconnect`, `$default`, the configured chat route, and any `ws_routes`), an
internal NLB + VPC Link V1, a DynamoDB connections table (hash `user_id`, the principal's subject, range
`connection_id`, GSI `connection_id-index`, TTL), and IAM for the REST service task role
(`execute-api:ManageConnections` + connections-table CRUD/Query). The DynamoDB response store
is simply never created in WebSocket mode: replies are always pushed over the connection
instead of stored. `gateway_endpoints` specifically has a Terraform validation rule rejecting
it in `async` mode.

For the full examples see [examples/aws-containerized/openai-websocket](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket)
(direct mode, async), [examples/aws-containerized/openai-websocket-scalable](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket-scalable)
(queue mode, async), [examples/aws-containerized/openai-stream](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-stream)
(direct mode, async + delta), and [examples/aws-containerized/openai-stream-queue-mode](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-stream-queue-mode)
(queue mode, async + delta).

## Advantages

- **No cold starts** - containers always warm
- **Consistent performance** - predictable latency
- **Better for high traffic** - efficient resource usage
- **Full control** - customize container, resources, etc.
- **High availability** - multi-AZ deployment with automatic failover
- **Fault tolerant** - automatic recovery and health-based routing

## Fault Tolerance

AWS ECS deployment provides comprehensive fault tolerance features with extensive configurability.

### Multi-AZ Architecture

Tasks are automatically distributed across multiple Availability Zones:

```mermaid
graph TB
    A[Application Load Balancer] --> B[AZ-1a]
    A --> C[AZ-1b]
    A --> D[AZ-1c]
    
    B --> E[Task 1]
    C --> F[Task 2]
    D --> G[Task 3]
    
    E --> H[Session Store<br/>Redis/DynamoDB]
    F --> H
    G --> H
    
    style A fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style H fill:#3F598A,stroke:#fff,stroke-width:2px,color:#fff
```

**Benefits:**
- Survives entire AZ failures
- No single point of failure
- Automatic traffic distribution
- Geographic redundancy

### Automatic Task Recovery

ECS Service maintains desired task count with automatic recovery:

**Features:**
- Failed tasks automatically restarted
- Desired count maintained at all times
- Rolling deployments with zero downtime
- Gradual task replacement during updates

### Health Check Configuration

Application Load Balancer performs continuous health monitoring:

**How it works:**
1. ALB sends requests to `/health` endpoint every 30 seconds
2. Unhealthy tasks removed from load balancer rotation
3. Traffic routed only to healthy tasks
4. Failed tasks replaced automatically
5. Connection draining ensures graceful shutdown

### Auto-Scaling for Resilience

ECS Service auto-scaling maintains capacity during failures and load spikes.

In queue mode, the Agent Runner scales automatically based on queue depth using a custom CloudWatch metric (`Custom/ECS/BacklogPerTask`). A Lambda function runs every minute, computes `BacklogPerTask = QueueDepth / max(RunningTasks, 1)`, and a Target Tracking policy adjusts the task count to keep this metric at or below `backlog_target`.

Enable this in the `scaling_config` block; see [Scalable Queue Mode](#scalable-queue-mode) for configuration details.

**Auto-scaling triggers:**
- Queue backlog per task (queue mode, recommended)
- CPU utilization
- Memory utilization
- Custom CloudWatch metrics

**Benefits:**
- Automatic capacity adjustment
- Handles traffic spikes
- Compensates for task failures
- Cost optimization during low traffic

### Network Resilience

**Connection Draining:**
- Existing connections complete before task termination
- Configurable timeout (default 30 seconds)
- Prevents abrupt connection drops
- Graceful shutdown process

**Load Balancer Features:**
- Sticky sessions (optional) for stateful apps
- Cross-zone load balancing enabled
- Health-based routing
- Automatic DNS failover

### Recovery Time Objectives

**Typical Recovery Times:**
- Task failure detection: 5-30 seconds (health check interval)
- Task replacement: 30-60 seconds (container startup)
- Traffic rerouting: Immediate (ALB handles)
- **Total RTO**: < 2 minutes for most failures

**Recovery Point Objectives:**
- With DynamoDB: Continuous (multi-AZ replication)
- With Redis Cluster: < 1 second (automatic failover)

### Configuration Best Practices

**Minimum Task Count**: Run at least 2 tasks (3+ recommended)
   ```hcl
   ecs_desired_count = 3
   ```

### Testing Fault Tolerance

**Simulate Failures:**
```bash
# Stop a task to test auto-recovery
aws ecs stop-task --cluster my-cluster --task task-id

# Kill a container to test health checks
docker stop container-id

# Simulate AZ failure (in test environment)
# Manually stop all tasks in one AZ
```

**Validate:**
- Tasks automatically restarted
- No service interruption
- Load balanced across remaining tasks
- Metrics show recovery

[Learn more about fault tolerance →](/docs/core-concepts/fault-tolerance)

## Session Storage

For containerized deployments, use Redis, Valkey, or DynamoDB for session persistence.

:::tip
For detailed session storage configuration and best practices, see the [Session Management](/docs/core-concepts/session#storage-backends) documentation.
:::

### ElastiCache Redis (Recommended for Performance)

```bash
export AK_SESSION__TYPE=redis
export AK_SESSION__REDIS__URL=redis://elasticache-endpoint:6379
export AK_SESSION__CACHE__SIZE=256  # Enable in-memory caching
```

**Benefits:**
- High performance (sub-millisecond latency)
- Low latency
- In-memory speed
- Shared cache across tasks

**Use when:**
- You need sub-millisecond latency
- High throughput requirements
- Already using Redis infrastructure

[See Redis configuration details →](/docs/core-concepts/session#redis-storage)

### ElastiCache for Valkey

```bash
export AK_SESSION__TYPE=valkey
export AK_SESSION__VALKEY__URL=valkey://elasticache-endpoint:6379  # valkeys:// for SSL
export AK_SESSION__CACHE__SIZE=256  # Enable in-memory caching
```

Provision the cluster with `create_valkey_cluster = true`; the module injects
`AK_SESSION__VALKEY__URL` into the task definition. Note that the env var alone does not switch the
backend: the `config.yaml` baked into the image must set `session.type: valkey`. Valkey is the
open-source Redis fork, offered on ElastiCache at a lower price point and wire-compatible with
Redis. Requires the `agentkernel[valkey]` extra.

[See Valkey configuration details →](../core-concepts/session.md#valkey-storage)

### DynamoDB (Serverless Option)

```bash
export AK_SESSION__TYPE=dynamodb
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions
export AK_SESSION__DYNAMODB__TTL=604800  # 7 days
```

**Benefits:**
- Serverless, fully managed
- No infrastructure management
- Auto-scaling
- Multi-AZ by default

**Use when:**
- Simplicity and low operational overhead preferred
- Variable workload patterns
- AWS-native infrastructure
- Moderate latency is acceptable (single-digit milliseconds)

[See DynamoDB configuration details →](/docs/core-concepts/session#dynamodb-storage)

**Requirements:**
- DynamoDB table with partition key `session_id` (String) and sort key `key` (String)
- ECS Task IAM role with DynamoDB permissions
- The Terraform module automatically creates the table and configures permissions when `create_dynamodb_memory_table = true`

## Monitoring

Use CloudWatch Container Insights:
- CPU/Memory utilization
- Task count
- Network metrics
- Application logs

## Health Checks

OAK provides a health endpoint:

```python
# Automatically available at /health
# Returns 200 OK if healthy
```

## Application Endpoints

Users can expose their own API endpoints alongside the OAK endpoints without having to do any custom implementation. Refer to [example](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/crewai).

## Authentication

Authentication is configuration, not code. The `identity` block in `config.yaml` names the identity provider, and every REST route authenticates the request's bearer token through it before the handler runs; the resulting `Principal` travels with the request into the agent, its tools and its hooks. Without the block every request runs as the anonymous principal and an `Authorization` header is ignored; with it, a request without a credential is anonymous and a present credential must validate (401 otherwise). The thread and schedule routes refuse anonymous callers. See [Identity and Access](../advanced/identity-and-access.md) for the full block and the anonymous rules.

### Configuration

The examples use the `static` provider: one credential mapped to a principal. The credential's value is not in the file; the key names a secret the secret capability resolves when the service starts (the environment first):

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        DEMO_AUTH_TOKEN:
          subject: demo-user
```

Terraform passes that value to the REST service task from a sensitive variable:

```hcl
module "container_app" {
  source = "yaalalabs/ak-containerized/aws"

  # ... other configuration ...

  environment_variables = {
    OPENAI_API_KEY  = var.openai_api_key
    DEMO_AUTH_TOKEN = var.demo_auth_token   # the static provider's credential
  }
}
```

To validate real tokens, swap the block for a real issuer; no code changes. Auth0, Keycloak, Okta and any other OpenID Connect issuer are served by the `oidc` provider; Cognito, Entra ID and Firebase have providers of their own (`cognito`, `entra`, `firebase`); a dotted path selects your own `IdentityProvider`. The Auth0 block:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<tenant>.<region>.auth0.com/   # or the custom domain; trailing slash included, as Auth0 issues it
    audience: <the API identifier of your Auth0 API>
    claims:
      groups: https://<your namespace>/roles       # the namespaced claim an Auth0 Action sets; omit if you set none
```

The `oidc`, `cognito`, `entra` and `firebase` providers need the `auth` extra (`agentkernel[auth]`) in the image; `static` needs nothing extra.

### Calling the API

```bash
curl -X POST "$AGENT_INVOKE_URL" \
  -H "Authorization: Bearer <the demo_auth_token value>" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "What is 2 + 2?", "session_id": "ses-1", "agent": "math"}'
```

### Example Implementation

See [examples/aws-containerized/crewai-auth](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/crewai-auth) for a complete authentication example.


## Upgrading to the streaming REST gateway

This release replaces the module's API Gateway HTTP API (`aws_apigatewayv2_api`) with a REST API
(`aws_api_gateway_rest_api`), so that SSE can stream instead of being buffered. Two things change for
an existing deployment.

**1. The invoke URL changes.** Swapping the API type is a create-and-destroy, not an in-place update,
so the deployment gets a new API id and a new `agent_invoke_url`. Every externally registered URL
points at a dead endpoint until it is re-registered:

- Re-register webhooks with each messaging platform (Slack, WhatsApp, Messenger, Instagram, Telegram,
  Teams) from the new `agent_invoke_url`.
- Update any client, cron job or monitor that holds the old URL.
- Deployments whose webhook URLs are built from the `api_gateway_id` and `api_gateway_stage` outputs
  pick the new values up on re-apply. That covers the URL Terraform computes, not where it was sent:
  a URL registered by hand in a platform console still points at the deleted API and must be
  re-registered.

**2. The ALB idle timeout rises from 60 to 300 seconds.** `aws_lb.app` previously set no
`idle_timeout` and so took the AWS default of 60 seconds. It is now `alb_idle_timeout`, default
`300`. The ALB is updated in place, not replaced. This applies to every containerized deployment,
including ones that never stream: a connection abandoned by a closed laptop is now held for the
timeout rather than 60 seconds before the ALB reaps it.

Also worth knowing on the first apply:

- With `enable_api_gateway_logs = true`, REST/queue deployments now create the account-level
  `aws_api_gateway_account` CloudWatch role. It is a region-wide singleton, so concurrent deployments
  contend over it and turning the toggle off destroys it. WebSocket deployments already had this.
- **The `cors_allow_*` variables stop having any effect, which widens browser access.** The container
  answers preflight from its own policy, and that policy is `allow_origins=["*"]` with
  `allow_credentials=True`. A deployment that used `cors_allow_origins` to restrict which sites could
  call it **loses that restriction on upgrade**. There is no Terraform setting that restores it;
  #1006 makes the container's policy configurable, and until it lands the restriction has to come
  from in front of the gateway (a WAF rule, or a CloudFront distribution). Weigh this before
  upgrading a deployment that relied on origin restrictions. `enable_cors` still controls whether a
  preflight operation is emitted at all.
- **`overwrite_path` no longer accepts header or query-string sources.** The HTTP API resolved
  `$request.header.<name>` and `$request.querystring.<name>` in `overwrite:path`, and accepted a bare
  `$request.path`. A REST API can only resolve a reference by mapping it onto an integration path
  parameter, so `gateway_endpoints` now rejects those forms at `terraform plan` rather than
  mistranslating them. A literal path and `$request.path.<name>` are unchanged.
- The first plan shows the API Gateway deployment as `(known after apply)`, because the OpenAPI body
  embeds the ALB DNS name and the VPC link id. Later plans are stable.

## Best Practices

- Use at least 2 tasks for high availability
- Configure auto-scaling based on traffic
- Use Redis for session persistence when latency is critical
- Use DynamoDB for session persistence for serverless-style infrastructure
- Enable Container Insights for monitoring
- Set up log aggregation
- Use secrets manager for API keys
- **Implement authentication for all production deployments**
- **Use environment-specific authentication configurations**
- **Monitor authentication failures for security incidents**

## Example Deployment

See [examples/aws-containerized](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized), including
[openai-websocket](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket),
[openai-websocket-scalable](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-websocket-scalable),
[openai-stream](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-stream),
and [openai-stream-queue-mode](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-stream-queue-mode)
for WebSocket mode, and
[openai-schedule](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-containerized/openai-schedule)
for deferred and recurring chats on EventBridge Scheduler.
