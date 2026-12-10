---
sidebar_position: 10
---

# Migrate to Queue Mode

Agent Kernel runs every agent behind a queue. The web process accepts a request and puts it on an input
queue, an **agent runner** runs the agent, and the reply comes back through an output queue and a
response store. The old *direct mode*, where the web process ran the agent itself, is gone, and so is
the Terraform switch that selected it.

This page lists what changes for an existing deployment and how to move it.

:::tip Running locally is unchanged
`RESTGateway.run()` with no `execution.queues` block runs the whole pipeline in one process on the
in-memory queue, as `RESTAPI.run()` did. The CLI, `AgentService` and the `Test` framework are
unchanged.
:::

## What changed, at a glance

| Before | After |
|---|---|
| `queue_mode` variable on every Terraform module | Removed. Every cloud deployment runs a web tier and an agent runner over a managed queue |
| `create_redis_cluster` on the Azure and GCP modules | Removed. Redis (Azure Cache for Redis, Memorystore) is always created as the response store |
| `from agentkernel.api import RESTAPI` + `RESTAPI.run()` | `from agentkernel.pipeline import RESTGateway` + `RESTGateway.run()` |
| `agentkernel.pipeline.IOHandler` | `agentkernel.pipeline.RESTGateway` |
| Helm values key `ioHandler`, command `app_io_handler.py` | `restGateway`, `app_rest_gateway.py` |
| One AWS Lambda running the agent | Three Lambdas: request handler, agent runner, response handler |
| One ECS service, one Container App, or one Cloud Run service | A web service plus an agent runner service |

## 1. Update your Terraform

Delete `queue_mode` from every module block. On Azure and GCP, delete `create_redis_cluster` as well.
Terraform refuses a caller that still sets either one:

```text
Error: Unsupported argument
  An argument named "queue_mode" is not expected here.
```

The modules no longer create their queue resources conditionally, so their Terraform addresses change.
The next `apply` destroys and recreates the queues, the agent runner and the response store, even on a
deployment that already ran in queue mode. Apply at a quiet time: a request still on the old queue is
lost when it is replaced. A deployment that ran without the queue plans the new resources below.

### AWS Lambda (`ak-serverless/aws`)

The module always creates:

- the SQS input and output queues (FIFO, so each session's requests run in order),
- the **agent runner** Lambda, which an SQS event source mapping invokes for each request,
- the **response handler** Lambda, which stores each reply,
- a response store, when you ask for one: `create_redis_response_store`, `create_valkey_response_store`
  or `create_dynamodb_response_store`. Otherwise name an existing store in `config.yaml`.

Give the module the two new Lambdas, built like the request handler:

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  # ...
  execution_mode                 = "rest_sync"
  create_dynamodb_response_store = true

  request_handler = {
    handler_path = "lambda_request_handler.handler"
    package_path = "../dist_request_handler"
    package_type = "Image"
  }

  agent_runner = {
    handler_path = "lambda_agent_runner.handler"
    package_path = "../dist_agent_runner"
    package_type = "Image"
    timeout      = 60
  }

  response_handler = {
    handler_path = "lambda_response_handler.handler"
    package_path = "../dist_response_handler"
    package_type = "Image"
  }

  queue_config = {
    # Longer than the agent runner's timeout, so a request is not delivered twice while it still runs
    input_queue_visibility_timeout  = 120
    output_queue_visibility_timeout = 120
  }
}
```

IAM: the request handler may send to the input queue, the agent runner may receive from the input queue
and send to the output queue, and the response handler may receive from the output queue and write the
response store. The module creates these grants. With `ssm_enabled`, all three Lambdas may read your
secrets.

### AWS ECS (`ak-containerized/aws`)

The module always creates the SQS queues, a DynamoDB response store (in REST modes; WebSocket mode
pushes replies over the connection instead), and an **agent runner** ECS service beside the REST
service. Point each service at its own entry point:

```hcl
rest_service = {
  package_path = "../dist-rest-service"
  command      = ["python", "app_rest_service.py"]
}

