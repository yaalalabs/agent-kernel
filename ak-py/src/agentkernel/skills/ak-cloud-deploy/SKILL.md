---
name: ak-cloud-deploy
description: >
  Deploy an Open Agent Kernel project to AWS, Azure, or GCP using Terraform modules, or to any
  Kubernetes cluster (on-prem, baremetal, EKS) using the official Helm chart.
  Supports serverless and containerized modes for all three clouds. AWS supports
  execution modes (rest, rest_streaming, rest_polling, websocket, websocket_streaming),
  queue-based scalable processing, an API Gateway authorizer driven by the identity provider, EventBridge Scheduler for scheduled tasks, and SSM
  Parameter Store secret resolution (`ssm_enabled`).
  GCP supports Cloud Run serverless (scale-to-zero)
  and containerized (always-on) with Redis or Firestore session backends, in queue mode by default
  (an edge service and a push-driven agent-runner service over Pub/Sub). Kubernetes runs
  the queue pipeline over NATS JetStream, Kafka, or SQS with KEDA autoscaling, an
  optional WebSocket gateway tier, and Kubernetes Secrets mounted for secret resolution
  (`secretStore`).
license: Apache-2.0
metadata:
  author: yaalalabs
  version: "0.10.2"
  category: user
---

# Deploy to Cloud

Use this skill to deploy your Open Agent Kernel project to AWS, Azure, or GCP.

## Instructions for the Agent

When the user wants cloud deployment, follow this workflow.

### Step 1: Identify the Project

Check for:
- `pyproject.toml` with `agentkernel` dependency
- agent entry file (`app.py`, `lambda.py`, or similar)
- `config.yaml`

If missing, suggest `ak-init` first.

### Step 2: Ask Deployment Questions

1. Target platform: AWS, Azure, GCP, or Kubernetes (on-prem / baremetal / EKS via the Helm chart; see the On-Prem / Kubernetes section)?
2. Runtime mode:
- Serverless
- Containerized
3. Execution pattern (AWS only):
- Synchronous HTTP (`rest`, supports standard or queue/scalable mode; AWS serverless or containerized)
- Asynchronous REST (`rest_polling`, queue/scalable mode; AWS serverless or containerized)
- WebSocket full-response (`websocket`, works with or without queue mode — `queue_mode = false` runs the agent inline, `queue_mode = true` enqueues to a separately-scalable Agent Runner) — AWS serverless or AWS containerized/ECS
- WebSocket token streaming (`websocket_streaming`, works with or without queue mode, same as `websocket` above) — AWS serverless or AWS containerized/ECS; also available via SSE (`POST /api/v1/chat` with `execution.mode: rest_streaming`) wherever the built-in FastAPI REST server runs: local/self-hosted, AWS ECS single-container (non-queue) REST, AWS ECS queue mode (the gateway is a REST API that streams; needs a Redis or Valkey `execution.response_store`, since DynamoDB cannot stream chunks, and an ECS deployment created before that gateway landed must re-apply Terraform to get it: config alone leaves the old HTTP API buffering), Azure Container Apps, GCP Cloud Run — not on AWS Lambda (refused at startup) or Azure Functions. The old `stream` mode was removed: `execution_mode = "stream"` fails at `terraform plan` and `execution.mode: stream` fails at config load
4. Scalability (AWS serverless only): standard or queue/scalable mode?
5. Session store: Redis, Valkey (AWS only), DynamoDB (AWS), Cosmos DB (Azure), Firestore (GCP)?
6. Security: which identity provider authenticates callers (the `identity` block in `config.yaml`: `static`, `oidc` for Auth0, Keycloak, Okta or any OIDC issuer, `cognito`, `entra`, `firebase`, or your own), and on AWS serverless, is the API Gateway `authorizer` wanted (see Deploying the Identity Provider)?
7. Resource naming: a single `prefix` applied to every resource name (e.g. `myapp-dev-chat`).

### Step 3: Choose the Correct Terraform Module

Use official modules:
- AWS serverless: `yaalalabs/ak-serverless/aws`
- AWS containerized: `yaalalabs/ak-containerized/aws`
- Azure serverless: `yaalalabs/ak-serverless/azurerm`
- Azure containerized: `yaalalabs/ak-containerized/azurerm`
- GCP serverless: `yaalalabs/ak-serverless/google`
- GCP containerized: `yaalalabs/ak-containerized/google`

Use current module version (`0.10.2`) unless user requests another.

Kubernetes does not use Terraform: the Helm chart lives at `ak-deployment/ak-k8s/chart` in the
OAK repository and is published as an OCI artifact
(`oci://ghcr.io/yaalalabs/charts/agent-kernel`, versioned with each release). Install the
published chart, as in the Kubernetes section below, not a repository checkout.

All modules are provider-agnostic: they declare `required_providers` but do not configure them internally. Configure each provider (`aws`/`docker`, `azurerm`, or `google`/`google-beta`/`docker`) in the root module and pass it explicitly via the module's `providers = { ... }` argument, as shown in the examples below. Azure's containerized module builds and pushes its image via a nested submodule with its own internal `docker` provider, so no `docker` provider needs to be configured or passed by the caller there.

AWS-only features in this skill:
- `authorizer` (the AWS Lambda authorizer; GCP's modules take a JWT `authorizer` object instead)

`queue_mode` and `execution_mode` exist on AWS and GCP. On GCP `queue_mode` defaults to `true`, and `execution_mode` accepts only `rest`, `rest_streaming` and `rest_polling`. `queue_mode` also exists on Azure Container Apps, over Service Bus: see Azure Containerized below.

Azure examples use the provider module's standard top-level inputs (`function_name`, `package_path`, `container_port`, `publisher_email`) rather than AWS serverless execution modes.

GCP modules use Cloud Run for both serverless (scale-to-zero, `min_instance_count=0`) and containerized (always-on, `min_instance_count≥1`) modes. Both use `agentkernel.gcp.CloudRun` as the entry point. Both default to queue mode, which also needs `agentkernel.gcp.CloudRunAgentRunner` as the agent runner's entry point (see [GCP Queue Mode](#gcp-queue-mode-pubsub)); `queue_mode = false` deploys the single service.

### Step 4: Align App Dependencies and Session Config

When the user selects a session store, always update both app dependencies and `config.yaml`.

#### Redis sessions

- Dependency extras: include `redis`
- Typical dependency example:

```toml
dependencies = [
  "agentkernel[openai,api,redis]>=0.10.2"
]
```

- `config.yaml` session block:

```yaml
session:
  type: redis
  namespace: chat
  redis:
    host: ${REDIS_HOST}
    port: 6379
    db: 0
```

#### Valkey sessions (AWS)

[Valkey](https://valkey.io/) is the open-source, Linux Foundation-governed fork of Redis. It is
wire-compatible with Redis and available on AWS ElastiCache at a lower price point than the Redis
OSS engine. OAK treats it as a first-class session and response store backend on AWS.

- Dependency extras: include `valkey`
- Typical dependency example:

```toml
dependencies = [
  "agentkernel[openai,api,aws,valkey]>=0.10.2"
]
```

- `config.yaml` session block:

```yaml
session:
  type: valkey
  valkey:
    url: ${AK_SESSION__VALKEY__URL}  # valkeys:// for SSL
    ttl: 604800
    prefix: "ak:sessions:"
```

- Terraform provisions the cluster with `create_valkey_cluster = true` (serverless and
  containerized) and injects `AK_SESSION__VALKEY__URL` — `session.type: valkey` must still be set
  in `config.yaml` since the type itself is never injected.
- For queue-mode response storage, set `create_valkey_response_store = true` (serverless only) and
  `execution.response_store.type: valkey` in `config.yaml`.

#### DynamoDB sessions (AWS)

- Dependency extras: include `aws`
- Typical dependency example:

```toml
dependencies = [
  "agentkernel[openai,api,aws]>=0.10.2"
]
```

- `config.yaml` session block:

```yaml
session:
  type: dynamodb
  dynamodb:
    table_name: ${DYNAMODB_MEMORY_TABLE}
    region: ${AWS_REGION}
```

#### Cosmos DB sessions (Azure)

- Dependency extras: include `azure`
- Typical dependency example:

```toml
dependencies = [
  "agentkernel[openai,api,azure]>=0.10.2"
]
```

- `config.yaml` session block:

```yaml
session:
  type: cosmosdb
  cosmosdb:
    endpoint: ${AZURE_COSMOS_ENDPOINT}
    database_name: ${AZURE_COSMOS_DATABASE}
    container_name: ${AZURE_COSMOS_CONTAINER}
```

#### Firestore sessions (GCP)

- Dependency extras: include `gcp`
- Typical dependency example:

```toml
dependencies = [
  "agentkernel[openai,api,gcp]>=0.10.2"
]
```

- `config.yaml` session block:

```yaml
session:
  type: firestore
  firestore:
    collection_name: ${AK_SESSION__FIRESTORE__COLLECTION_NAME}
    project_id: ${PROJECT_ID}
    ttl: 604800
```

- The Terraform module injects `AK_SESSION__TYPE=firestore` and `AK_SESSION__FIRESTORE__COLLECTION_NAME` automatically when Firestore is enabled.
- A TTL policy must be set on the Firestore collection pointing to the `expiry_time` field for automatic document expiry.

If the Terraform module creates the backing store (for example `create_redis_cluster = true`, `create_valkey_cluster = true`, or `create_dynamodb_memory_table = true`), make sure output values are wired to the app environment variables used by `config.yaml`.

### Deploying Conversation Thread Storage

Conversation threads (`ak-add-capabilities`) deploy the same way sessions do: the app mounts
`AgentThreadRequestHandler` (which is what enables the feature; the self-hosted REST API is the only
surface that records threads — queue-mode runners and the other deployment adapters do not) and
declares `thread.type` in `config.yaml`, and Terraform provisions the backend, injecting only the
connection detail. Terraform never sets `AK_THREAD__TYPE` itself.

- **AWS (serverless + containerized)**: `create_dynamodb_thread_table = true` provisions a DynamoDB
  table (partition `session_id`, sort `sk`, TTL on `expiry_time`) and injects
  `AK_THREAD__DYNAMODB__TABLE_NAME`.
- **GCP (serverless + containerized)**: `create_firestore_thread_collection = true` requires
  `create_firestore_database = true`, reuses that database, and injects
  `AK_THREAD__FIRESTORE__COLLECTION_NAME`, `__PROJECT_ID`, and `__DATABASE_ID`. No new resource is
  provisioned — the collection is created on first write.
- **Redis / Valkey**: no dedicated Terraform flag — reuse whatever `create_redis_cluster` /
  `create_valkey_cluster` already provisions and declare `thread: {type: redis}` (or `valkey`) with
  the cluster URL in `config.yaml`.

Setting the Terraform flag *without* declaring `thread.type` in `config.yaml` silently leaves
threads on the non-durable in-memory backend (any `AK_THREAD__*` var materialises `AKConfig.thread`,
but `type` still defaults to `in_memory`) — always pair the flag with the matching `thread.type`.

### Deploying Scheduled Tasks

Scheduled tasks (`ak-add-capabilities`) deploy on the same two-step split: the app declares
`schedule.provider.type` and `schedule.store.type` in `config.yaml`, and Terraform provisions the
backends, injecting only the coordinates. Terraform never sets `AK_SCHEDULE__PROVIDER__TYPE` or
`AK_SCHEDULE__STORE__TYPE`.

**Scheduling requires queue mode** — occurrences are delivered into the input queue, so
`queue_mode = true` is mandatory on AWS. `enable_scheduling` without it is rejected.

- **AWS (serverless + containerized)**: `enable_scheduling = true` provisions an EventBridge Scheduler
  schedule group and the execution role Scheduler assumes to deliver triggers to the input queue,
  grants both the request/REST role and the agent-runner role `scheduler:CreateSchedule|UpdateSchedule|DeleteSchedule|GetSchedule`
  plus `iam:PassRole` on that role, and injects
  `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME`, `__ROLE_ARN` and `__QUEUE_ARN`. It also flips the
  input queue to content-based deduplication, because Scheduler cannot set a
  `MessageDeduplicationId` (application senders are unaffected — their explicit id takes precedence).
- **AWS (serverless + containerized)**: `create_dynamodb_schedule_table = true` provisions a DynamoDB
  table (partition `task_id`, no sort key, no GSI, TTL on `expiry_time`) and injects
  `AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME`.
- **Redis / Valkey task store**: no dedicated Terraform flag — reuse whatever `create_redis_cluster` /
  `create_valkey_cluster` already provisions and declare `schedule: {store: {type: redis}}` (or
  `valkey`) with the cluster URL in `config.yaml`.
- **Azure / GCP**: no scheduling provider ships for these clouds yet. The `local` provider only works
  in a single always-on process with the `in_memory` transport and store, which no cloud deployment
  mode gives you.

```hcl
queue_mode                     = true
enable_scheduling              = true
create_dynamodb_schedule_table = true
```

```yaml
schedule:
  provider:
    type: eventbridge
  store:
    type: dynamodb
```

Setting the Terraform flags *without* declaring both types in `config.yaml` silently leaves scheduling
on the in-process `local` provider and `in_memory` store (any `AK_SCHEDULE__*` var materialises
`AKConfig.schedule`, but the types still default), while the provisioned group and table sit unused —
always pair the flags with the matching types. The reverse is safe: declaring the types without the
flags fails at startup with an `AKConfigError` on the missing `group_name` / `role_arn` / `queue_arn`.

The blocks above enable deferring and the agent tools. The `/api/v1/schedules` management routes are
**not** mounted from config — on ECS REST queue mode, pass the handler to the IO container's entrypoint,
where it is served alongside the queue-producing chat route:

```python
# app_rest_service.py
from agentkernel.pipeline import IOHandler
from agentkernel.schedule import ScheduleRESTRequestHandler

if __name__ == "__main__":
    # the identity block in config.yaml authenticates every route; the management routes
    # refuse anonymous callers (401) and serve the caller's own tasks
    IOHandler.run(handlers=[ScheduleRESTRequestHandler()])
```

Remember to list the schedule paths in `gateway_endpoints` — the gateway only proxies paths it is
told about. ECS WebSocket mode creates no REST API gateway, so the management routes are not reachable there.

On **AWS serverless** the Lambda router is not FastAPI, so `ScheduleRESTRequestHandler` cannot be
mounted. Register the same routes with `@Lambda.register("/schedules", method="GET")` and
`@Lambda.register("/schedules/{task_id}", method="GET"|"PUT"|"DELETE")`, calling `ScheduleManager`
directly and reading `event["pathParameters"]["task_id"]`. Declare each in `gateway_endpoints` with
the same `{task_id}` name (`{ path = "schedules/{task_id}", method = "PUT" }`). Reference
implementation: `examples/aws-serverless/schedule-openai/lambda_request_handler.py`.

New outputs on both AWS stacks (null unless the matching flag is set): `schedule_group_name`,
`schedule_group_arn`, `scheduler_execution_role_arn`, `schedule_table_name`, `schedule_table_arn`.

### Deploying Cost Management

Cost management (`ak-add-capabilities`) needs the gateway running beside the app (LiteLLM Proxy with its
database, or Agentgateway in hybrid storage with its admin port on a private network) and, for more than one
process, a shared key store. On AWS, `create_dynamodb_cost_key_table = true` (serverless and containerized)
creates the key table (partition `user_key`, no sort key, no TTL), grants the tiers that run agents and serve
the routes `dynamodb:DescribeTable`, `GetItem`, `PutItem` and `DeleteItem` on it (the serverless request
handler in queue mode too), and injects `AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME`.

```hcl
create_dynamodb_cost_key_table = true
ssm_enabled                    = true   # the gateway admin key and the encryption key resolve from SSM
```

```yaml
cost:
  gateway:
    type: litellm
    base_url: https://litellm.internal:4000
  key_store:
    type: dynamodb
    encryption_key: COST_KEY_ENCRYPTION_KEY   # /ak/<prefix>/cost_key_encryption_key: base64url, 32 bytes
```

- **Turn the flag on only with the `cost` block.** The injected table name alone makes config loading fail
  with `cost.gateway Field required` (every `AK_COST__*` variable creates a `cost` block).
- Create `/ak/<prefix>/llm_gateway_admin_key` (LiteLLM's master key) and the encryption key yourself as
  `SecureString` parameters.
- Deleting the table loses every stored key: each user then gets a new key, and a new budget counter, on
  their next call.

### Deploying Secret Resolution (AWS SSM)

Secret resolution (`ak-add-capabilities`) follows the same split: the app declares
`secret.provider.type: aws_ssm` in `config.yaml` and resolves keys with
`SecretManager.current().get("OPENAI_API_KEY")`; Terraform grants read access and injects only the
deployment scope. Terraform never sets `AK_SECRET__PROVIDER__TYPE`.

- **AWS (serverless + containerized)**: `ssm_enabled = true` grants every tier that resolves framework
  credentials `ssm:GetParameter` on `arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*` and
  injects `AK_SECRET__PREFIX = <prefix>` (the module's own `prefix`): the serverless request handler /
  containerized REST service always, plus the agent runner and (serverless) the response handler when
  `queue_mode = true`. The WebSocket connection handler never gets SSM access.
- **Framework credentials resolve the same way**: messaging tokens (`SLACK_BOT_TOKEN`,
  `SLACK_SIGNING_SECRET`, and any empty `whatsapp`/`messenger`/`instagram`/`telegram`/`teams`/`livekit`
  secret field under its `AK_*` name, e.g. `/ak/<prefix>/ak_telegram__bot_token`), `WALLED_API_KEY`, the
  E2B/Daytona/boxd keys and the OpenAI realtime model key need no code — store them in SSM and drop them from
  `environment_variables`. The full list is in the Secret Resolution docs.
- **Terraform does not create the parameters** — create each one yourself as a `SecureString`
  (AWS-managed `alias/aws/ssm` key) at `/ak/<prefix>/<key lowercased>`, e.g.
  `aws ssm put-parameter --name /ak/<prefix>/openai_api_key --type SecureString --value sk-...`.
- Drop the key from `environment_variables`: a set, non-empty environment variable always wins over
  SSM, so leaving `OPENAI_API_KEY` there bypasses the store.
- The app needs the `aws` extra (`agentkernel[aws]`) for the `aws_ssm` provider.

```hcl
ssm_enabled = true
```

```yaml
secret:
  provider:
    type: aws_ssm
  # prefix is injected by Terraform as AK_SECRET__PREFIX
```

```python
from agentkernel.secret import SecretManager
from agents import set_default_openai_key

set_default_openai_key(SecretManager.current().get("OPENAI_API_KEY"))
```

Declaring `aws_ssm` without `ssm_enabled` (and without setting `secret.prefix` yourself) fails at
startup with an `AKConfigError` on the missing prefix; with a prefix but no IAM grant, lookups raise
`SecretError` (AccessDenied). Setting `ssm_enabled` without declaring the provider leaves resolution on
the `env` provider. See `examples/aws-serverless/openai` and
`examples/aws-containerized/openai-dynamodb-scalable`.

### Deploying the Identity Provider

Who may call a deployment is configuration, not code: the `identity` block in `config.yaml` names the
provider, and the process that authenticates builds it at startup. Every surface then carries the
caller as a `Principal` (tools read `ToolContext.get().principal`, hooks `session.get_principal()`).

```yaml
identity:
  provider:
    type: static                 # static | oidc | cognito | entra | firebase | my_pkg.auth.MyProvider
    static:
      principals:
        DEMO_AUTH_TOKEN:         # names a secret (environment first), never the credential value
          subject: demo-user
```

Supported providers: `static` (credentials named as secret keys, resolved through the secret
capability; no extra needed), `oidc` for any OpenID Connect issuer (Auth0, Keycloak, Okta), `cognito`
(`region`, `user_pool_id`), `entra` (`tenant_id`), `firebase` (`project_id`), or a dotted path to your
own `IdentityProvider`. The JWT providers need the `auth` extra (`agentkernel[auth]`: PyJWT,
cryptography, httpx) in the package that authenticates. Auth0 is an `oidc` block:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<tenant>.<region>.auth0.com/   # or the custom domain; trailing slash as Auth0 issues it
    audience: <the API identifier of your Auth0 API>
    claims:
      groups: https://<your namespace>/roles       # the namespaced claim an Auth0 Action sets; omit if none
```

Where the block must be, per target (only that process needs the credential's environment variable;
the `static` provider fails at startup when its key resolves to nothing):

- **AWS serverless, REST**: the API Gateway `authorizer` Lambda. `lambda_auth.py` is one line
  (`handler = APIGatewayAuthorizer().handle`), packaged with `config.yaml` and the `auth` extra when
  the provider needs it; pass the credential as a sensitive Terraform variable in the block's
  `environment_variables`. An accepted token yields an Allow policy whose context carries the
  principal; the request-handler Lambda puts it on the request, and a custom route reads it with
  `Lambda.principal(event)`. Every Lambda loads `config.yaml` and validates the block, so a provider's
  settings passed as environment variables (`cognito`'s region, pool and app client) go to the request
  handler as well as the authorizer (`examples/aws-serverless/openai-cognito`). See section E.
- **AWS serverless, WebSocket**: the `ws_connection_handler` Lambda (`handler =
  WebsocketConnectionHandler.handler`) validates `$connect`'s `?token=` and stores the principal for
  the frames that follow. See section C.
- **AWS ECS**: the `rest_service` container; REST routes authenticate bearer tokens, and WebSocket
  mode validates `?token=` on `$connect` (it refuses to start without the block).
- **Azure Container Apps**: the container app; API Management forwards `Authorization` unchanged. Pass
  the provider's settings through the module's `environment_variables`
  (`examples/azure-containerized/openai-entra`: `AK_IDENTITY__PROVIDER__ENTRA__TENANT_ID` and
  `AK_IDENTITY__PROVIDER__AUDIENCE`, the API's application id).
- **GCP Cloud Run**: API Gateway validates the caller's Google identity token, then replaces
  `Authorization` with its own backend token and forwards the caller's as `X-Forwarded-Authorization`,
  which the built-in providers do not read. Recovering the caller behind the gateway takes a
  dotted-path provider that verifies that header from `context.headers`: the `openai-auth` examples'
  `provider.py` subclasses `OIDCIdentityProvider`, with `allow_unauthenticated_invocation = false` so
  the gateway is Cloud Run's only caller. A service called on its Cloud Run URL directly reads
  `Authorization` with a built-in block (`examples/gcp-containerized/openai-firebase`). Trust the
  unsigned `X-Apigateway-Api-Userinfo` only with `allow_unauthenticated_invocation = false`.
- **Kubernetes**: the io handler and the WebSocket gateway build the provider, and the `secretStore`
  mount reaches only the agent-executing tier, so in the split topology deliver the credential as an
  environment variable from a Secret through `ioHandler.extraEnv` and `wsGateway.extraEnv`, which keep
  it off the agent runner (see the Kubernetes section).

The Terraform modules are unchanged: the `authorizer` block keeps its `handler_path` contract and the
WebSocket connections table its `user_id` hash key. Clients send `Authorization: Bearer <credential>`
on REST, AG-UI, MCP and A2A, `?token=<credential>` on WebSocket handshakes, and `--token` (or
`AK_CLI_TOKEN`) on the CLI. Full examples: `examples/aws-serverless/openai-auth` (static block plus an
Auth0 block in its README), `examples/aws-serverless/websocket-openai`,
`examples/aws-containerized/openai-websocket`, `examples/k8s/openai-queue-mode`, and one per cloud
provider in its deployment: `examples/aws-serverless/openai-cognito`,
`examples/azure-containerized/openai-entra`, `examples/gcp-containerized/openai-firebase`.

When tools call other services as the caller, add `identity.credentials` to the same block. The process
that accepts a request keeps its token, encrypted, until the run ends, and the process that runs the
agent reads it, so wherever those differ (a broker transport, any AWS Lambda deployment with queues or
WebSocket routes, the ECS WebSocket API, whose frames can reach another task) use a shared store
(`redis`, `valkey`, or `dynamodb` on a table you create, keyed by `credential_key` with TTL on
`expiry_time`); the `in_memory` store refuses to start in each of those. A REST service without queues
runs each agent in the process that kept its token, however many replicas it has. Every store but
`in_memory` needs `encryption_key`, a
secret holding a base64url-encoded 32-byte key. The Terraform modules and the chart provision none of
this: create the table or reach the cache, grant the request, connection and agent-runner processes
access, and deliver the key like any other secret.

An `rfc8693` exchanger (OAuth 2.0 token exchange, see `ak-add-capabilities`) exchanges in the process
that runs the agents. That process needs a network path to the authorization server's token endpoint
(a Lambda in a VPC needs a route out, or a private endpoint) and the secret of each agent's own client
(`registry.agents.<id>.identity.client_secret_key`). Every process that carries the
`identity.credentials` block builds the exchangers, so each of them, the one that only accepts
requests included, needs the `auth` extra in its package or image and the secret of the block's default
client (`rfc8693.client_secret_key`), which is checked when the exchanger is built: a process that
lacks it stops at startup. Deliver the client secrets like any other secret, with one exception on
Kubernetes: the chart's `secretStore` mount reaches only the agent-executing tier, so the io handler
and the WebSocket gateway get `encryption_key` and the default client's secret through
`ioHandler.extraEnv` and `wsGateway.extraEnv` from a Secret. Use an `https` token endpoint: plain `http`
to another host is accepted for a network that encrypts the hop itself, and logged as a warning.

When the project restricts which agents and tools each caller may use (an `authorization` block, see
`ak-add-capabilities`), put the same block in the configuration of every process that accepts requests
or runs agents: the request-handler and agent-runner Lambdas, the ECS REST service and its agent runner,
the Cloud Run edge and runner services, and the chart's io handler, WebSocket gateway and agent
runner. The process that runs the agents enforces it on every run whatever route the
request took; the one that accepts requests filters listings and refuses a request before queueing it
from the same policy, when its agent registry knows the agents. The API Gateway authorizer and the
WebSocket connection handler only authenticate, so they need the `identity` block and not this one.

When the block names a policy engine (`type: casbin`, `openfga` or `authzen`), each of those processes
must also reach the engine, since each asks it:
- `casbin`: add the `casbin` extra, and package the policy file (and the model, when there is one) in
  every image and Lambda ZIP beside `config.yaml`. The files are read once at startup, so a policy
  change is a new deployment.
- `openfga`: add the `openfga` extra, give every process a network path to `api_url`, and deliver the
  secret `api_token_key` names to each.
- `authzen`: add the `auth` extra, give every process a network path to `pdp_url`, and deliver the
  secret `token_key` names to each.
An engine that cannot be reached approves nothing: requests fail with a 500 and no run starts, so
treat the engine as a dependency of the deployment (same VPC or a private link, a timeout that fits
the route's own, alarms on 5xx).

## AWS Serverless (Lambda + API Gateway)

### Agent Code Pattern

Use Lambda handler entrypoint:

```python
from agentkernel.aws import Lambda
from agentkernel.openai import OpenAIModule

# Register agents with your framework module
OpenAIModule([...])

handler = Lambda.handler
```

### A) Basic Synchronous REST (`rest`)

Use this for straightforward request/response APIs.

This is the single-Lambda pattern: use `request_handler` plus any `gateway_endpoints`. Do not add `agent_runner` or `response_handler` unless you are using queue mode.

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  prefix               = var.prefix
  product_display_name = "AK Serverless"
  region               = var.region

  execution_mode = "rest"

  request_handler = {
    function_name        = "chat-handler"
    function_description = "AK request handler"
    handler_path         = "lambda.handler"
    package_type         = "Image"
    package_path         = "../dist"
    timeout              = 45
    memory_size          = 256
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  gateway_endpoints = [
    { path = "app", method = "GET" },
    { path = "app_info", method = "POST" }
  ]
}
```

### B) Scalable Queue Mode (`rest` or `rest_polling`)

Use this for high throughput and long-running requests.

This is the multi-artifact pattern used by the scalable example: a request handler zip, an agent-runner image, and a response-handler zip.

Each Lambda can use one of three `package_type` values:


| `package_type` | Artifact source                    | Required field(s)                                    | What Terraform does                                                                                                                                                                                       |
| -------------- | ---------------------------------- | ---------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `LocalZip`     | Local ZIP file or source directory | `package_path`                                       | Uses the Lambda module's local packaging support. No shared source bucket is managed by this module.                                                                                                      |
| `S3Zip`        | ZIP artifact stored in S3          | **Either** `package_path` **or** `lambda_package_s3` | If `package_path` is provided, this module creates/uses a shared source bucket, uploads the ZIP, and deploys from S3. If `lambda_package_s3` (`{ bucket, key, version_id? }`) is provided, Terraform uses the existing S3 object directly; set `version_id` (from a versioned bucket) so re-uploading changed code redeploys the function. |
| `Image`        | Container image in ECR             | **Either** `ecr_image_uri` **or** `package_path`     | If `ecr_image_uri` is provided, Terraform uses the existing image. If `package_path` is provided, Terraform builds and pushes an image to ECR and deploys it.                                             |


`package_path` and `lambda_package_s3`/`ecr_image_uri` are mutually exclusive — set only one.

**Development / local build** (build artifacts locally before running `terraform apply`):

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  prefix             = var.prefix
  region             = var.region
  product_display_name = "AK Scalable REST"

  queue_mode     = true
  execution_mode = "rest" # can also be "rest_polling"

  create_dynamodb_memory_table   = true
  create_dynamodb_response_store = true

  # Uncomment with `schedule: {provider: {type: eventbridge}, store: {type: dynamodb}}` in config.yaml
  # enable_scheduling              = true
  # create_dynamodb_schedule_table = true

  request_handler = {
    function_name        = "request-handler"
    function_description = "Receives REST requests"
    handler_path         = "lambda_request_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_request_handler.zip"
    timeout              = 45
    memory_size          = 256
    environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
    }
  }

  agent_runner = {
    function_name        = "agent-runner"
    function_description = "Processes queued requests"
    handler_path         = "lambda_agent_runner.handler"
    package_type         = "Image"
    package_path         = "../dist_agent_runner"
    timeout              = 45
    memory_size          = 512
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  response_handler = {
    function_name        = "response-handler"
    function_description = "Handles async response completion"
    handler_path         = "lambda_response_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_response_handler.zip"
    timeout              = 45
    memory_size          = 256
  }

  queue_config = {
    input_queue_visibility_timeout         = 60
    input_queue_max_receive_count          = 3
    input_queue_create_dlq                 = false
    input_queue_message_retention_seconds  = 300
    output_queue_visibility_timeout        = 60
    output_queue_max_receive_count         = 3
    output_queue_create_dlq                = false
    output_queue_message_retention_seconds = 300
    batch_size                             = 10
    maximum_batching_window_in_seconds     = 0
  }
}
```

**Production: external artifact sources (S3 / ECR)**

Build and push artifacts in CI/CD, then point Terraform at them so `terraform apply` contains no local build step:

```hcl
  request_handler = {
    function_name    = "request-handler"
    handler_path     = "lambda_request_handler.handler"
    package_type     = "S3Zip"
    lambda_package_s3 = {
      bucket     = "my-lambda-packages-bucket"
      key        = "dist_request_handler.zip"
      version_id = "<object-version-id>" # from your versioned bucket → redeploys work (#548)
    }
    timeout     = 45
    memory_size = 256
    environment_variables = { OPENAI_API_KEY = var.openai_api_key }
  }

  agent_runner = {
    function_name = "agent-runner"
    handler_path  = "lambda_agent_runner.handler"
    package_type  = "Image"
    ecr_image_uri = "123456789012.dkr.ecr.us-west-2.amazonaws.com/agent-runner:latest"
    timeout       = 45
    memory_size   = 512
    environment_variables = { OPENAI_API_KEY = var.openai_api_key }
  }

  response_handler = {
    function_name    = "response-handler"
    handler_path     = "lambda_response_handler.handler"
    package_type     = "S3Zip"
    lambda_package_s3 = {
      bucket     = "my-lambda-packages-bucket"
      key        = "dist_response_handler.zip"
      version_id = "<object-version-id>" # from your versioned bucket → redeploys work (#548)
    }
    timeout     = 45
    memory_size = 256
  }
```

See [examples/aws-serverless/scalable-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai) for a complete working example of this pattern.

Terraform only replaces a Lambda's code when `s3_bucket`, `s3_key`, `s3_object_version`, or `source_code_hash` changes. If you re-upload to the **same** S3 key in an **unversioned** bucket, none of those change and the function keeps running the old code. To make `S3Zip` redeploys reliable when pointing at your own artifact (`lambda_package_s3`): enable versioning on the bucket holding the ZIPs, then pass the uploaded object's version through `lambda_package_s3.version_id`.

**Queue mode `config.yaml`** (bundled into every Lambda package — `execution.mode`, queue URLs, table names, and `max_receive_count` are all injected automatically by Terraform as environment variables; only set values that are NOT injected):

```yaml
# For rest or rest_polling
execution:
  response_store:
    type: dynamodb  # or redis / valkey — not injected, must be set here
    retry_count: 5
    delay: 5
session:
  type: dynamodb  # or redis / valkey — not injected, must be set here
```

- `rest`: request handler sends to queue, polls the response store until the result is available, then returns it synchronously.
- `rest_polling`: request handler returns `{status: "ACCEPTED", request_id}` immediately; the client polls `GET /api/{version}/{endpoint}` with `{"request_id": "<id>"}` in the JSON body.
- SQS visibility timeout for each queue **must be >= the corresponding Lambda timeout**.

**Required `pyproject.toml` extras for queue mode**:

```toml
dependencies = [
  "agentkernel[openai,api,aws]>=0.10.2"  # include 'redis' if using Redis, or 'valkey' if using Valkey session/response store
]
```

### C) WebSocket (`websocket`)

Use this for realtime bidirectional interactions.

This follows the current websocket example shape: the request handler stays on the module's top-level Lambda inputs, then queue workers and WebSocket handlers are added via nested blocks.

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  prefix               = var.prefix
  region               = var.region
  product_display_name = "AK WebSocket Serverless Example"

  queue_mode     = true
  execution_mode = "websocket"

  create_redis_cluster = true
  # No response store: WebSocket mode pushes replies over the connection, and Terraform
  # validation rejects create_*_response_store = true when execution_mode is a websocket mode.

  request_handler = {
    function_name        = "request-handler"
    function_description = "Receives WebSocket requests"
    handler_path         = "lambda_request_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_request_handler.zip"
    timeout              = 45
    memory_size          = 256
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  agent_runner = {
    function_name        = "agent-runner"
    function_description = "Processes chat tasks"
    handler_path         = "lambda_agent_runner.handler"
    package_type         = "Image"
    package_path         = "../dist_agent_runner"
    timeout              = 45
    memory_size          = 512
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  response_handler = {
    function_name        = "response-handler"
    function_description = "Sends responses to connections"
    handler_path         = "lambda_response_handler.handler"
    package_type         = "LocalZip"
    package_path         = "../dist_response_handler.zip"
    timeout              = 45
    memory_size          = 256
  }

  ws_connection_handler = {
    function_name        = "ws-connection-handler"
    function_description = "Handles $connect/$disconnect"
    handler_path         = "lambda_ws_connection_handler.handler"
    package_path         = "../dist_ws_connection_handler.zip"
    timeout              = 45
    memory_size          = 256
  }

  ws_routes = [
    { route = "app" },
    { route = "app_info" }
  ]
}
```

**WebSocket `lambda_ws_connection_handler.py`**: one line. `$connect` authenticates the `?token=` query
parameter through the identity provider in the package's `config.yaml` and keys the connection by the
principal's subject; a missing or refused token closes the connection before it opens:

```python
from agentkernel.aws import WebsocketConnectionHandler

handler = WebsocketConnectionHandler.handler
```

The identity block goes in the `config.yaml` packaged with this Lambda, and the credential of a
`static` provider reaches it as an environment variable from a sensitive Terraform variable:

```yaml
identity:
  provider:
    type: static                 # or oidc / cognito / entra / firebase, see Deploying the Identity Provider
    static:
      principals:
        DEMO_AUTH_TOKEN:
          subject: demo-user
```

```hcl
  ws_connection_handler = {
    # ...
    environment_variables = {
      DEMO_AUTH_TOKEN = var.demo_auth_token   # sensitive variable; not needed with the JWT providers
    }
  }
```

**WebSocket `lambda_request_handler.py`** — routes are registered by **route name** (no leading slash, no HTTP method) because the WebSocket API uses `$request.body.route` for dispatch:

```python
import json
from agentkernel.aws import Lambda


@Lambda.register("app")               # WebSocket route name, no slash/method
def app_handler(event, context):
    return {"response": "Hello from app route"}


@Lambda.register("app_info")
def app_info_handler(event, context):
    payload = json.loads(event.get("body") or "{}")
    return {"response": "Hello from app_info route"}


handler = Lambda.handler
```

Contrast with REST mode where routes use a leading slash and HTTP method:
```python
@Lambda.register("/app", method="GET")    # REST mode: path + method
```

**WebSocket `config.yaml`** (bundled into every Lambda package — `execution.mode`, `websocket_api.chat_route`, queue URLs, and connection table name are all injected automatically by Terraform; only set values that are NOT injected):

```yaml
session:
  type: redis                   # or valkey / dynamodb — not injected, must be set here
  redis:
    prefix: "ak:myapp:"
```

- Authentication is **mandatory** for WebSocket mode: `$connect` validates `?token=<credential>` through the `identity` block in the connection handler's `config.yaml`; the handler refuses to build without the block, and a connection without an accepted token never opens.
- The `authorizer` Terraform block is not supported in WebSocket mode — leave it unset.
- Only `LocalZip` is supported for `ws_connection_handler.package_path`.
- `ws_routes` custom routes must have a matching `@Lambda.register("route_name")` entry. `ws_chat_route` is the built-in AI chat route — it is handled internally by the framework and does **not** need a `@Lambda.register` entry.
- A custom WebSocket route reads the caller with `Lambda.principal(event)`: the router puts the connection's principal (the one `$connect` authenticated) into the event's authorizer context before calling the route. The route reads its own frame from `event["body"]` (any JSON object, never validated as a chat request).

**Required `pyproject.toml` extras for WebSocket mode**:

```toml
dependencies = [
  "agentkernel[openai,api,aws,redis]>=0.10.2"   # add the auth extra for oidc, cognito, entra or firebase
]
```

### D) WebSocket Token Streaming (`websocket_streaming`)

Use this when the client should receive each stream event as soon as it is produced, instead of waiting for the full response.

Same Terraform shape as WebSocket (`request_handler`, `agent_runner`, `response_handler`, `ws_connection_handler`, `ws_routes`) — only `execution_mode` changes, from `"websocket"` to `"websocket_streaming"`. This replaces the removed `execution_mode = "stream"`, which now fails at `terraform plan`:

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  prefix               = var.prefix
  region               = var.region
  product_display_name = "AK Streaming WebSocket Example"

  queue_mode     = true
  execution_mode = "websocket"

  create_redis_cluster           = true
  # create_redis_response_store, create_valkey_response_store, and create_dynamodb_response_store must stay false/unset:
  # The websocket modes push responses over the connection and Terraform
  # validation fails if a response store is enabled for it.

  request_handler       = { ... } # same shape as the websocket modes
  agent_runner          = { ... } # runs ServerlessStreamAgentRunner, streams chunks to output queue
  response_handler      = { ... } # broadcasts each chunk as a STREAM_CHUNK message
  ws_connection_handler = { ... }
  ws_routes             = [ { route = "app" }, { route = "app_info" } ]
}
```

**`config.yaml`** — Terraform injects `AK_EXECUTION__MODE=websocket_streaming`, so nothing beyond the WebSocket config is required. The equivalent `config.yaml` (e.g. to run the same image without Terraform) is:

```yaml
execution:
  mode: websocket_streaming
```

`execution.mode: stream` was removed: it fails on the first `AKConfig.get()` with `AKConfigError`. A streaming mode makes `ServerlessAgentRunner.handle()` dispatch to `ServerlessStreamAgentRunner` (queue mode) — no code change needed in the agent runner Lambda beyond the standard `Lambda.handler` entrypoint.

**Message format** — clients receive a sequence of `STREAM_CHUNK` messages instead of one `CHAT_RESPONSE`:

```json
{"type": "STREAM_CHUNK", "delta": "Hello", "done": false, "session_id": "user-1"}
{"type": "STREAM_CHUNK", "delta": " world", "done": false, "session_id": "user-1"}
{"type": "STREAM_CHUNK", "delta": "!", "done": true, "session_id": "user-1"}
```

On an unrecoverable error, the final chunk carries `error` instead of `delta`, with `done: true`.

- Queue disabled (`queue_mode = false`): the request handler Lambda streams tokens directly to the WebSocket client without SQS.
- `create_redis_response_store` / `create_valkey_response_store` / `create_dynamodb_response_store` must be `false` for `websocket` and `websocket_streaming` — Terraform validation enforces this.
- `rest_streaming` is not a Lambda alternative: the Lambda REST router does not stream, so it refuses that pair at router init.
- See [examples/aws-serverless/streaming-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/streaming-openai) for a complete working example.

**Containerized / direct streaming (no Terraform WebSocket setup)**: wherever the built-in FastAPI REST server runs — local/self-hosted, AWS ECS single-container (non-queue) REST, Azure Container Apps, GCP Cloud Run — SSE event streaming can be enabled in `config.yaml`:

```yaml
execution:
  mode: rest_streaming
```

`POST /api/v1/chat` and `/api/v1/chat-multipart` then return `text/event-stream` responses instead of JSON — no queue or WebSocket infrastructure is required for this mode. Under any other mode, including the websocket modes, the direct REST handler returns JSON. With the queue pipeline (`IOHandler`), SSE works on the `in_memory` transport, and on a broker (SQS, Kafka, NATS, Service Bus) with a `redis` or `valkey` response store, the shared stores that can stream chunks; with `dynamodb` (or any store that cannot stream chunks) on a broker, `IOHandler` fails at startup. Not available on AWS Lambda (refused at REST router init), ECS queue mode (rejected at `terraform plan`) or Azure Functions — use `websocket_streaming` over WebSocket on AWS.

### E) API Gateway Authorizer (AWS)

If the user needs token verification on REST routes, include the `authorizer` block. The authorizer
Lambda is one line, with the identity provider coming from the `config.yaml` packaged beside it:

```python
# lambda_auth.py
from agentkernel.aws import APIGatewayAuthorizer

handler = APIGatewayAuthorizer().handle
```

```hcl
authorizer = {
  description           = "API Gateway Lambda Authorizer"
  function_name         = "gateway-authorizer"
  handler_path          = "lambda_auth.handler"
  package_path          = "../dist_auth.zip"
  package_type          = "LocalZip"
  result_ttl_in_seconds = 0
  environment_variables = {
    DEMO_AUTH_TOKEN = var.demo_auth_token   # the static provider's credential; not needed with the JWT providers
  }
}
```

- Package `dist_auth.zip` with `agentkernel[api,aws]` (add `auth` for `oidc`, `cognito`, `entra` or
  `firebase`), `lambda_auth.py` and the `config.yaml` carrying the `identity` block; the other Lambdas
  load the same file without needing the credential.
- An accepted token yields an Allow policy whose `principalId` is the subject and whose context
  carries the principal; a refused, expired or malformed token gets a 401 (the authorizer raises
  `Unauthorized`), a request with no token a Deny (403), with the provider's reason in the
  authorizer's logs only. The request-handler Lambda puts the principal on the chat request; a `Lambda.register` route
  reads it with `Lambda.principal(event)` (the anonymous principal when the API has no authorizer).
- Declare `demo_auth_token` as a `sensitive = true` variable. With an `oidc`, `cognito`, `entra` or
  `firebase` block no variable is needed; clients send the issuer's access token.

Full example: `examples/aws-serverless/openai-auth` (the `static` block, and the Auth0 `oidc` block
in its README); `examples/aws-serverless/openai-cognito` runs the `cognito` provider on a user pool its
Terraform creates; `examples/aws-serverless/schedule-openai` adds the authorizer in front of the
schedule management routes.

### F) Messaging Integrations (Slack, Teams, WhatsApp, Messenger, Instagram, Telegram)

Webhooks run on Lambda in queue mode with `execution_mode = "rest"` or `"rest_polling"` (not the
WebSocket modes): `LambdaWebhookHost` refuses
the streaming modes, since platform adapters deliver whole messages. Wrap the handler in a `LambdaWebhookHost`
in the request-handler Lambda and register its `handle` on the adapter's webhook path:

```python
from agentkernel.aws import Lambda, LambdaWebhookHost
from agentkernel.integration.adapter import WebhookRESTRequestHandler
from agentkernel.slack import SlackInboundAdapter

slack = LambdaWebhookHost(WebhookRESTRequestHandler(SlackInboundAdapter()))


@Lambda.register("/slack/events", method="POST")
def slack_events(event, context):
    return slack.handle(event, context)


handler = Lambda.handler
```

WhatsApp, Messenger and Instagram also register the host's `challenge` for GET on the same path
(`/<platform>/webhook`). Building the host checks the deployment on cold start (REST mode, `sqs`
transport, base-path variables, the adapter's verification secret) and fails the init if any is off.

Terraform:

```hcl
queue_mode                     = true
execution_mode                 = "rest_polling"
create_dynamodb_response_store = true   # still required by the chat route

gateway_endpoints = [
  { path = "/slack/events", method = "POST" },   # Meta platforms: GET and POST on their path
]

request_handler = {
  # ...
  environment_variables = { SLACK_BOT_TOKEN = var.slack_bot_token, SLACK_SIGNING_SECRET = var.slack_signing_secret }
}
response_handler = {
  # ...
  environment_variables = { SLACK_BOT_TOKEN = var.slack_bot_token, SLACK_SIGNING_SECRET = var.slack_signing_secret }
}
# Or keep them out of the environment: ssm_enabled = true, `secret.provider.type: aws_ssm` in config.yaml,
# and /ak/<prefix>/slack_bot_token + /ak/<prefix>/slack_signing_secret in SSM (examples/aws-serverless/slack-openai).
```

- Package the request handler and the response handler with `agentkernel[aws,<platform>]`; keep the
  request-handler package slim (no agent frameworks) so a cold start stays inside Slack's 3 seconds.
- `config.yaml` must declare `execution.queues.type: sqs`.
- **Behind an authorizer**, platforms send no bearer token. Let their routes through with a bypass, and
  turn authorizer caching off, or API Gateway answers 401 before the authorizer runs:

  ```python
  from agentkernel.aws import APIGatewayAuthorizer
  from agentkernel.integration.adapter import WebhookRouteMatcher

  handler = APIGatewayAuthorizer(bypass=WebhookRouteMatcher.for_integrations("slack")).handle
  ```

  ```hcl
  authorizer = {
    # ...
    result_ttl_in_seconds = 0
  }
  ```

- The route must be declared in all three places (the bypass, `Lambda.register`, `gateway_endpoints`).
  Not registered gives a 500; missing from the bypass gives a 403 (the authorizer logs
  `Event validation failed` for a request with no `Authorization` header); a nonzero TTL gives a 401
  that OAK never logs.
- Attachments need `multimodal.enabled` with `create_dynamodb_multimodal_memory_table = true` (or a
  Redis/Valkey store the request handler can reach).
- Full example: `examples/aws-serverless/slack-openai`.

### G) A2A and MCP on Lambda

The request-handler Lambda serves A2A and MCP next to chat in queue mode (`queue_mode = true`) with `rest` or
`rest_polling` (not `websocket` or `websocket_streaming`), on the `sqs` transport. Build `LambdaProtocolHost()` after the agents are registered and
register its `handle` with `@Lambda.register` for every `/a2a` and `/mcp` route, one per verb:

```python
from agentkernel.aws import Lambda, LambdaProtocolHost
from agentkernel.openai import OpenAIModule

OpenAIModule([assistant])
protocol = LambdaProtocolHost()


@Lambda.register("/a2a", method="GET")
@Lambda.register("/a2a", method="POST")
@Lambda.register("/a2a", method="DELETE")
@Lambda.register("/a2a/{proxy+}", method="GET")
@Lambda.register("/a2a/{proxy+}", method="POST")
@Lambda.register("/a2a/{proxy+}", method="DELETE")
def a2a(event, context):
    return protocol.handle(event, context)


@Lambda.register("/mcp", method="GET")
@Lambda.register("/mcp", method="POST")
@Lambda.register("/mcp", method="DELETE")
@Lambda.register("/mcp/{proxy+}", method="GET")
@Lambda.register("/mcp/{proxy+}", method="POST")
@Lambda.register("/mcp/{proxy+}", method="DELETE")
def mcp(event, context):
    return protocol.handle(event, context)


handler = Lambda.handler
```

- Terraform: `enable_a2a_server = true` and/or `enable_mcp_server = true` on the module (one API Gateway method per verb; both need `queue_mode = true` and a REST `execution_mode`, checked at plan).
- Auth: as on ECS, the A2A and MCP routes carry no API Gateway authorizer. The request-handler Lambda authenticates the bearer
  token itself, so the `config.yaml` it carries must have the `identity` block. A2A: a call with no token runs as the anonymous
  principal (an `authorization` block granting `authenticated` refuses it), a bad token gets a 401. MCP (with an `identity` block): no token or a bad one gets a 401 from FastMCP. An authorizer, if any, protects the chat route only.
- Config (the host checks `mcp.stateless_http: true`, the response store and its wait; not the URLs): `mcp.stateless_http: true`, `a2a.url` and `mcp.url` set to the
  API's public URL (stage and base path included; `AK_A2A__URL` / `AK_MCP__URL` in the request handler's `environment_variables`, once the URL is known), and a
  response store with `(retry_count - 1) x delay` at most 27 s (API Gateway stops waiting at 29 s).
- The request handler builds the agent registry, so deploy it as a container image with 2 GB of memory, and set
  `AK_SESSION__TYPE=in_memory` on it (the module gives it no session table in queue mode).
- Limits: 27 s reply wait (API Gateway stops at 29 s), no cross-instance `tasks/{id}` (both task stores are per-process), no streaming, MCP OIDC login discovery unsupported (the root `.well-known` path is not routed, on ECS either).
- Declare it in two places (`@Lambda.register` for each `/a2a` and `/mcp` route and verb, the Terraform flags): not registered gives a 500;
  no flag gives a 403 from API Gateway. There is no authorizer bypass.
- Full example: `examples/aws-serverless/a2a-mcp-openai`.

## AWS Containerized (ECS/Fargate)

### A) Basic Mode (single container, direct execution)

```python
from agentkernel.api import RESTAPI
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

if __name__ == "__main__":
    RESTAPI.run()
```

```hcl
module "containerized_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.10.2"

  prefix               = var.prefix
  region               = var.region
  product_display_name = "AK ECS Deployment"

  rest_service = {
    package_path  = "../dist"
    container_port = 8000
    desired_count  = 2
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  create_dynamodb_memory_table = true
}
```

### B) Scalable Queue Mode (two containers)

Use this for high-throughput or long-running agents. Two separate ECS services share SQS queues:

- **IO container** (`IOHandler`) — Thread 1: FastAPI REST API (the shared pipeline `RequestHandler`); Thread 2: `ResponseHandler`, the output queue consumer → DynamoDB / WebSocket. Thread 2 is actually `queues.output.no_of_consumers` (default 2) parallel polling threads.
- **Agent Runner container** (`AgentRunner`) — runs `queues.input.no_of_consumers` (default 5) parallel threads, each polling the input queue, executing the agent, and putting the result on the output queue.

**`app_rest_service.py`** (IO container entrypoint — NO agent definitions here):

```python
from agentkernel.pipeline import IOHandler

runner = IOHandler.run

if __name__ == "__main__":
    runner()
```

Every REST route carries the identity dependency: add an `identity` block to the image's
`config.yaml` (and a `static` provider's credential to `rest_service.environment_variables`, e.g.
`DEMO_AUTH_TOKEN = var.demo_auth_token`) and bearer tokens are authenticated on every route;
without the block every request runs as the anonymous principal.

**`app_agent_runner.py`** (Agent Runner container entrypoint):

```python
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner

OpenAIModule([...])  # register agents here only

handler = AgentRunner.run

if __name__ == "__main__":
    handler()
```

**`config.yaml`** (same file included in both images — queue URLs and table names are injected by Terraform; `batch_size` is Terraform-only, never set here):

```yaml
execution:
  queues:
    type: sqs              # mandatory in a declared queues block: it is what selects the transport
    input:
      no_of_consumers: 5   # parallel input-poll threads in the Agent Runner container (default 5)
    output:
      no_of_consumers: 5   # parallel output-poll threads in the IO container (default 5)
  response_store:
    type: dynamodb
    retry_count: 30
    delay: 2
session:
  type: dynamodb  # or redis / valkey (create_redis_cluster / create_valkey_cluster)
```

**Terraform:**

```hcl
module "containerized_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.10.2"

  prefix        = var.prefix
  region        = var.region

  rest_service = {
    package_path  = "../dist-rest-service"
    cpu           = 512
    memory        = 1024
    desired_count = 2
    command       = ["python", "app_rest_service.py"]
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  queue_mode = true
  execution_mode   = "rest"   # or "rest_polling"

  # Uncomment with `schedule: {provider: {type: eventbridge}, store: {type: dynamodb}}` in config.yaml
  # enable_scheduling              = true
  # create_dynamodb_schedule_table = true

  queue_config = {
    input_queue_visibility_timeout  = 120
    output_queue_visibility_timeout = 60
    input_queue_create_dlq          = true
    output_queue_create_dlq         = true
  }

  # Agent Runner container — separate image with agent definitions
  agent_runner = {
    cpu           = 1024
    memory        = 2048
    desired_count = 1
    package_path  = "../dist-agent-runner"
    command       = ["python", "app_agent_runner.py"]
    environment_variables = {
      OPENAI_API_KEY = var.openai_api_key
    }
  }

  # Optional: auto-scale Agent Runner based on Input Queue depth
  scaling_config = {
    enabled            = true
    min_count          = 1
    max_count          = 10
    backlog_target     = 5
    scale_in_cooldown  = 180
    scale_out_cooldown = 60
  }

  create_dynamodb_memory_table = true
}
```

**Required `pyproject.toml` extras:**

```toml
dependencies = [
  "agentkernel[openai,api,aws]>=0.10.2"
]
```

**Key rules:**
- Agent definitions (`OpenAIModule([...])`) go in `app_agent_runner.py`. When A2A or agent MCP is enabled in queue mode, import the same agent modules in `app_rest_service.py` too: the IO process builds the A2A catalog and MCP agent tools from its own agent registry.
- `IOHandler` starts two threads via `ThreadRunner`; if the output-consumer pool crashes, sibling consumer threads finish their in-flight message first (graceful drain via a shared `shutdown_event`), then the container exits (`os._exit(1)`) so ECS can restart it. The REST API thread doesn't participate in the drain — it's just terminated at that point.
- `AgentRunner` and `ResponseHandler` are the shared pipeline classes (`agentkernel.pipeline`), the same ones every queue transport uses; `AgentRunner.run()` dispatches to `StreamAgentRunner` (the streaming modes) or `RealtimeAgentRunner` (`realtime`). Extend `ECSSQSConsumer` only for your own custom SQS consumers.

### C) WebSocket modes

A WebSocket API Gateway proxies frames to the ECS REST service via a VPC Link V1 + internal NLB
in front of the existing ALB. Supports both **direct** (`queue_mode = false`, one ECS service,
agent runs inline) and **queue** (`queue_mode = true`, same two-container split as section B,
with the REST/IO service enqueueing chat frames and its Response Handler pushing replies
back over the socket) variants. `execution_mode = "websocket"` delivers the full reply as one
`CHAT_RESPONSE` push; `websocket_streaming` delivers it token-by-token as a sequence of
`STREAM_CHUNK` pushes (terminated by a chunk with `"done": true`) — in queue mode
`AgentRunner.run()` dispatches to `StreamAgentRunner`, which fans out one Output Queue
message per chunk instead of one for the full reply; in direct mode the chat route runs
`ChatService.process_stream_chat_async()` and broadcasts each chunk inline. See
`examples/aws-containerized/openai-stream` (direct mode) or
`examples/aws-containerized/openai-stream-queue-mode` (queue mode) for full streaming examples.
`execution_mode = "stream"` was removed (fails at `terraform plan`), and `rest_streaming`
(SSE) works in ECS queue mode, where the gateway is a REST API with
`responseTransferMode: STREAM`; it needs a Redis or Valkey `execution.response_store`, because
DynamoDB cannot stream chunks. Terraform injects `AK_EXECUTION__MODE` into both the REST service and
the agent runner in every mode, so the two containers always agree.

**`app.py`** (direct/single-container variant; register custom routes before calling `run()`):

```python
from agentkernel.aws import AWSWebsocketAPI
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

# Custom routes receive the frame's raw body and the connection's principal: the identity the
# $connect handshake authenticated through the identity provider in config.yaml.
@AWSWebsocketAPI.register("status")  # bare route name, no leading slash, no HTTP verb
async def status(ctx: dict) -> dict:
    # ctx = {"message": <raw JSON body dict>, "principal": <Principal>}; no BaseRequest schema imposed
    return {"status": "OK", "subject": ctx["principal"].subject}  # dict return -> broadcast as SYSTEM_RESPONSE; None -> no broadcast

if __name__ == "__main__":
    # With no queue configured, AWSWebsocketAPI.run() serves the API alone (direct mode).
    # The $connect handshake validates its ?token= through the identity block in config.yaml;
    # without that block the WebSocket API refuses to start.
    AWSWebsocketAPI.run()
```

Queue mode is different: it splits into `app_rest_service.py` (still `AWSWebsocketAPI.run()`,
which with a queue configured hands off to `IOHandler.run` and pushes replies through API Gateway
to each message's `endpoint_url` — custom routes registered here, no agent definitions) and
`app_agent_runner.py` (`AgentRunner.run`,
`OpenAIModule([...])` here only) — identical shape to section B.

**Terraform:**

```hcl
module "containerized_agents" {
  source  = "yaalalabs/ak-containerized/aws"
  version = "0.10.2"

  providers = { aws = aws, docker = docker }

  prefix        = var.prefix
  region        = var.region
  vpc_id        = var.vpc_id
  private_subnet_ids = var.private_subnet_ids

  rest_service = {
    package_path   = "../dist"
    container_port = 8000
    environment_variables = {
      OPENAI_API_KEY  = var.openai_api_key
      DEMO_AUTH_TOKEN = var.demo_auth_token   # the static identity provider's credential (sensitive variable)
    }
  }

  queue_mode     = false          # or true for the two-container queue variant (see section B)
  execution_mode = "websocket"
  ws_chat_route  = "chat"         # optional, defaults to "chat"
  ws_routes = [                   # every @AWSWebsocketAPI.register(...) route must be listed here too
    { route = "status" },
  ]

  create_dynamodb_memory_table = true
}
```

**Key rules:**
- Auth is **mandatory**: the `identity` block in `config.yaml` is what `$connect` validates `?token=`
  against, and `AWSWebsocketAPI` refuses to start without it. There is no API Gateway authorizer
  for WebSocket mode.
- Every custom route needs both a Python `@AWSWebsocketAPI.register("name")` decorator **and** a
  matching Terraform `ws_routes = [{ route = "name" }]` entry — Python cannot create the API
  Gateway route/integration, so both sides must declare it. `ws_chat_route` is Terraform-only —
  it just names the API Gateway route key that forwards to the container's hardcoded `/ws/chat`
  endpoint; the container never reads it from config, and renaming it needs no Python change.
- The DynamoDB response store is simply never created in WebSocket mode (no `response_store`
  input to set) — replies are always pushed over the connection instead. `gateway_endpoints`
  specifically has a Terraform validation rule rejecting it in the websocket modes.
- Client wire format: `{"route": "chat", "body": {...}}` — the WebSocket API's
  `route_selection_expression` is `$request.body.route`.

## Azure Serverless (Functions + APIM)

### Agent Code Pattern

```python
from agentkernel.azure import AzureFunctions
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

handler = AzureFunctions.handler
```

### Terraform Example

```hcl
module "serverless_agents" {
  source  = "yaalalabs/ak-serverless/azurerm"
  version = "0.10.2"

  prefix               = var.prefix
  region               = var.region
  resource_group_name  = var.resource_group_name
  publisher_email      = var.publisher_email
  product_display_name = "AK Azure Functions Example"

  function_name        = "openai-agents"
  function_description = "Agent Kernel OpenAI Sample Azure Function"
  module_type          = "python"
  package_path         = "../dist.zip"
  create_redis_cluster = true

  create_cosmosdb_cluster = false

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }

  gateway_endpoints = [
    {
      function_name = "AgentFunction"
      path          = "/chat"
      method        = "POST"
    },
    {
      function_name = "CustomFunction"
      path          = "/custom"
      method        = "POST"
    }
  ]
}
```

## Azure Containerized (Container Apps + APIM)

### Terraform Example

```hcl
module "containerized_agents" {
  source  = "yaalalabs/ak-containerized/azurerm"
  version = "0.10.2"

  prefix               = var.prefix
  region               = var.region
  resource_group_name  = var.resource_group_name
  publisher_email      = var.publisher_email
  package_path         = "../dist"
  product_display_name = "AK Azure Container Apps"

  container_port = 8000

  create_cosmosdb_cluster = true

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
}
```

### Queue Mode (Service Bus)

`queue_mode = true` (requires `create_redis_cluster = true`) splits the deployment: the existing Container App
becomes the edge (`IOHandler.run()`, the image's default command), and an ingress-less agent runner app runs
`agent_runner_command` (default `["python", "app_agent_runner.py"]`, i.e. `AgentRunner.run()`) in the same
image, scaled by KEDA on the Service Bus input queue. The module creates the `<prefix>-queues` namespace, the
session-enabled `input`/`output` queues and the managed-identity roles, and injects the queue URLs and the
Redis URL. `config.yaml` declares only the types:

```yaml
execution:
  mode: rest          # or rest_polling
  queues:
    type: servicebus
  response_store:
    type: redis
session:
  type: redis
```

Extras: `agentkernel[openai,api,azure,redis]`. Not supported on Azure queue mode: WebSocket (`websocket`, `websocket_streaming`) and
scheduling. `max_receive_count` is pinned by the module (env beats `config.yaml`). Full example:
`examples/azure-containerized/openai-queue-mode`.

## GCP Serverless (Cloud Run — scale-to-zero)

### Agent Code Pattern

```python
from agentkernel.gcp import CloudRun
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

@CloudRun.register("/app", method="GET")
def app_handler() -> dict:
    return {"status": "ok"}

def main() -> None:
    CloudRun.run()
```

### Terraform Example (with Redis sessions)

```hcl
module "serverless_agent" {
  source  = "yaalalabs/ak-serverless/google"
  version = "0.10.2"

  providers = { google = google, google-beta = google-beta, docker = docker }

  project_id           = var.project_id
  region               = var.region
  prefix               = var.prefix
  product_display_name = "AK GCP Serverless"

  package_path = "${path.module}/../dist"

  create_redis_cluster = true

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }

  gateway_endpoints = [
    { path = "app", method = "GET", overwrite_path = "/app" },
    { path = "app_info", method = "POST", overwrite_path = "/app_info" }
  ]
}
```

### Terraform Example (with Firestore sessions)

```hcl
module "serverless_agent" {
  source  = "yaalalabs/ak-serverless/google"
  version = "0.10.2"