agent_runner = {
  package_path = "../dist-agent-runner"
  command      = ["python", "app_agent_runner.py"]
  cpu          = 512
  memory       = 1024
}
```

`scaling_config` scales the agent runner on the input queue's backlog. The single-container option
(`queue_mode = false`) no longer exists.

Cost and IAM: the agent runner is a second Fargate service that runs all the time (its `cpu`, `memory` and
`desired_count`), beside SQS (per request) and the on-demand DynamoDB table. The REST service's task role may
send to the input queue, receive from the output queue and use the response table; the agent runner's may
receive from the input queue and send to the output queue.

### Azure Container Apps (`ak-containerized/azurerm`)

The module always creates a Service Bus namespace with an input and an output queue, an **agent runner**
Container App scaled by KEDA on the input queue, and an Azure Cache for Redis that holds the replies (and
the sessions, when `config.yaml` selects `session.type: redis`). Both apps run the same image; the agent
runner starts with `agent_runner_command` (default `python app_agent_runner.py`).

Cost and IAM: the fixed costs are the Service Bus namespace (Standard tier) and the Redis cache; the agent
runner scales on the queue. The web app's managed identity is a Data Sender on the input queue and a Data
Receiver on the output queue; the agent runner's is a Data Owner on the input queue and a Data Sender on the
output queue.

### GCP Cloud Run (`ak-serverless/google`, `ak-containerized/google`)

Queue mode was already the default on GCP. What goes away is the single-service option
(`queue_mode = false`) and `create_redis_cluster`: Memorystore is always created.

Cost and IAM: Memorystore is the new fixed cost for a deployment that turned it off; Pub/Sub is per message.
The edge's service account may publish to the input topic and pull the output subscription; the agent
runner's may publish to the output topic, and Pub/Sub's push identity may invoke the agent runner.

### Kubernetes (Helm chart)

Rename the `ioHandler` key in your values file to `restGateway`, and the default command
`app_io_handler.py` to `app_rest_gateway.py`. A values file that still sets `ioHandler` fails the render
with a message naming the new key.

The gateway's Deployment and Service are renamed from `<fullname>-io` to `<fullname>-rest-gateway`
(and the load-balancer Service from `<fullname>-io-lb` to `<fullname>-rest-gateway-lb`). `helm upgrade`
deletes the old ones and creates the new ones, because their selector labels change too, so the gateway
is briefly unavailable while the new pods start. Update anything that names the old Service. The new
load-balancer Service gets a new cloud load balancer, so its external IP or hostname changes: update the
DNS records and clients that point at the old one.

## 2. Update `config.yaml`

Declare the queue and the response store. Terraform injects their coordinates (queue URLs, table names,
Redis URLs) as `AK_*` environment variables; the `type` fields are yours to set:

```yaml
execution:
  queues:
    type: sqs            # servicebus on Azure, pubsub on GCP
  response_store:
    type: dynamodb       # or redis / valkey; SSE streaming over REST needs redis or valkey
    retry_count: 25      # rest_sync waits up to retry_count * delay seconds for the reply
    delay: 1
```

`execution.mode` defaults to `rest_sync`, so set it only for `rest_async`, `async` (WebSocket) or
`realtime`. With `rest_sync` behind AWS API Gateway, keep `retry_count * delay` under the gateway's
29-second limit.

The AWS Lambda request handler refuses to start without an input queue URL and a response store, so a
missing setting fails the first cold start, not a user's request.

On AWS (the Lambda routers and the ECS WebSocket chat route), file and image bytes are saved to the
attachment store and only their ids are queued. A request carrying base64 files is refused with a 400
unless multimodal storage is on, even a small upload that worked before, so turn it on if your clients
send files:

```yaml
multimodal:
  enabled: true
  storage_type: dynamodb   # or redis: a store the agent runner can read too
```

## 3. Split your entry points

### AWS Lambda

```python
# lambda_request_handler.py: your custom routes stay here
from agentkernel.aws import Lambda

handler = Lambda.handler
```

```python
# lambda_agent_runner.py: your agents
from agentkernel.aws import ServerlessAgentRunner
from agentkernel.openai import OpenAIModule

OpenAIModule([triage_agent, math_agent])

handler = ServerlessAgentRunner.handle
```

```python
# lambda_response_handler.py
from agentkernel.aws import ResponseHandler

handler = ResponseHandler.handle
```

### ECS, Azure Container Apps and Kubernetes

```python
# app_rest_service.py: the web tier
from agentkernel.pipeline import RESTGateway

if __name__ == "__main__":
    RESTGateway.run()
```

```python
# app_agent_runner.py: your agents
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner

OpenAIModule([triage_agent, math_agent])

if __name__ == "__main__":
    AgentRunner.run()