  providers = { google = google, google-beta = google-beta, docker = docker }

  project_id           = var.project_id
  region               = var.region
  prefix               = var.prefix
  product_display_name = "AK GCP Serverless Firestore"

  package_path = "${path.module}/../dist"

  create_firestore_db = true

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
}
```

The module injects `AK_SESSION__TYPE=firestore` and `AK_SESSION__FIRESTORE__COLLECTION_NAME` automatically when `create_firestore_db = true`.

**Required `pyproject.toml` extras:**

```toml
dependencies = [
  "agentkernel[openai,api,gcp]>=0.10.2"      # for Firestore sessions
  # or: "agentkernel[openai,api,redis]>=0.10.2"  # for Redis sessions
]
```

## GCP Containerized (Cloud Run — always-on)

### Agent Code Pattern

Same as GCP Serverless — use `agentkernel.gcp.CloudRun`:

```python
from agentkernel.gcp import CloudRun
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

def main() -> None:
    CloudRun.run()
```

### Terraform Example

```hcl
module "containerized_agent" {
  source  = "yaalalabs/ak-containerized/google"
  version = "0.10.2"

  providers = { google = google, google-beta = google-beta, docker = docker }

  project_id           = var.project_id
  region               = var.region
  prefix               = var.prefix
  product_display_name = "AK GCP Containerized"

  package_path       = "${path.module}/../dist"
  min_instance_count = 1   # always-on — no cold starts
  container_port     = 8000

  create_redis_cluster = true

  environment_variables = {
    OPENAI_API_KEY = var.openai_api_key
  }
}
```

**Key difference from GCP Serverless:** `min_instance_count = 1` keeps at least one instance running at all times, eliminating cold starts.

## GCP Queue Mode (Pub/Sub)

The default for both GCP modules (`queue_mode = true`). One image runs as two Cloud Run services connected by
Pub/Sub, with Memorystore (created automatically) handing replies back:

- the **edge** (the image's `CMD`, `CloudRun.run()`): chat API, publishes requests, returns replies;
- the **agent runner** (`agent_runner.command`, `CloudRunAgentRunner.run()`): a private service Pub/Sub pushes each
  request to. It scales on those pushes, down to zero.

```python
from agentkernel.gcp import CloudRun, CloudRunAgentRunner
from agentkernel.openai import OpenAIModule

OpenAIModule([...])

def main() -> None:
    CloudRun.run()

def runner() -> None:
    CloudRunAgentRunner.run()
```

`config.yaml` declares the transport and stores (Terraform injects only coordinates):

```yaml
execution:
  queues:
    type: pubsub
  response_store:
    type: redis