```

WebSocket mode on ECS (`execution.mode: async`): the web tier runs `AWSWebsocketAPI.run()` (from
`agentkernel.aws`), which hands `RESTGateway` the API Gateway push client, and the agent runner
`AgentRunner.run()`. `RESTGateway.run()` alone would ask for `websocket_api.push_auth_token` and refuse to start.

The plain chat routes do not need your agents in the web tier: a request naming an agent the web tier does
not know is left to the agent runner to answer. Every other surface judges each request by the agents the web
tier knows, so it needs them there too: import the same agent modules in the web tier, or share the agent
registry with `registry.type: redis`, `valkey` or `dynamodb` and start the agent runner first.

| Surface | Without the agents in the web tier |
|---|---|
| Conversation threads (`ThreadRequestHandler`) | Every chat is refused before its thread is written: 404 for a named agent, 400 for none |
| AG-UI (`AGUIPipelineRequestHandler`) | The agent list is empty and every run is a 404; an `agui.default_agent` fails the start |
| A2A | The catalog is empty and every agent route is a 404 |
| MCP with `expose_agents` | The tool list has no agent tools |
| `GET /api/v1/agents` | The catalog is empty |

The web tier logs a warning at startup when it serves threads, AG-UI, A2A or agent MCP and knows no agent.

### GCP Cloud Run

`CloudRun.run()` is the web tier and `CloudRunAgentRunner.run()` the agent runner, as before.

## 4. Update your Python code

| Removed | Use instead |
|---|---|
| `RESTAPI.run()` | `RESTGateway.run()` |
| `RESTAPI.run(handlers=[MyHandler()])` | `RESTGateway.run(handlers=[MyHandler()])`, with `MyHandler` a plain `RESTRequestHandler` serving only its own routes |
| `RESTAPI.get_default_handlers()` | Nothing: `RESTGateway.run()` always serves the chat routes |
| `IOHandler` | `RESTGateway` |
| `AgentRESTRequestHandler` | `RESTGateway.run()` serves the chat routes; subclass `RESTRequestHandler` for routes of your own |
| `AgentThreadRequestHandler` | `RESTGateway.run(request_handler=ThreadRequestHandler())` |
| `AGUIRequestHandler` | `RESTGateway.run(handlers=[AGUIPipelineRequestHandler()])` |
| `RestHandler` | `RequestHandler` for routes, `PipelineClient` for the send-and-wait client |
| `agentkernel.deployment.common` (`ThreadRunner`) and `agentkernel.deployment.common.thread_runner` | `from agentkernel.pipeline import ThreadRunner` |
| `agentkernel.deployment.common.response_store` (`ResponseStore`) | `from agentkernel.pipeline.response_store.base import ResponseStore` |
| `agentkernel.deployment.common.websocket_service` (`WebSocketConnectionStoreABC`, `WebSocketHandlerABC`) | `from agentkernel.pipeline.ws.base import WebSocketConnectionStoreABC, WebSocketHandlerABC` |
| `agentkernel.deployment.common.rest_handler` (`RestHandler`) | `from agentkernel.pipeline import RequestHandler` (routes) or `PipelineClient` (send-and-wait client) |
| `agentkernel.deployment.aws.core.response_store` (`ResponseStoreFactory`) | `from agentkernel.pipeline.response_store.factory import ResponseStoreFactory` |
| `agentkernel.deployment.aws.core.response_store.dynamodb`, `.redis`, `.valkey` | `agentkernel.pipeline.response_store.dynamodb`, `.redis`, `.valkey` (same class names) |
| `ChatService.execute`, `execute_stream`, `process_async_chat_request`, `process_stream_chat_async` | `execute_sync`, `execute_stream_sync`, `process_chat_request`, `process_stream_chat_sync` |
| The `rest_api_mode` argument of `ChatService.build_response` | Nothing: it always returns `(status_code, body)` |
| `RESTRequestHandler.requires_pipeline` | Nothing: every handler is served on the queue pipeline |

## What a single-Lambda deployment gains and loses

**Gains**

- The agent runs in its own Lambda, so a slow model call no longer holds the request handler, and each
  tier scales on its own.
- A request that fails in the agent runner is retried from the queue, up to the queue's
  `input_queue_max_receive_count`, and then answered with an error (and copied to a dead-letter queue when you create
  one with `input_queue_create_dlq`).
- `rest_async` becomes available: the client submits a request and polls for the reply, for runs that
  outlast API Gateway's 29 seconds.
- Every surface behaves the same way: messaging integrations, A2A, MCP, threads and AG-UI already ran on
  the queue.

**Costs**

- Each chat request adds two Lambda invocations (agent runner and response handler), SQS sends and
  receives on two queues, and reads and writes on the response store.
- A reply arrives a little later: it crosses two queues, and the request handler polls the response store
  every `delay` seconds.
- There are more resources to deploy, monitor and secure.

## Known limitation: a redelivered request runs again

The agent runner deletes a request from the queue only after it has sent the reply. If it stops in
between (a timeout, a deployment that replaces it, a crash), the queue delivers the request again and the
agent runs again: the conversation records the turn twice, and tools with side effects run twice. Direct
mode never redelivered, so a deployment that moves from it meets this for the first time. The fix is
tracked in [#440](https://github.com/yaalalabs/agent-kernel/issues/440).

Until then:

- keep the input queue's visibility timeout above your longest agent run (the AWS Lambda module warns
  when it is shorter than the agent runner's timeout), and
- make tools with side effects safe to repeat where you can.

## Rolling out without dropping requests

1. Deploy the new version to a staging environment first, and send it a chat request on every surface
   you use.
2. Apply Terraform at a quiet time. It creates the queues, the agent runner and the response store, then
   updates the web tier. A request the old web tier accepted completes on the old code; the new web tier
   queues every request after it.
3. On ECS, Azure and Cloud Run the platform keeps the old web tier serving until the new one is healthy.
   On Kubernetes, the rename of the gateway's Service causes a short gap (see above); schedule it.
4. Watch the agent runner's logs, and the input queue's dead-letter queue if you created one, for the
   first hour.