session:
  type: redis
```

```hcl
module "agents" {
  source  = "yaalalabs/ak-serverless/google" # or ak-containerized
  # ... project_id, region, prefix, package_path, providers
  execution_mode   = "rest"             # or rest_polling
  timeout          = 120                     # cover cold starts of both services
  backend_deadline = 110
  agent_runner = {
    command            = ["python", "-c", "from app import runner; runner()"] # required with the edge's image
    min_instance_count = 0
    max_instance_count = 10
    concurrency        = 5
  }
}
```

- Extras: `agentkernel[openai,api,redis,pubsub]`.
- Enable `pubsub.googleapis.com`.
- the websocket modes and `realtime` are refused at plan and at startup: Cloud Run instances are not individually addressable.
- Pub/Sub waits at most 600 seconds for a push answer: an agent run that takes longer is redelivered and runs a second time. The runner's own timeout is 60 minutes.
- Working example: `examples/gcp-serverless/openai-queue-mode`.

## On-Prem / Kubernetes (Helm Chart)

Deploys the queue pipeline to any Kubernetes cluster: an `io-handler` Deployment (REST API +
Response Handler), an `agent-runner` Deployment (the consumers executing the agents), and an
optional `ws-gateway` Deployment for WebSocket modes. Backing services (Valkey, NATS) are
condition-gated dependencies of the chart; flavors (dev, baremetal, EKS) are values files.

Reference: the chart at `ak-deployment/ak-k8s/` and the end-to-end example at
`examples/k8s/openai-queue-mode/` in the OAK repository.

**Entry files** (one image per component; the chart's `command` defaults match these names):

```python
# app_io_handler.py: the io-handler image
from agentkernel.pipeline import IOHandler

def main():
    IOHandler.run()

if __name__ == "__main__":
    main()
```

```python
# app_agent_runner.py: the agent-runner image (registers the agent modules)
from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner
from agents import Agent

# ... define agents ...
OpenAIModule([...])

def main():
    AgentRunner.run()

if __name__ == "__main__":
    main()
```

```python
# app_ws_gateway.py: only for execution.mode websocket or websocket_streaming
from agentkernel.pipeline import WebSocketGateway

def main():
    WebSocketGateway.run()  # each /ws handshake's ?token= is validated through the identity block

if __name__ == "__main__":
    main()
```

**Config split:** the image's `config.yaml` declares WHAT runs (`execution.mode`, agents,
logging); the chart injects WHERE it runs (broker, response store, session store) as `AK_*`
env vars that override matching `config.yaml` fields. Point `execution.queues.type` at
`nats` (recommended on-prem), `kafka`, or `sqs`, and use a shared response/session store
(`valkey`) on any multi-pod topology.

**Images:** `python:3.12-slim` base, dependencies staged with pip's `--target` layout, one
Dockerfile per component (mirror `examples/k8s/openai-queue-mode/deploy/package.sh`, which
also cross-installs Linux wheels so builds work from macOS).

**Install:**

```bash
helm pull oci://ghcr.io/yaalalabs/charts/agent-kernel --version 0.10.2 --untar   # unpacks the flavor values files
helm install ak oci://ghcr.io/yaalalabs/charts/agent-kernel --version 0.10.2 \
  -f agent-kernel/values-dev.yaml \
  --set ioHandler.image.repository=<io image> \
  --set agentRunner.image.repository=<runner image> --set image.tag=<tag> \
  --set 'extraEnv[0].name=OPENAI_API_KEY' \
  --set 'extraEnv[0].valueFrom.secretKeyRef.name=openai' \
  --set 'extraEnv[0].valueFrom.secretKeyRef.key=api-key'
```

**Model credentials as mounted Secrets (alternative to `extraEnv`):** create the Secret with the key
named exactly like the OAK key, set `secret.provider.type: kubernetes` in the image's `config.yaml`, and
list it in the chart instead of the `extraEnv` flags:

```bash
kubectl create secret generic openai-credentials --from-literal=OPENAI_API_KEY="$OPENAI_API_KEY"
# then add to the install: --set secretStore.enabled=true --set 'secretStore.secrets[0].name=openai-credentials'
```

The chart mounts each Secret read-only at `/var/run/secrets/agentkernel/<name>` on the agent-executing
tier only (agent-runner, or io in the single-process profile). A set environment variable still wins.

The chart version tracks the OAK release (the pin above is the current one); the
flavor values files ship inside the chart, so no repository checkout is needed.
`ak-deployment/ak-k8s/chart` in the repository is for developing the chart itself.

- `values-dev.yaml`: micro-clusters (k3d/kind/microk8s/k3s), single replicas, auto-provisioned
  JetStream, port-forward entry; also documents the single-process profile (one pod,
  `in_memory` transport, zero backing services).
- `values-baremetal.yaml`: Envoy Gateway + MetalLB + cert-manager, NACK-managed JetStream
  objects (`autoProvision: false`), OpenEBS hostpath storage.
- `values-eks.yaml`: AWS Load Balancer Controller gateway classes, EBS gp3, Pod Identity;
  `sqs`, `kafka`, and `nats` all valid.
- WebSocket mode: `--set execution.mode=websocket --set wsGateway.enabled=true` (add
  `--set execution.mode=websocket_streaming` for one `STREAM_CHUNK` per chunk) plus a
  `wsGateway.auth.token` (the shared secret for Response Handler pushes, not a user credential);
  the gateway needs a shared session store for its connection table. The chart validates neither
  value: `execution.mode=stream` still renders, but the pods fail at config load.
- Caller identity: the image's `config.yaml` carries the `identity` block; the io handler and the
  gateway build the provider, and the mount reaches only the agent-executing tier, so in the split
  topology a `static` provider's credential travels as an environment variable from a Secret on those
  two tiers (`kubectl create secret generic demo-credentials --from-literal=DEMO_AUTH_TOKEN=...`, then
  `--set 'ioHandler.extraEnv[0].name=DEMO_AUTH_TOKEN' --set
  'ioHandler.extraEnv[0].valueFrom.secretKeyRef.name=demo-credentials' --set
  'ioHandler.extraEnv[0].valueFrom.secretKeyRef.key=DEMO_AUTH_TOKEN'`, and the same three under
  `wsGateway.extraEnv[0]` when the gateway is on). The per-tier keys keep it off the agent runner, which
  runs the LLM's tools. REST clients send it as a bearer token and WebSocket clients as `?token=`; see
  `examples/k8s/openai-queue-mode`.
- Autoscaling: `keda.enabled=true` scales the agent-runner on queue depth (KEDA prerequisite).

**Verify:**

```bash
kubectl port-forward service/ak-agent-kernel-io 8000:80
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Hello", "session_id": "s1", "agent": "<agent>"}'
```

**Teardown:** `helm uninstall ak` (cluster prerequisites like Gateway API CRDs, KEDA, NACK,
and Strimzi are installed per cluster, never by the chart, so they remain).

## Config and Packaging Notes

### Packaging

For AWS async/scalable deployments, build and package separately:
- **request handler** — `LocalZip`, `S3Zip`, or `Image`
- **agent runner** — `LocalZip`, `S3Zip`, or `Image` (typically `Image` for heavier dependencies)
- **response handler** — `LocalZip`, `S3Zip`, or `Image`
- **ws-connection-handler** — `LocalZip` only (WebSocket mode; no `package_type` field, only `package_path`)
- **authorizer**: `LocalZip`, packaged with `config.yaml` (its `identity` block) and the `auth` extra when the provider is `oidc`, `cognito`, `entra` or `firebase`

Azure serverless uses a single zip `package_path` for the Functions deployment.
Azure containerized uses `package_path` as the Docker build context for Container Apps.

### config.yaml per mode

Each Lambda package must include a `config.yaml`. Most runtime values (`execution.mode`, queue URLs, table names, `max_receive_count`, `websocket_api.chat_route`) are **injected automatically by Terraform as environment variables** and do not need to be set in `config.yaml`. Only the values in the table below must be configured manually:

| Config key | Required in | Notes |
|------------|------------|-------|
| `execution.response_store.type` | request-handler, response-handler (queue modes) | `redis`, `valkey`, or `dynamodb` — not injected |
| `execution.response_store.retry_count` | request-handler (`rest`) | how many times to poll for response |
| `execution.response_store.delay` | request-handler (`rest`) | seconds between polls |
| `session.type` | agent-runner | `redis`, `valkey`, or `dynamodb` — not injected |
| `session.redis.prefix` | agent-runner (Redis sessions) | key namespace prefix |
| `session.valkey.prefix` | agent-runner (Valkey sessions) | key namespace prefix |
| `identity.provider` | authorizer, ws-connection-handler (serverless); rest service (ECS); io handler and ws gateway (Kubernetes); the Functions app (Azure) | the identity provider; a `static` provider's keys name environment variables of that process |

### Timeouts and visibility

- SQS `input_queue_visibility_timeout` must be **>= agent runner Lambda timeout**.
- SQS `output_queue_visibility_timeout` must be **>= response handler Lambda timeout**.
- FIFO queues are used by default; `message_group_id` maps to session ID.

## Prerequisites Checklist

### AWS

- AWS CLI configured (`aws configure`)
- Terraform >= 1.9.5
- S3 bucket for remote state (optional but recommended)
- DynamoDB table for state lock (optional but recommended)
- Container registry access (if `package_type = "Image"`)

### Azure

- Azure CLI logged in (`az login`)
- Terraform >= 1.9.5, <= 1.16.7
- Resource group and subscription permissions
- Storage for remote Terraform state (optional but recommended)

### GCP

- GCP CLI configured (`gcloud auth application-default login`)
- Terraform >= 1.9.5, <= 1.16.7
- Docker installed (for local image building and push to Artifact Registry)
- An existing GCP project with appropriate permissions
- Required APIs enabled: Cloud Run, API Gateway, Artifact Registry, VPC Access

## Deploy

```bash
cd deploy
terraform init
terraform plan
terraform apply
```

Kubernetes deployments use `helm install` / `helm upgrade` instead; see the
On-Prem / Kubernetes section above.

## Teardown

```bash
cd deploy
terraform destroy
```

Kubernetes: `helm uninstall <release>`.

## What to Do Next

- Add capabilities (`ak-add-capabilities`) before production rollout.
- Add tests (`ak-test`) against deployed endpoints.
- Add integrations (`ak-add-integration`) for Slack/WhatsApp/Telegram/Teams.
- Iterate on tools and agents (`ak-build`) and re-run `terraform apply` (or `helm upgrade`).
