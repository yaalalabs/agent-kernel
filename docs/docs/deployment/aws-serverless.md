---
sidebar_position: 3
---

# AWS Serverless Deployment

Deploy agents to AWS Lambda for auto-scaling, serverless execution.

## Execution Modes at a Glance

The serverless stack supports three execution modes (`execution.mode` / Terraform `execution_mode`), with `async` delivering either whole replies or chunks depending on `execution.message_type` (Terraform `message_type`), plus a simple no-queue deployment:

| Mode | Message type | Transport | Reply delivery | Lambdas required |
|------|--------------|-----------|----------------|------------------|
| Simple (no queue) | `complete` | REST | JSON on the same connection | Request handler only |
| `rest_sync` | `complete` | REST | JSON on the same connection - request handler polls the response store server-side | Request handler, agent runner, response handler |
| `rest_async` | `complete` | REST | `202 ACCEPTED` + `request_id`; client polls `GET` | Request handler, agent runner, response handler |
| `async` | `complete` (default) | WebSocket | Single `CHAT_RESPONSE` push when the agent finishes | Request handler, agent runner, response handler, WS connection handler |
| `async` | `delta` | WebSocket | One `STREAM_CHUNK` push per token (`ServerlessStreamAgentRunner`) | Request handler, agent runner (stream), response handler, WS connection handler |
| `rest_sync` | `delta` | REST (SSE) | `data:` frames on the same connection, served by `LambdaStreamServer` behind the Lambda Web Adapter | Request handler (streaming), agent runner (stream), response handler |

`execution_mode = "stream"` was removed and fails at `terraform plan`; use `execution_mode = "async"` with `message_type = "delta"` (in `config.yaml`: `execution.mode: async`, `execution.message_type: delta`).

See [Execution Flow](../architecture/execution-flow) for end-to-end sequence diagrams of each mode.

## SSE Streaming (`rest_sync` + `delta`)

The request-handler Lambda can stream a reply as Server-Sent Events. It runs the same app the ECS deployment runs
(`RESTAPI` with the pipeline `RequestHandler`), served by uvicorn behind the
[AWS Lambda Web Adapter](https://github.com/awslabs/aws-lambda-web-adapter) (LWA), and API Gateway forwards each frame
as it is written.

```mermaid
graph LR
    C[Client] -->|POST chat| GW[API Gateway REST<br/>STREAM integration]
    GW --> RH["Request-handler Lambda<br/>LWA + LambdaStreamServer"]
    RH -->|enqueue| IQ[(SQS input FIFO)]
    IQ --> AR[Agent runner<br/>ServerlessStreamAgentRunner]
    AR -->|one message per chunk| OQ[(SQS output FIFO)]
    OQ --> RS[Response handler]
    RS -->|add_chunk| ST[(Redis / Valkey)]
    ST -->|stream| RH
    RH -->|SSE frames| GW
```

**Turn it on** with the existing Terraform pair. No new variable:

```hcl
queue_mode                  = true
execution_mode              = "rest_sync"
message_type                = "delta"
create_redis_response_store = true # or the Valkey store

request_handler = {
  handler_path = "run.sh"                    # the start script, for a zip package
  package_type = "S3Zip"
  layers       = ["arn:aws:lambda:<region>:753240598075:layer:LambdaAdapterLayerX86:<version>"]
  timeout      = 300                         # bounds the stream; the default is 45 s
  # ...
}
```

`terraform plan` refuses this mode with `queue_mode = false`, with a standard (non-FIFO) queue, with the DynamoDB
response store (it cannot stream chunks), or with an `authorizer`. In this mode the module:

- sets `response_transfer_mode = "STREAM"` and the `/response-streaming-invocations` URI on every request-handler
  integration, with a 15-minute integration timeout
- sets the adapter's environment on the request handler: `AWS_LWA_INVOKE_MODE=response_stream`,
  `AWS_LWA_PORT` and `AK_API__PORT` (8000), `AWS_LWA_READINESS_CHECK_PATH=/health`, and
  `AWS_LAMBDA_EXEC_WRAPPER=/opt/bootstrap` for a zip package.

**The adapter comes from your packaging.** For a zip package, pass the adapter layer ARN, with its version, in
`request_handler.layers`. For an image, copy the extension from a pinned
`public.ecr.aws/awsguru/aws-lambda-adapter:<version>` tag in your Dockerfile. The module references no layer itself.

**The app** is one call. The start script (`run.sh`) runs it, and LWA forwards every request to it:

```python
# app_stream_server.py
from agentkernel.aws import LambdaStreamServer

if __name__ == "__main__":
    LambdaStreamServer.run()  # optionally run(handlers=[...]) for extra RESTRequestHandler routes
```

```sh
#!/bin/sh
# run.sh
cd /var/task
export PYTHONPATH="/var/task:${PYTHONPATH}"
exec python3 app_stream_server.py
```

The request handler only enqueues and streams, so its package needs `agentkernel[api,aws,redis]` (or `valkey`) and no
agent framework. At cold start `LambdaStreamServer` checks the mode, the `sqs` transport, the base-path environment and
a response store that can stream chunks. A failed check is logged in full before the process exits; LWA itself only
reports a readiness timeout.

A2A and agent MCP are not served by `LambdaStreamServer` yet; startup refuses them, and `terraform plan` refuses
`enable_a2a_server` or `enable_mcp_server` in this mode. To serve them, use a non-streaming REST mode (see
[A2A and MCP on Lambda](#a2a-and-mcp-on-lambda)).

**Requests** carry a `session_id`: it names the session and is the FIFO message group that keeps a session's chunks in order. The server generates a `request_id` per request, and the reply stream is keyed on that:

```bash
curl -N -X POST "https://<api-id>.execute-api.<region>.amazonaws.com/<stage>/api/v1/chat" \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"prompt": "Hello", "agent": "triage", "session_id": "<any client id>"}'
```

**Which paths reach the app.** The configured chat path (`/<api_base_path>/<api_version>/<agent_endpoint>`) is mapped
to the app's `/api/v1/chat`, so a non-default `agent_endpoint` works. Every other gateway path reaches the app
unchanged, so it works only when the app serves that full path: `gateway_endpoints = [{ path = "agents", method = "GET"
}]` reaches `/api/v1/agents`. The A2A (`/a2a/...`) and MCP (`/mcp`) mounts sit outside the gateway prefix and are not
reachable in this mode.

**Custom routes** differ from the other modes. A `Lambda.register("app")` function is prefix-free there: the router
adds `/api/v1` for you. In SSE mode you serve a `RESTRequestHandler` at the **full** path instead, and list the same
`gateway_endpoints` entry in both:

```python
# Lambda.handler modes (rest_sync, rest_async, async)
@Lambda.register("app", method="GET")
def app(event, context):
    return {"response": "Hello! from AK 'app'"}
```

```python
# SSE mode: app_stream_server.py
class AppHandler(RESTRequestHandler):
    def get_router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/api/v1/app")  # the full path
        def app_route() -> dict[str, str]:
            return {"response": "Hello! from AK 'app'"}

        return router


LambdaStreamServer.run(handlers=[AppHandler()])
```

```hcl
gateway_endpoints = [{ path = "app", method = "GET" }] # the same in both
```

### Authentication in SSE mode

There is no API Gateway authorizer on the request handler in this mode (`authorization = "NONE"`), as on ECS. The app
authenticates every request through the `identity` block in `config.yaml`. Without an `identity` block every caller is
anonymous.

**Moving from `authorizer`:** a deployment that uses the Lambda authorizer must move its token check into the
`identity` block (see [Identity and access](../advanced/identity-and-access)), then remove `authorizer` from the module
call, before it can turn SSE on. `terraform plan` refuses the two together.

### Limits

:::warning
- A stream lasts up to **15 minutes**. It closes after **5 minutes with no data** on a Regional endpoint, and after
  **30 seconds** on an edge-optimized one.
- The **request-handler Lambda timeout** bounds the stream. The default is 45 s, so raise it.
- **Each open stream holds one request-handler instance** for the whole agent run, and counts against the function's
  concurrency (reserved or account-wide).
- A client that disconnects does **not** stop the function or the agent run, and the function is still billed.
- **A runner retry can repeat text.** When the agent runner fails mid-run, SQS retries the whole run, and the caller
  sees the reply start again. WebSocket delta mode behaves the same way.
- SQS delivers chunks to the response handler in batches, so frames can arrive in short bursts rather than one token
  at a time.
:::

See the [sse-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/sse-openai) example
for a complete deployment.

## Architecture

### Simple Mode: single request-handler Lambda (no queues)
```mermaid
graph LR
    A[User] <--> B[API Gateway]
    B <--> C[Lambda Authorizer]
    B <--> D[Lambda Function]
    D --> E[OAK Runtime]
    E <--> F[Your Agent]
    D <--> G[Redis/ElastiCache]
    D <--> H[DynamoDB]
    
    style C fill:#ff9900,stroke:#fff,stroke-width:2px,color:#fff
    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

### Queue Based Execution: using queues to improve the scalability (recommended for prod)
#### REST SYNC and REST ASYNC modes
```mermaid
graph LR
    A[User] <--> B[API Gateway]
    B <--> C[Lambda Authorizer]
    B <--> D[Request Handler Lambda]
    
    D --> E[SQS Input Queue]
    E --> F[Agent Runner Lambda]
    
    F --> G[SQS Output Queue]
    G --> H[Response Handler Lambda]
    
    H --> I[Response Store]
    I --> D
    
    F <--> J[Session Store]
    F <--> K[Your Agent]
    
    style C fill:#ff9900,stroke:#fff,stroke-width:2px,color:#fff
    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style F fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style H fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

#### ASYNC (WebSocket) mode
```mermaid
graph LR
    A[User] <--> B[WebSocket API Gateway]
    B --> C[WS Connection Handler Lambda]
    B --> D[Request Handler Lambda]
    
    C --> E[DynamoDB Connection Table]
    D --> F[SQS Input Queue]
    F --> G[Agent Runner Lambda]
    
    G --> H[SQS Output Queue]
    H --> I[Response Handler Lambda]
    I --> J[WebSocket API Gateway]
    J --> A
    
    G <--> K[Session Store]
    G <--> L[Your Agent]
    
    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style G fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style I fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

#### ASYNC + delta (WebSocket token streaming) mode: queue-based
```mermaid
graph LR
    A[User] <--> B[WebSocket API Gateway]
    B --> C[WS Connection Handler Lambda]
    B --> D[Request Handler Lambda]

    C --> E[DynamoDB Connection Table]
    D --> F[SQS Input Queue]
    F --> G[Stream Agent Runner Lambda]

    G -->|chunk 1| H[SQS Output Queue]
    G -->|chunk 2| H
    G -->|chunk N done=true| H
    H --> I[Response Handler Lambda]
    I -->|STREAM_CHUNK| J[WebSocket API Gateway]
    J --> A

    G <--> K[Session Store]
    G <--> L[Your Agent]

    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style G fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style I fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

#### ASYNC + delta (WebSocket token streaming) mode: direct (no queues)
```mermaid
graph LR
    A[User] <--> B[WebSocket API Gateway]
    B --> C[WS Connection Handler Lambda]
    B --> D[Request Handler Lambda]

    C --> E[DynamoDB Connection Table]
    D -->|STREAM_CHUNK per token| B
    D <--> F[Session Store]
    D <--> G[Your Agent]

    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style D fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

The request handler receives the incoming API request, the agent runner executes the agent logic, and the response handler persists outbound messages to the configured response store. In queue-backed modes, the three-lambda split keeps request ingestion, execution, and response persistence independent.

In **WebSocket async mode** with `message_type: complete` (the default), the full agent response is buffered and sent as a single `CHAT_RESPONSE` message once the agent finishes.

With `message_type: delta`, each stream event is sent as a separate `STREAM_CHUNK` message as soon as it is produced, giving the client the answer's text deltas, the agent's reasoning, and its tool calls as they happen. With queues enabled, `ServerlessStreamAgentRunner` publishes one SQS message per chunk; the response handler then broadcasts each chunk individually via WebSocket. Without queues, the request handler Lambda streams chunks directly through the WebSocket connection.

## Prerequisites

- AWS CLI configured
- AWS credentials with Lambda/API Gateway permissions
- Open Agent Kernel (OAK) with AWS extras: `uv add "agentkernel[aws]"`
- For authentication: `uv add "agentkernel[api,aws]"`

## Deployment

### 1. Install Dependencies

The dependencies need to be installed in both the main Lambda package and the authorizer package:

**Main Lambda Package:**
```bash
uv add "agentkernel[aws,openai]"
```

**Authorizer Lambda Package:**
```bash
uv add "agentkernel[api,aws]"
```

**Example Deployment Scripts:**

For the main Lambda function (`deploy/deploy.sh`):
```bash
# Install main Lambda dependencies
uv pip install -r requirements.txt --target=dist/data
uv pip install --force-reinstall --target=dist/data agentkernel[openai,redis]
```

For the authorizer Lambda function (`auth_deployment/create_auth_package.sh`):
```bash
# Install authorizer dependencies
uv pip install --force-reinstall --no-deps agentkernel[api,aws] --target=auth_dist
```

### 2. Configure

Refer to [Terraform modules](https://registry.terraform.io/modules/yaalalabs/ak-serverless/aws) for configuration details.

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

module "serverless_agents" {
  source    = "yaalalabs/ak-serverless/aws"
  version   = "0.8.1"
  providers = { aws = aws, docker = docker }

  # ... other configuration
}
```

See the [ak-aws/serverless module docs](https://github.com/yaalalabs/agent-kernel/tree/develop/ak-deployment/ak-aws/serverless#-providers) for details.

### 3. Deploy

```bash
terraform init && terraform apply
```

## Lambda Handler

Your agent code remains the same, just import the Lambda handler:

```python
import json
from agents import Agent as OpenAIAgent
from agentkernel.openai import OpenAIModule
from agentkernel.aws import Lambda

agent = OpenAIAgent(name="assistant", ...)

OpenAIModule([agent])

@Lambda.register("/app", method="GET")
def custom_app_handler(event, context):
    return {"receivedEventPayload": dict(event), "response": "Hello! from AK 'app'"}

@Lambda.register("/app_info", method="POST")
def custom_app_info_handler(event, context):
    payload = json.loads(event.get("body") or "{}")
    return {"receivedEventPayload": dict(event), "request": payload, "response": "Hello! from AK 'app_info'"}

handler = Lambda.handler
```

A registered route receives the raw API Gateway event. It reads the caller with
`Lambda.principal(event)`: the principal the API Gateway authorizer established (from the
authorizer context), or the anonymous principal when the API has no authorizer or a webhook bypass
let the request through. See [Identity and Access](../advanced/identity-and-access.md).

### Path and query parameters

A route can carry path parameters. Query parameters reach every handler as-is in `event["queryStringParameters"]`.

```python
@Lambda.register("/orders/{order_id}", method="GET")
def get_order(event, context):
    order_id = event["pathParameters"]["order_id"]
    params = event.get("queryStringParameters") or {}
    return {"order_id": order_id, "expand": params.get("expand")}
```

Declare the same template in `gateway_endpoints`, with the same parameter name:

```hcl
gateway_endpoints = [
  { path = "orders/{order_id}", method = "GET" },
]
```

The router does no path matching of its own. API Gateway matches the request against its resources and
sends the matched template in `event["resource"]` and the values in `event["pathParameters"]`, and the
router looks the template up among the registered routes. So when two templates overlap, API Gateway's
precedence decides (a static segment beats a `{parameter}` at the same level). Avoid overlapping templates
such as `/a/{x}/c` and `/a/b/{y}`: both match `/a/b/c`, and the containerized (FastAPI) target resolves
that by registration order instead. Path parameters need API Gateway REST in front of the Lambda; a
direct invoke sends no `resource`, so only static routes match there. Function URLs are not supported:
their events carry `rawPath` and `requestContext.http.method`, which the router does not read.

## Lambda Environment Variables

The Lambda router automatically reads the following environment variables to correctly map incoming API paths:

- **API_BASE_PATH**: Base path mapping without leading slash. Example: `api` or `prod`
- **API_VERSION**: Version segment. Example: `v1`
- **AGENT_ENDPOINT**: The default chat endpoint segment. Example: `chat`

These environment variables are automatically configured by the Terraform module based on the `api_base_path`, `api_version`, and `agent_endpoint` variables in your Terraform configuration.

> **NOTE:** If you wrap our Lambda with your own API Gateway and deployment method, you are responsible for setting these environment variables. If they are not provided, only the default chat handler may work and custom routes may not resolve as expected.

> **NOTE: If you want to override base paths you have to define them in the `main.tf` file. Also note that the chat endpoint path which is defined in the `main.tf` file will be using our default chat lambda handler function, therefore it is not possible to define a custom lambda function for the default chat endpoint path**


## API Gateway Authentication

Authentication is configuration, not code. The `identity` block in `config.yaml` names the identity provider: `static` (credentials mapped to principals, the values resolved through the secret capability), `oidc` for Auth0, Keycloak, Okta or any other OpenID Connect issuer, `cognito`, `entra`, `firebase`, or a dotted path to your own `IdentityProvider`. The framework's Lambda entry points authenticate through it: the API Gateway authorizer Lambda for the REST modes, and the WebSocket connection handler Lambda for the `async` WebSocket mode, which keys every connection by the authenticated subject and therefore cannot start without the block. REST modes without an `authorizer` object stay public: every request runs as the anonymous principal. See [Identity and Access](../advanced/identity-and-access.md) for the block's fields and the supported providers.

### When Authentication is Enabled

Authentication infrastructure will only be created if you define an `authorizer` object with all required fields mentioned below in your `main.tf` file:

**Required Fields**:
- `function_name` - Name for the authorizer Lambda function
- `handler_path` - Path to the authorizer Lambda handler (e.g., `auth.handler`)
- `package_type` - Deployment type (`Image`, `LocalZip`, or `S3Zip`)
- `package_path` - Path to authorizer deployment package

**Optional Fields**:
- `description` - Description of the authorizer function (defaults to "API Gateway Lambda Authorizer")
- `result_ttl_in_seconds` - Cache TTL for authorization results (default: 150)
- `timeout` - Authorizer Lambda timeout in seconds (default: 30)
- `memory_size` - Authorizer Lambda memory size in MB (default: 128)
- `layers` - List of Lambda layer ARNs to attach (default: [])
- `environment_variables` - Environment variables for authorizer

**Important Notes**:
- For the WebSocket mode (`execution_mode = "async"`, either `message_type`), the `authorizer` object **cannot** be set; authentication is handled exclusively by the WebSocket connection handler Lambda
- In WebSocket mode the connection handler authenticates the `?token=` query parameter of `$connect` through the identity provider and keys the connection by the principal's subject
- If the `authorizer` object is not provided or any required field is missing, no authorizer infrastructure will be created and your REST endpoints will be publicly accessible
- In WebSocket mode the connection handler Lambda needs the `identity` block in the `config.yaml` packaged with it (`WebsocketConnectionHandler.handler` raises `AKConfigError` without one)

### Auth Lambda Handler

The authorizer Lambda is one line. There is no validator to write: `APIGatewayAuthorizer` authenticates every request's bearer token through the identity provider named by the `identity` block in the `config.yaml` packaged beside it, and raises `AKConfigError` at startup when that block is missing.

```python
from agentkernel.aws import APIGatewayAuthorizer

handler = APIGatewayAuthorizer().handle
```

An accepted token yields an Allow policy whose `principalId` is the principal's subject and whose context carries the whole principal as JSON; the request-handler Lambda rebuilds it onto the request, so the agent, its tools and its hooks know who is calling. A refused, expired or malformed token gets a 401 (the authorizer raises `Unauthorized`, which API Gateway answers with 401, the status an OAuth client refreshes its token on); a request with no token, or one the authorizer cannot evaluate, is a Deny (403). The provider's reason stays in the authorizer's logs and nothing is in the response.

The `identity` block decides what a valid token is. The examples ship the `static` provider, one credential mapped to a principal; the credential's value is not in the file, the key names a secret the secret capability resolves when the authorizer starts (the environment first), which Terraform passes to the authorizer Lambda from a sensitive variable:

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        DEMO_AUTH_TOKEN:
          subject: demo-user
```

Swap the block for a real issuer and nothing else changes. Auth0, Keycloak, Okta and any other OpenID Connect issuer are served by the `oidc` provider, which validates the token's signature against the issuer's JWKS, its issuer, audience and expiry; Cognito, Entra ID and Firebase have providers of their own (`cognito`, `entra`, `firebase`). The Auth0 block:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://<tenant>.<region>.auth0.com/   # or the custom domain; trailing slash included, as Auth0 issues it
    audience: <the API identifier of your Auth0 API>
    claims:
      groups: https://<your namespace>/roles       # the namespaced claim an Auth0 Action sets; omit if you set none
```

The `oidc`, `cognito`, `entra` and `firebase` providers need the `auth` extra (`agentkernel[auth]`: PyJWT, cryptography, httpx) in the authorizer package; `static` needs nothing extra. See [examples/aws-serverless/openai-auth](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/openai-auth) for the static block, the documented Auth0 block and a test that takes a token from the tenant.

### WebSocket Connection Handler Authentication

For WebSocket mode, authentication is handled by the WebSocket connection handler Lambda, which is also one line. On `$connect` it authenticates the `?token=` query parameter through the identity provider named by the `identity` block in its `config.yaml`, keys the connection by the principal's subject and stores the whole principal beside it for the frames that follow; a missing or refused token closes the connection before it opens, and `$disconnect` removes the record:

```python
from agentkernel.aws import WebsocketConnectionHandler

handler = WebsocketConnectionHandler.handler
```

**Important: the connection handler package must carry the `config.yaml` with the `identity` block, and the handler raises `AKConfigError` without it. The DynamoDB connections table keeps its `user_id` hash key, which now holds the authenticated principal's subject.**

### Terraform Configuration

To enable authentication, configure the authorizer in your `main.tf` by defining the `authorizer` object:

```hcl
module "serverless_agents" {
  # ... other configuration
  
  # Defining API Gateway Authorizer (optional - only creates if all required variables are defined)
  authorizer = {
    description           = "API Gateway Lambda Authorizer"
    function_name         = "gtwy-auth"
    handler_path          = "lambda.handler"
    package_path          = "../auth_deployment/auth_dist.zip"
    package_type          = "S3Zip"  # or "LocalZip" or "Image"
    
    # Optional authorizer settings
    # result_ttl_in_seconds = 0
    environment_variables = {
      # What the identity provider in the authorizer's config.yaml needs: the static provider's
      # credential here (a sensitive variable); nothing for an oidc block.
      "DEMO_AUTH_TOKEN" = var.demo_auth_token
    }
  }
}
```

The Terraform module is unchanged by the identity layer: `handler_path` still names your authorizer entry point, and the authorizer package carries `config.yaml` beside it.

**Required Authorizer Fields (for auth infrastructure creation):**
- `function_name` - Name for the authorizer Lambda function
- `handler_path` - Path to the authorizer handler (e.g., `lambda.handler`)
- `package_type` - Package type (`LocalZip`, `S3Zip`, or `Image`)
- `package_path` - Path to authorizer package (required for all package types)

**Optional Authorizer Fields:**
- `description` - Description for authorizer Lambda function (default: "API Gateway Lambda Authorizer")
- `result_ttl_in_seconds` - Cache TTL for authorizer results (default: 150)
- `environment_variables` - Environment variables for authorizer Lambda

### Deployment Packages

You need two separate deployment packages:

1. **Main Lambda Package** - Contains your agent logic and backend code
2. **Auth Lambda Package** - Contains only the authentication logic (if enabled)

**File Structure Example:**
```
your-project/
├── lambda.py              # Main agent handler
├── lambda_auth.py         # Authorizer handler
├── build.sh               # Build script for dependencies
├── config.yaml            # Configuration file
├── requirements.txt       # Generated dependencies
├── pyproject.toml         # Python project configuration
├── deploy/
│   ├── deploy.sh          # Deployment script
│   ├── main.tf           # Terraform configuration
│   ├── variables.tf      # Terraform variables
│   ├── outputs.tf        # Terraform outputs
│   └── terraform.tfvars  # Terraform variable values
├── dist/                 # Main Lambda package directory
├── dist_auth/            # Authorizer package directory
└── dist_auth.zip         # Authorizer package zip file
```

**Creating the Deployment Packages:**
The deployment script automatically creates both packages:

```bash
#!/bin/bash
set -e # exit if any command in this script fails

# Create main lambda deployment package
echo "Creating main deployment package..."
create_deployment_package() {
    pushd ../
    rm -rf dist
    mkdir -p dist/data
    uv export --no-hashes > requirements.txt
    if [[ ${1-} != "local" ]]; then
      uv pip install -r requirements.txt --target=dist/data
    else
      uv pip install -r requirements.txt --target=dist/data  --find-links ../../../ak-py/dist
      uv pip install --force-reinstall --target=dist/data --find-links ../../../ak-py/dist agentkernel[openai,redis,auth] --no-cache-dir
    fi
    cp -r lambda.py config.yaml dist/data
    popd || exit 1
    cp Dockerfile ../dist/
}

# Create auth deployment package
echo "Creating auth deployment package..."
create_auth_deployment_package() {
    pushd ../
    rm -rf dist_auth dist_auth.zip
    mkdir -p dist_auth
    if [[ ${1-} != "local" ]]; then
        uv pip install --force-reinstall --no-deps agentkernel[api,aws,auth] --target=dist_auth
    else
        uv pip install --force-reinstall --no-deps agentkernel[api,aws,auth] --target=dist_auth --find-links ../../../ak-py/dist
    fi
    uv pip install --group auth --target=dist_auth
    # The authorizer reads the identity block from config.yaml.
    cp -r lambda_auth.py config.yaml dist_auth/
    cd dist_auth && zip -r ../dist_auth.zip .
    popd || exit 1
}

create_deployment_package $1
create_auth_deployment_package $1

# Deploy with Terraform
terraform init
terraform apply
```

The auth package script should run automatically when executing `./deploy.sh`. You can customize the script paths and structure, but you must provide two separate packages to the Terraform configuration via the `package_path` (for main Lambda) and `authorizer.package_path` (for auth Lambda) variables.

## Queue Mode

Queue mode is a Terraform configuration that enables SQS-driven asynchronous processing. When `queue_mode = true`, the infrastructure creates input and output SQS queues, an agent runner Lambda to process queued requests, and a response handler Lambda to store responses. When `queue_mode = false`, only the request handler Lambda is used for direct synchronous processing.

At runtime, queue mode is determined by whether queue URLs are configured in the execution configuration (`execution.queues.input.url`). This allows the same Lambda code to work in both modes based on configuration.

### Lambda Handlers

**If queue mode is disabled, only the request handler is needed. If queue mode is enabled, you need all these Lambda handlers: request handler, agent runner, and response handler. For the WebSocket mode (`execution_mode = "async"`, either `message_type`), you additionally need a WebSocket connection handler.**

#### 1. Request Handler

We can have our normal lambda handler (without having Agents and Modules) and also expose custom routes by registering additional handlers.

> **IMPORTANT NOTE: Agents must not be written and integrated with Modules (eg: `OpenAIModule`, `CrewAIModule`, etc) in this Lambda when using Queue Mode. These Agents and Modules must be defined in the Agent Runner when using Queue Mode**

```python
import json
from agentkernel.aws import Lambda

@Lambda.register("/app", method="GET")
def custom_app_handler(event, context):
    return {"receivedEventPayload": dict(event), "response": "Hello! from AK 'app'"}

@Lambda.register("/app_info", method="POST")
def custom_app_info_handler(event, context):
    payload = json.loads(event.get("body") or "{}")
    return {"receivedEventPayload": dict(event), "request": payload, "response": "Hello! from AK 'app_info'"}

handler = Lambda.handler
```

The custom routes read the caller with `Lambda.principal(event)`, the principal the API Gateway
authorizer put in the authorizer context (anonymous without an authorizer).

The AWS Lambda entrypoint accepts both of the following payload shapes.

```json
{
  "prompt": "Hello agent",
  "agent": "assistant",
  "session_id": "user-123"
}
```

```json
{
  "request_id": "req-123",
  "body": {
    "prompt": "Hello agent",
    "agent": "assistant",
    "session_id": "user-123"
  }
}
```

See [examples/aws-serverless/scalable-openai/lambda_request_handler.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai/lambda_request_handler.py) for the reference implementation.

#### 2. Agent Runner

This Lambda receives the queued request, runs the agent logic, and sends the result to the output queue.

```python
from agents import Agent
from agentkernel.aws import ServerlessAgentRunner
from agentkernel.openai import OpenAIModule

math_agent = Agent(
    name="math",
    handoff_description="Specialist agent for math questions",
    instructions="You provide help with math problems. Explain your reasoning at each step and include examples. If prompted for anything else you refuse to answer.",
)

history_agent = Agent(
    name="history",
    handoff_description="Specialist agent for historical questions",
    instructions="You provide assistance with historical queries. Explain important events and context clearly.",
)

triage_agent = Agent(
    name="triage",
    instructions="You determine which agent to use based on the user's question.",
    handoffs=[history_agent, math_agent],
)

OpenAIModule([triage_agent, math_agent, history_agent])

handler = ServerlessAgentRunner.handle
```

See [examples/aws-serverless/scalable-openai/lambda_agent_runner.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai/lambda_agent_runner.py) for the reference implementation.

> **Streaming (`async` + `delta`)**: When `execution.mode = async` and `execution.message_type = delta`, use `ServerlessStreamAgentRunner` in place of `ServerlessAgentRunner`. The only difference is the import; the handler is the same. `ServerlessStreamAgentRunner` calls the chat service in streaming mode and sends each yielded token chunk as a **separate SQS message** to the output queue, each with a unique deduplication ID. The response handler then broadcasts each message individually to the WebSocket client.

```python
from agents import Agent
from agentkernel.aws import ServerlessStreamAgentRunner
from agentkernel.openai import OpenAIModule

triage_agent = Agent(name="triage", ...)
OpenAIModule([triage_agent])

handler = ServerlessStreamAgentRunner.handle
```

See [examples/aws-serverless/streaming-openai/lambda_agent_runner.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/streaming-openai/lambda_agent_runner.py) for the reference implementation.

#### 3. Response Handler

This Lambda reads the response from the output queue and stores it in the configured response store.

```python
from agentkernel.aws import ResponseHandler


handler = ResponseHandler.handle
```

See [examples/aws-serverless/scalable-openai/lambda_response_handler.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai/lambda_response_handler.py) for the reference implementation.

#### 4. WebSocket Connection Handler (for the async WebSocket mode)

This Lambda handles WebSocket connection lifecycle events (`$connect` and `$disconnect` routes), authenticates the `$connect` token through the identity provider in its `config.yaml`, and stores the connection and its principal in DynamoDB. There is no validator to write:

```python
from agentkernel.aws import WebsocketConnectionHandler

handler = WebsocketConnectionHandler.handler
```

See [examples/aws-serverless/websocket-openai/lambda_ws_connection_handler.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/websocket-openai/lambda_ws_connection_handler.py) for the `message_type: complete` reference implementation, and [examples/aws-serverless/streaming-openai/lambda_ws_connection_handler.py](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/streaming-openai/lambda_ws_connection_handler.py) for the `message_type: delta` reference implementation.

### Lambda Package Creation

The deployment script creates the Lambda artifacts before Terraform runs.

#### Request Handler Package

```bash
create_request_handler_deployment_package() {
    pushd ../
    rm -rf dist_request_handler dist_request_handler.zip
    mkdir -p dist_request_handler
    uv export --no-hashes > requirements.txt
    if [[ ${1-} != "local" ]]; then
      uv pip install -r requirements.txt --target=dist_request_handler
    else
      uv pip install --force-reinstall --target=dist_request_handler --find-links ../../../ak-py/dist agentkernel[aws,redis] --no-cache-dir
    fi
    cp -r lambda_request_handler.py config.yaml dist_request_handler/
    cd dist_request_handler && zip -r ../dist_request_handler.zip .
    popd || exit 1
}
```
This creates `dist_request_handler.zip`.

#### Agent Runner Package

```bash
create_agent_runner_deployment_package() {
    pushd ../
    rm -rf dist_agent_runner
    mkdir -p dist_agent_runner/data
    uv export --no-hashes > requirements.txt
    if [[ ${1-} != "local" ]]; then
      uv pip install -r requirements.txt --target=dist_agent_runner/data
    else
      uv pip install --force-reinstall --target=dist_agent_runner/data --find-links ../../../ak-py/dist agentkernel[aws,openai,redis] --no-cache-dir
    fi
    cp -r lambda_agent_runner.py config.yaml dist_agent_runner/data
    popd || exit 1
    cp Dockerfile.agent_runner ../dist_agent_runner/Dockerfile
}
```
This creates `dist_agent_runner/`.

#### Response Handler Package

```bash
create_response_handler_deployment_package() {
    pushd ../
    rm -rf dist_response_handler dist_response_handler.zip
    mkdir -p dist_response_handler
    uv export --no-hashes > requirements.txt
    if [[ ${1-} != "local" ]]; then
      uv pip install -r requirements.txt --target=dist_response_handler
    else
      uv pip install --force-reinstall --target=dist_response_handler --find-links ../../../ak-py/dist agentkernel[aws,redis] --no-cache-dir
    fi
    cp -r lambda_response_handler.py config.yaml dist_response_handler/
    cd dist_response_handler && zip -r ../dist_response_handler.zip .
    popd || exit 1
}
```
This creates `dist_response_handler.zip`.

#### WebSocket Connection Handler Package (for the async WebSocket mode)

```bash
create_ws_connection_handler_deployment_package() {
    pushd ../
    rm -rf dist_ws_connection_handler dist_ws_connection_handler.zip
    mkdir -p dist_ws_connection_handler
    uv export --no-hashes > requirements.txt
    if [[ ${1-} != "local" ]]; then
      uv pip install -r requirements.txt --target=dist_ws_connection_handler
    else
      uv pip install --force-reinstall --target=dist_ws_connection_handler --find-links ../../../ak-py/dist agentkernel[aws,redis] --no-cache-dir
    fi
    cp -r lambda_ws_connection_handler.py config.yaml dist_ws_connection_handler/
    cd dist_ws_connection_handler && zip -r ../dist_ws_connection_handler.zip .
    popd || exit 1
}
```
This creates `dist_ws_connection_handler.zip`.

The example deployment script runs all package builders before Terraform applies the infrastructure.

### External Artifact Sources (Production)

For production deployments, it is recommended to build and publish Lambda artifacts in CI/CD before running terraform apply. Terraform can then deploy using immutable artifact references (`lambda_package_s3` or `ecr_image_uri`) rather than building artifacts locally.

| Field               | Applicable package types     | Description                                                                                                                                  |
| ------------------- | ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `package_path`      | `LocalZip`, `S3Zip`, `Image` | Path to a local ZIP file, source directory, or Docker build context. Terraform builds/uploads the artifact as needed.                        |
| `lambda_package_s3` | `S3Zip`                      | Existing ZIP artifact in S3: `{ bucket, key, version_id? }`. Terraform deploys directly from the specified object. Set `version_id` (from a versioned bucket) so re-uploading changed code redeploys  |
| `ecr_image_uri`     | `Image`                      | Existing container image URI (for example, `account.dkr.ecr.region.amazonaws.com/repo:tag`). Terraform deploys the specified image directly. |


`package_path` and `lambda_package_s3`/`ecr_image_uri` are mutually exclusive; set only one per handler.

| Package Type | Development                                 | Production                                      |
| ------------ | ------------------------------------------- | ----------------------------------------------- |
| `LocalZip`   | `package_path`                              | Generally not recommended                       |
| `S3Zip`      | `package_path` (Terraform uploads artifact) | `lambda_package_s3` (CI/CD uploads artifact/ Already built and uploaded to S3) |
| `Image`      | `package_path` (Terraform builds image)     | `ecr_image_uri` (CI/CD builds and pushes image/ Already built and pushed to an ECR) |


**Example: scalable queue mode with S3 ZIPs and an ECR image**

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

This pattern is recommended for production: build and upload artifacts in CI/CD, then run `terraform apply` without any local build step. See [examples/aws-serverless/scalable-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai) for a complete working example.

### Updating S3Zip code on redeploy

Terraform only replaces a Lambda's code when one of `s3_bucket`, `s3_key`, `s3_object_version`, or `source_code_hash` changes. If you upload new code to the **same** S3 key in an **unversioned** bucket, none of those change and the function keeps running the old code.

To make `S3Zip` redeploys reliable when you point the module at your own artifact (`lambda_package_s3`):

1. Enable versioning on the bucket that holds the ZIPs.
2. Pass the uploaded object's version through `lambda_package_s3.version_id`.

### API Endpoints

After deployment, the default chat route is:

```text
https://{api-id}.execute-api.us-east-1.amazonaws.com/agents/api/v1/chat
```

The payload examples below use `BaseRunRequest` unless noted otherwise.

#### `rest_sync`

`rest_sync` sends the request to SQS queue and immediately waits for the matching response from the response store. This mode requires both queues and response store to be configured.

**Request**

```bash
curl -X POST https://{api-id}.execute-api.us-east-1.amazonaws.com/agents/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your-token" \
  -d '{
    "prompt": "Hello!",
    "agent": "assistant",
    "session_id": "user-123"
  }'
```

**Response**

```json
{
  "result": "Agent response here",
  "session_id": "user-123"
}
```

#### `rest_async`

`rest_async` uses two requests: one to submit the work, and a second GET request to poll for the response using the returned `request_id`. This mode requires both queues and response store to be configured.

**1. Submit request**

```bash
curl -X POST https://{api-id}.execute-api.us-east-1.amazonaws.com/agents/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Hello!",
    "agent": "assistant",
    "session_id": "user-123"
  }'
```

**Submit response**

```json
{
  "status": "ACCEPTED",
  "request_id": "req-123"
}
```

**2. Poll for the response**

`session_id` is required in the poll body and must match the `session_id` the
response was stored under; the poll endpoint validates this and returns
`NOT_FOUND` on a mismatch, so clients must send back the same `session_id`
used in the original submit request.

```bash
curl -X GET https://{api-id}.execute-api.us-east-1.amazonaws.com/agents/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "request_id": "req-123",
    "session_id": "user-123"
  }'
```

**Poll response**

```json
{
  "result": "Agent response here",
  "session_id": "user-123"
}
```

If the response is not available yet, or the `session_id` does not match the one the
response was stored under, the poll endpoint returns a `NOT_FOUND` body with the
same `request_id` so clients can retry.

#### `async` (WebSocket)

`async` mode uses a WebSocket API for real-time bidirectional communication. The WebSocket API supports multiple routes including the default `chat` route and custom routes.

**WebSocket Connection**

Connect to the WebSocket endpoint with a bearer token in the connection URL. The endpoint URL is constructed by combining the `websocket_api_endpoint_url` and `websocket_api_stage_name` outputs from the serverless module:

```bash
{websocket_api_endpoint_url}/{websocket_api_stage_name}?token=<credential>
```

For example, if the outputs are:
- `websocket_api_endpoint_url = "wss://abc123.execute-api.us-east-1.amazonaws.com"`
- `websocket_api_stage_name = "prod"`

The connection URL would be:
```bash
wss://abc123.execute-api.us-east-1.amazonaws.com/prod?token=<credential>
```

The connection handler authenticates the token through the identity provider in its `config.yaml` and keys the connection by the principal's subject.

**Sending Messages**

Send messages to the `chat` route:

```json
{
  "route": "chat",
  "prompt": "Hello!",
  "agent": "assistant",
  "session_id": "user-123"
}
```

**Receiving Responses (`message_type: complete`)**

With `message_type: complete` (the default) the agent completes, then the full response is broadcast as a single `CHAT_RESPONSE` message:

```json
{
  "type": "CHAT_RESPONSE",
  "result": "Agent response here",
  "session_id": "user-123"
}
```

**Receiving Responses (`message_type: delta`)**

With `message_type: delta` each stream event arrives as a separate `STREAM_CHUNK` message. Every chunk carries `event`, the typed event it was built from, while `delta` appears **only** on a `text_delta`, so boundary and tool-call chunks have no `delta` key at all and the terminal chunk has neither. Reassemble by testing for the key rather than by position. The chunk with `"done": true` signals the end of the stream; if an unrecoverable error occurs, the final chunk contains an `error` field instead. Every chunk also carries the `session_id` from the original request.

```json
{"type": "STREAM_CHUNK", "event": {"type": "message_start", "message_id": "m1", "role": "assistant"}, "done": false, "session_id": "user-123"}
{"type": "STREAM_CHUNK", "delta": "Hello",  "event": {"type": "text_delta", "message_id": "m1", "content": "Hello"},  "done": false, "session_id": "user-123"}
{"type": "STREAM_CHUNK", "delta": " world", "event": {"type": "text_delta", "message_id": "m1", "content": " world"}, "done": false, "session_id": "user-123"}
{"type": "STREAM_CHUNK", "event": {"type": "message_end", "message_id": "m1"}, "done": false, "session_id": "user-123"}
{"type": "STREAM_CHUNK", "done": true, "session_id": "user-123"}
```

Error chunk:
```json
{"type": "STREAM_CHUNK", "error": "Something went wrong", "done": true, "session_id": "user-123"}
```

**WebSocket Message Types**

All messages pushed to the client carry a `type` field:

| Type | Message type | Payload fields |
|------|--------------|----------------|
| `CHAT_RESPONSE` | `complete` | `result`, `session_id` - complete agent response sent once |
| `STREAM_CHUNK` | `delta` | `delta` (token text), `done` (bool), `session_id`; on error: `error`, `done: true`, `session_id` |
| `CHAT_QUEUED` | `complete` / `delta` | `status`, `message`, `request_id` - queue acknowledgement (queue mode only) |
| `SYSTEM_RESPONSE` | both | `status`, `message` - unknown route or internal error |

**Custom Routes**

You can register custom WebSocket routes in your request handler and define them in your Terraform configuration:

**1. Define routes in Terraform:**
```hcl
module "websocket_deployment" {
  # ... other configuration
  
  ws_routes = [
    { route = "notifications" },
    { route = "file_upload" },
    { route = "custom_handler" }
  ]
}
```

**2. Register handlers in your Lambda code:**
```python
import json

from agentkernel.aws import Lambda

@Lambda.register("custom_handler")
def custom_handler(event, context):
    principal = Lambda.principal(event)  # the connection's principal, authenticated at $connect
    frame = json.loads(event.get("body") or "{}")  # the frame as the client sent it
    return {"response": f"Custom route response for {principal.subject}: {frame.get('data')}"}

@Lambda.register("notifications")
def notifications_handler(event, context):
    return {"response": "Notification processed"}
```

**3. Send messages to custom routes:**
```json
{
  "route": "custom_handler",
  "data": "your data"
}
```

**Note**: Custom routes must be defined in both Terraform (`ws_routes`) and registered in your Lambda handler code to function properly.
A custom WebSocket route reads the caller with `Lambda.principal(event)`: WebSocket events carry no
authorizer context, so the router puts there the principal the `$connect` handshake stored with the
connection. The frame is the route's own payload, any JSON object: the router selects the route by
API Gateway's `routeKey` and hands the raw event over without reading the frame as a chat request,
as the ECS and Kubernetes WebSocket gateways do for their custom routes.

### Execution Modes and Response Store

The AWS serverless runtime supports these execution modes:

- `rest_sync` - Synchronous REST: sends request to SQS queue and immediately waits for the matching response from the response store
- `rest_async` - Asynchronous REST: submits request to SQS queue via POST and returns immediately with ACCEPTED status and a request_id, then poll for response via GET using the same request_id
- `async` - WebSocket delivery. Requires WebSocket API and `websocket_api` configuration. Response store is not used. `execution.message_type` picks the delivery:
  - `complete` (default) - Full-response WebSocket: buffers the complete agent response and broadcasts it as a single `CHAT_RESPONSE` message via WebSocket once the agent finishes.
  - `delta` - Event-level WebSocket streaming: sends each stream event as a separate `STREAM_CHUNK` message via WebSocket as soon as it is produced. Uses `ServerlessStreamAgentRunner` when queues are configured, or direct in-Lambda streaming when queues are disabled.

**Queue Mode Interaction**:
- When queues are configured (`execution.queues.input.url` is set), the request handler sends messages to the SQS input queue
- When queues are not configured, the request handler processes requests directly without queuing
- For `async` WebSocket mode with `message_type: complete`, queue mode can be enabled or disabled:
  - Queue enabled: messages go to SQS input queue; the agent runner processes the full request and sends the complete response to the output queue; the response handler broadcasts it via WebSocket as a `CHAT_RESPONSE` message
  - Queue disabled: the request handler Lambda runs the agent directly and broadcasts the full response via WebSocket
- For `async` WebSocket mode with `message_type: delta`, queue mode can be enabled or disabled:
  - Queue enabled: messages go to SQS input queue; `ServerlessStreamAgentRunner` sends each streamed token as a separate SQS message to the output queue; the response handler broadcasts each chunk via WebSocket wrapped in a `STREAM_CHUNK` envelope
  - Queue disabled: the request handler Lambda streams each token directly to the WebSocket client via `STREAM_CHUNK` messages without touching SQS

When you use queue-backed execution, configure the `execution` block:

- `execution.mode` - selects the runtime mode (rest_sync, rest_async, or async)
- `execution.message_type` - `complete` (default) or `delta`; on Lambda `delta` works with `async` (WebSocket) and with `rest_sync` (SSE, served by `LambdaStreamServer`; see [SSE Streaming](#sse-streaming-rest_sync--delta)). `Lambda.handler`'s REST router and `LambdaWebhookHost` still refuse `delta`
- `execution.queues.input.url` - input SQS queue for agent requests (required for rest_sync, rest_async, and optional for async/WebSocket)
- `execution.queues.output.url` - output SQS queue for agent responses (required for rest_sync, rest_async, and optional for async/WebSocket)
- `execution.queues.input.max_receive_count` - input queue receive retry threshold (default: 3)
- `execution.queues.output.max_receive_count` - output queue receive retry threshold (default: 3)
- `execution.response_store.retry_count` - number of response-store lookup attempts (default: 5)
- `execution.response_store.delay` - delay in seconds between lookup attempts (default: 5)
- `execution.response_store.type` - response-store backend selector (`redis`, `valkey`, or `dynamodb`) configured in `config.yaml` only (required for rest_sync and rest_async)
- `execution.response_store.redis.url` - Redis URL for response storage
- `execution.response_store.redis.prefix` - Redis key prefix for response storage, default `ak:responses:`
- `execution.response_store.redis.ttl` - Redis TTL in seconds
- `execution.response_store.valkey.url` - Valkey URL for response storage
- `execution.response_store.valkey.prefix` - Valkey key prefix for response storage, default `ak:responses:`
- `execution.response_store.valkey.ttl` - Valkey TTL in seconds
- `execution.response_store.dynamodb.table_name` - DynamoDB table name for response storage
- `execution.response_store.dynamodb.ttl` - DynamoDB TTL in seconds

The response store is configured as a single object with one selected backend:

**Note**: When using the WebSocket mode (`execution_mode = "async"`, either `message_type`), the response store is not created and not used; responses are broadcast directly through the WebSocket connection. The response store is required only for `rest_sync` and `rest_async` modes. Setting `create_redis_response_store = true`, `create_valkey_response_store = true`, or `create_dynamodb_response_store = true` in Terraform while using a WebSocket mode now fails validation during planning/apply.

```json
{
  "execution": {
    "mode": "rest_async",
    "queues": {
      "input": {
        "url": "https://sqs.us-east-1.amazonaws.com/123456789012/agent-input"
      }
    },
    "response_store": {
      "type": "redis",
      "retry_count": 5,
      "delay": 5,
      "redis": {
        "url": "redis://localhost:6379",
        "prefix": "ak:responses:",
        "ttl": 3600
      }
    }
  }
}
```

Set `response_store.type` to `redis` or `dynamodb`, then provide the matching backend block.

The response handler reads `request_id` from SQS message attributes and stores each response by request ID. For Redis, the message body is stored under the configured key prefix; for DynamoDB, the message is stored in the configured table. The `request_id` and optional `user_id` are carried as SQS message attributes, while the nested `body` is used as the message payload.

Example environment variables:

```bash
export AK_EXECUTION__MODE=rest_async
export AK_EXECUTION__QUEUES__INPUT__URL=https://sqs.us-east-1.amazonaws.com/123456789012/agent-input
export AK_EXECUTION__QUEUES__OUTPUT__URL=https://sqs.us-east-1.amazonaws.com/123456789012/agent-output
export AK_EXECUTION__QUEUES__INPUT__MAX_RECEIVE_COUNT=3
export AK_EXECUTION__QUEUES__OUTPUT__MAX_RECEIVE_COUNT=3
export AK_EXECUTION__RESPONSE_STORE__REDIS__URL=redis://localhost:6379
export AK_EXECUTION__RESPONSE_STORE__REDIS__PREFIX=ak:responses:
export AK_EXECUTION__RESPONSE_STORE__RETRY_COUNT=5
export AK_EXECUTION__RESPONSE_STORE__DELAY=5
```

### WebSocket Configuration

For the WebSocket mode (`execution_mode = "async"`), you need to configure WebSocket API settings in your `config.yaml`. Both message types use the same WebSocket infrastructure; the only difference is how the agent response is delivered to the client (one full message with `message_type = "complete"` vs one chunk per stream event with `message_type = "delta"`).

```yaml
websocket_api:
  connection_table:
    table_name: "websocket-connections"
    ttl: 3600  # Connection TTL in seconds for automatic cleanup
  chat_route: "chat"  # Default route for chat messages
```

This configuration is required for `async` with **either** message type.

**Environment Variables**:

```bash
export AK_WEBSOCKET_API__CONNECTION_TABLE__TABLE_NAME=websocket-connections
export AK_WEBSOCKET_API__CONNECTION_TABLE__TTL=3600
export AK_WEBSOCKET_API__CHAT_ROUTE=chat
```

**WebSocket Configuration Parameters**:
- `connection_table.table_name` - DynamoDB table name for storing WebSocket connection mappings. Keyed on `user_id` (partition key, the authenticated principal's subject) and `connection_id` (sort key), with a GSI on `connection_id` for reverse lookups.
- `connection_table.ttl` - TTL in seconds for automatic cleanup of stale connections (DynamoDB TTL attribute `expiry_time`)
- `chat_route` - The default route name for chat messages (default: "chat")

**Terraform WebSocket Route Configuration**:

In your Terraform configuration, you can customize WebSocket routes:

```hcl
module "websocket_deployment" {
  source = "yaalalabs/ak-serverless/aws"
  
  execution_mode = "async"
  
  # Customize the default chat route name
  ws_chat_route = "conversation"
  
  # Add custom routes beyond the default chat route
  ws_routes = [
    { route = "notifications" },
    { route = "file_upload" },
    { route = "status_updates" }
  ]
  
  # ... other configuration
}
```

**Route Naming Rules**:
- Route names must contain only alphanumeric characters, hyphens (-), and underscores (_)
- Route names cannot contain '/' and cannot be empty or whitespace-only
- The `$` prefix is reserved for predefined routes (`$connect`, `$disconnect`, `$default`)
- Custom routes can only be defined when `execution_mode = "async"` (WebSocket mode)

**Available Routes**:
- `$connect` - Handled by WebSocket connection handler (predefined)
- `$disconnect` - Handled by WebSocket connection handler (predefined)  
- `$default` - Fallback route for unmatched messages (predefined)
- `ws_chat_route` - Configurable default chat route (default: "chat")
- `ws_routes` - Additional custom routes as defined in Terraform

The DynamoDB connection table is automatically created by the Terraform module and stores user-to-connection-id mappings for broadcasting messages to the correct WebSocket connections.

### Important: WebSocket Mode with API Gateway Disabled

> **⚠️ WARNING**: When using `execution_mode = "async"` (WebSocket mode, either `message_type`) with `enable_api_gateway = false`, the default response handler will fail because it pushes responses through the WebSocket API Gateway. Without it, there is no endpoint to send messages to.
>
> **Solution**: If you disable the API Gateway in a WebSocket mode, you must provide a custom response handler implementation that handles responses differently (e.g., storing them in a database or routing to an external service). Override the response handler Lambda to implement your custom response delivery mechanism.

### WebSocket Connection Handler Terraform Configuration

When `execution_mode` is `"async"`, set the `ws_connection_handler` block. `package_path` is the only required field:

```hcl
module "serverless_agents" {
  # ...
  execution_mode = "async"
  message_type   = "delta"  # or "complete" (the default when null): one CHAT_RESPONSE per reply

  ws_connection_handler = {
    package_path         = "../dist_ws_connection_handler.zip"
    # Optional overrides (shown with defaults):
    function_name        = "ws-connection-handler"
    function_description = "WebSocket connection handler Lambda for $connect and $disconnect routes"
    handler_path         = "ws_connection_handler.handler"
    timeout              = 30
    memory_size          = 256
    layers               = []
    cloudwatch_logs_retention_in_days = 90
    environment_variables = {}
  }
}
```

Only `LocalZip` package type is supported for the WebSocket connection handler.

The package must carry the `config.yaml` with the `identity` block; pass whatever its provider needs through `environment_variables` (the examples pass the static provider's credential as `DEMO_AUTH_TOKEN` from a sensitive `demo_auth_token` variable).

### Queue Configuration (`queue_config`)

When `queue_mode = true`, the `queue_config` block controls SQS queue behaviour. All fields are optional and have defaults:

```hcl
module "serverless_agents" {
  # ...
  queue_mode = true

  queue_config = {
    # Queue names
    input_queue_name  = "input-queue"
    output_queue_name = "output-queue"

    # Visibility timeouts - must be >= the corresponding Lambda timeout
    input_queue_visibility_timeout  = 60
    output_queue_visibility_timeout = 60

    # Message retention
    input_queue_message_retention_seconds  = 300
    output_queue_message_retention_seconds = 300

    # Dead-letter queues (off by default)
    input_queue_create_dlq                    = false
    input_queue_dlq_message_retention_seconds = 300
    output_queue_create_dlq                    = false
    output_queue_dlq_message_retention_seconds = 300

    # FIFO settings
    fifo_queue                   = true
    content_based_deduplication  = false
    fifo_throughput_limit        = "perMessageGroupId"
    deduplication_scope          = "messageGroup"

    # Encryption
    sqs_managed_sse_enabled           = true
    kms_master_key_id                 = null
    kms_data_key_reuse_period_seconds = null

    # Access control (add ARNs to grant cross-account or cross-role access)
    enable_producer_access = true
    producer_arns          = []
    enable_consumer_access = true
    consumer_role_arns     = []

    # Lambda event source mapping
    batch_size                         = 10
    maximum_batching_window_in_seconds = 0
  }
}
```

**Key constraints enforced by Terraform**:
- `input_queue_visibility_timeout` must be ≥ `agent_runner.timeout`
- `output_queue_visibility_timeout` must be ≥ `response_handler.timeout`
- At most one of `create_redis_response_store`, `create_valkey_response_store`, and `create_dynamodb_response_store` may be `true`

### Scheduling (EventBridge Scheduler)

Deferred and recurring chats run on AWS EventBridge Scheduler, which delivers each occurrence as a
trigger message to the Input Queue. **Scheduling requires `queue_mode = true`**: there is no
non-queue path for it.

| Variable | Description | Type | Default |
|---|---|---|---|
| `enable_scheduling` | Create the EventBridge Scheduler schedule group and the execution role Scheduler assumes to deliver triggers to the Input Queue, grant both Lambda roles `scheduler:*Schedule` + `iam:PassRole`, and inject `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME` / `__ROLE_ARN` / `__QUEUE_ARN`. Requires `queue_mode = true`. | `bool` | `false` |
| `create_dynamodb_schedule_table` | Create the DynamoDB schedule store table (partition `task_id`, no sort key, no GSI, TTL on `expiry_time`) and inject its generated name as `AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME` into both Lambdas | `bool` | `false` |

```hcl
queue_mode                     = true
enable_scheduling              = true
create_dynamodb_schedule_table = true
```

**Terraform is only half of it.** The module injects the group, role, queue and table coordinates but
never `schedule.provider.type` or `schedule.store.type`. The application's `config.yaml` must declare
the backends:

```yaml
schedule:
  provider:
    type: eventbridge
  store:
    type: dynamodb
```

Setting the flags without that block leaves scheduling on the in-process `local` provider and
`in_memory` store, which does not survive between Lambda invocations, and the provisioned group and
table sit unused with no error.

`enable_scheduling` also flips the **Input Queue** to `content_based_deduplication = true`. EventBridge
Scheduler cannot set a `MessageDeduplicationId`, so without it two occurrences carrying an otherwise
identical trigger body would collapse into one inside the 5-minute dedup window. Application senders
are unaffected: they always send an explicit `MessageDeduplicationId`, which takes precedence.

Relevant outputs: `schedule_group_name`, `schedule_group_arn`, `scheduler_execution_role_arn`,
`schedule_table_name`, `schedule_table_arn` (each `null` unless the matching flag is set).

**Management routes.** `ScheduleRESTRequestHandler` is a FastAPI router and cannot be mounted on the
Lambda router. Register the same routes on the request handler instead, calling `ScheduleManager`
directly, and read the task id from the path (see [Path and query parameters](#path-and-query-parameters)):

```python
from agentkernel.aws import Lambda
from agentkernel.schedule import ScheduleManager

@Lambda.register("/schedules/{task_id}", method="GET")
def get_schedule(event, context):
    task_id = event["pathParameters"]["task_id"]
    task = ScheduleManager.get().get_task(task_id)
    return task.model_dump(mode="json") if task else (404, {"error": f"Unknown scheduled task {task_id}"})
```

```hcl
gateway_endpoints = [
  { path = "schedules",           method = "GET" },    # list
  { path = "schedules/{task_id}", method = "GET" },    # read
  { path = "schedules/{task_id}", method = "PUT" },    # amend
  { path = "schedules/{task_id}", method = "DELETE" }, # cancel
]
```

These are the containerized routes, path for path. Without an authorizer they are open; resolve the
owner from the caller's token rather than trusting a client-supplied `user_id`.
[`examples/aws-serverless/schedule-openai`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/schedule-openai)
implements all four with ownership checks and error mapping.

For the application side see the [Scheduling guide](../advanced/scheduling.md).

### Secret Resolution (SSM Parameter Store)

Application secrets such as `OPENAI_API_KEY` can be read from AWS SSM Parameter Store instead of being
passed through Terraform as environment variables. One variable, `false` by default and fully
`count`-gated, turns on the infrastructure:

| Variable | Description | Type | Default |
|---|---|---|---|
| `ssm_enabled` | Grant the Lambdas that resolve framework credentials (the request handler; plus the agent runner and the response handler when `queue_mode = true`; never the WebSocket connection handler) `ssm:GetParameter` (and nothing else) on `arn:aws:ssm:<region>:<account>:parameter/ak/<prefix>/*` and inject `AK_SECRET__PREFIX = <prefix>` | `bool` | `false` |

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

For the full example see [examples/aws-serverless/openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/openai),
and for the application side (resolution order, caching, rotation) see the
[Secret Resolution guide](../advanced/secrets.md).

## Messaging integrations

Slack, Teams, WhatsApp, Messenger, Instagram and Telegram run on Lambda in the REST modes
(`rest_sync`, `rest_async`) with `queue_mode = true`. The platform's webhook reaches the
request-handler Lambda, which verifies, acknowledges and enqueues each message; the agent runs behind
the Input Queue; and the response-handler Lambda delivers the reply back to the platform.
[`examples/aws-serverless/slack-openai`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/slack-openai)
deploys the whole path for Slack.

```
Platform --webhook--> API Gateway --> Authorizer (bypass) --> Request-handler Lambda
                                                              LambdaWebhookHost -> WebhookRESTRequestHandler
                                                                   | verify, "thinking...", enqueue
                                                                   v
            Input Queue --> Agent-runner Lambda --> Output Queue --> Response-handler Lambda
                                                                     IntegrationDelivery -> platform API
```

### Receiving webhooks

Wrap the same `WebhookRESTRequestHandler` an app passes to the pipeline's `IOHandler.run` in a
`LambdaWebhookHost`, at module scope in the request-handler Lambda, and register its `handle` on the
adapter's webhook path with `Lambda.register`, like any custom route:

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

WhatsApp, Messenger and Instagram also need their subscription handshake: register the host's
`challenge` for GET on the same path.

```python
whatsapp = LambdaWebhookHost(WebhookRESTRequestHandler(WhatsAppInboundAdapter()))
Lambda.register("/whatsapp/webhook", method="POST")(whatsapp.handle)
Lambda.register("/whatsapp/webhook", method="GET")(whatsapp.challenge)
```

The paths are the adapters' `webhook_path` and `challenge_path`: `/slack/events`, `/teams/messages`,
`/telegram/webhook`, and `/<platform>/webhook` for the three Meta platforms. The Lambda router strips
`/<api_base_path>/<api_version>` and looks the rest up among the registered routes. The host turns the API Gateway event into
the Starlette request every adapter reads, and answers with the status the platform expects: a rejected
signature stays a 401 or 403 rather than becoming a retryable 500.

Declare the route in Terraform through `gateway_endpoints`; it nests under `/<api_base_path>/<api_version>`
like the chat route:

```hcl
gateway_endpoints = [
  { path = "/slack/events", method = "POST" },
]
# WhatsApp, Messenger and Instagram need both GET (the handshake) and POST on their path.
```

`LambdaWebhookHost` checks the deployment when it is built, on cold start, and fails the Lambda's init,
rather than dropping deliveries later, when:

- the handler is not a `WebhookRESTRequestHandler` (`TypeError`);
- `execution.mode` is not `rest_sync` or `rest_async`, or `execution.message_type` is `delta`;
- the queue transport is not `sqs` (set `queue_mode = true` in Terraform and `execution.queues.type: sqs`
  in `config.yaml`);
- `API_BASE_PATH`, `API_VERSION` or `AGENT_ENDPOINT` is unset (the module always sets them);
- the adapter's verification secret is unset: `whatsapp.app_secret`, `messenger.app_secret`,
  `instagram.app_secret` or `telegram.webhook_secret`. Behind the authorizer's bypass the adapter's own
  check is the only one, so an open route would let anyone enqueue a message. Slack
  (`SLACK_SIGNING_SECRET`) and Teams (`teams.app_id`, `teams.app_password`) already refuse to construct
  without theirs.

### Delivering replies

Nothing to configure. The agent runner passes the prebuilt request list (text, stored attachment
references, context) to the agent and copies the message's return address (the `integration`
attribute plus the `reply_*` context) onto the reply. The response handler sees `integration` and
delivers to the platform through its outbound adapter, in every execution mode; integration replies
never touch the response store or the WebSocket. Integration replies are always whole, since a platform has no
streaming consumer: `LambdaWebhookHost` refuses `message_type: delta`. A failed delivery is retried up to
`output_queue_max_receive_count` times, then the user gets the adapter's generic error message.

### Packages and credentials

Both the request-handler and the response-handler packages need `agentkernel[aws,<platform>]`: the
request handler verifies and acknowledges, and the response handler delivers. The platform extras
include FastAPI (and aiohttp for Slack); neither Lambda needs the `api` extra or its server stack.
Pass the platform credentials to both Lambdas through `request_handler.environment_variables` and
`response_handler.environment_variables`.

### Behind an authorizer

Platforms send no bearer token, so an authorizer would deny their webhooks. Give
`APIGatewayAuthorizer` a bypass for the integration routes:

```python
from agentkernel.aws import APIGatewayAuthorizer
from agentkernel.integration.adapter import WebhookRouteMatcher

handler = APIGatewayAuthorizer(bypass=WebhookRouteMatcher.for_integrations("slack")).handle
```

The bypass matches the request's method and path only, never a header: the authorizer event carries
no body, so no signature can be checked there, and a header test could be spoofed onto a chat request.
A matched request gets an Allow for its exact `methodArn` with principal `integration:<name>`, and your
validator is never called. The module passes `API_BASE_PATH` and `API_VERSION` to the authorizer Lambda
so the matcher strips the prefix exactly as the router does.

**Set `authorizer.result_ttl_in_seconds = 0`.** With caching on, API Gateway answers a request that has
no `Authorization` header with 401 before calling the authorizer, so the bypass never gets a say. The
cost is one authorizer call per request, chat routes included.

### Declare the integration in three places

| Where | What |
|---|---|
| Authorizer Lambda | `WebhookRouteMatcher.for_integrations("slack")` |
| Request-handler Lambda | `@Lambda.register("/slack/events", method="POST")` calling `LambdaWebhookHost(WebhookRESTRequestHandler(SlackInboundAdapter())).handle` |
| Terraform | `gateway_endpoints = [{ path = "/slack/events", method = "POST" }]` |

Each mismatch fails quietly from OAK's side:

- In the authorizer and the gateway, but not registered: a 500 from the router's no-route error.
- Registered and in the gateway, but not in the authorizer: a 403. A platform that sends no
  `Authorization` header is denied before your validator runs, with the authorizer logging
  `Event validation failed`; Teams, whose Bot Framework token does arrive in that header, reaches your
  validator and is rejected there.
- A nonzero authorizer TTL: a 401 that OAK never logs, because API Gateway answers before the
  authorizer runs.

### Cold starts and Slack's 3 seconds

Slack expects its 200 within 3 seconds, and a cold start imports Bolt and FastAPI. Keep the
request-handler package slim (no agent frameworks: those belong to the agent runner); remember that
the authorizer call is part of the budget; and use provisioned concurrency or a warm-up schedule for
the request-handler and authorizer Lambdas, configured outside the module for now. A retry Slack sends
because the first attempt timed out is dropped at the edge, so the user still sees one "thinking..."
and one reply.

### Stores

- A response store is still required (`create_dynamodb_response_store = true` is the cheapest), because
  the chat route on the same Lambda polls it. Integration replies never use it.
- Attachments need `multimodal.enabled` with a store every Lambda can reach: adapters download and
  store them at the edge. With `create_dynamodb_multimodal_memory_table = true` the table reaches the
  request handler too, in queue mode. A Redis or Valkey store needs network reach from the request
  handler.

### Limits

- REST modes only. The WebSocket mode (`async`) creates no REST API; run the integrations
  in a second stack in `rest_async`, or on the pipeline.
- Gmail (a poller) is not supported on Lambda.

## A2A and MCP on Lambda

The request-handler Lambda can serve [A2A](../api/a2a-server.md) and [MCP](../api/mcp-server.md) next to the chat route, in the
REST modes (`rest_sync`, `rest_async`) with `queue_mode = true`. Both reach the agent the way chat does: the request handler
enqueues the call, the agent-runner Lambda runs it, and the request handler reads the reply from the response store. The queue
workers are unchanged.
[`examples/aws-serverless/a2a-mcp-openai`](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/a2a-mcp-openai)
deploys the whole path.

```
A2A / MCP client --> API Gateway (no authorizer on these routes)
                                          |
                                          v
                               Request-handler Lambda (authenticates the bearer token)
                               LambdaProtocolHost -> the A2A routes + the MCP mount
                                          |  enqueue, protocol = a2a | mcp
                                          v
                Input Queue --> Agent-runner Lambda --> Output Queue --> Response-handler Lambda
                                          the request handler reads the reply from the response store
```

### Hosting the routes

Build `LambdaProtocolHost` at module scope in the request-handler Lambda and register its `handle` for every route in
`ProtocolPaths.ROUTES`:

```python
from agentkernel.aws import Lambda, LambdaProtocolHost, ProtocolPaths
from agentkernel.openai import OpenAIModule

OpenAIModule([assistant])  # the cards and tools are built from the agents registered in this Lambda
protocol = LambdaProtocolHost()

for path, method in ProtocolPaths.ROUTES:
    Lambda.register(path, method=method)(protocol.handle)

handler = Lambda.handler
```

The host runs the same FastAPI app the pipeline's `IOHandler` serves, so the A2A and MCP code is not copied. Enable the
protocols in `config.yaml` as usual (`a2a.enabled`, `mcp.enabled`, `mcp.stateless_http: true`).

### Terraform

Set the two flags on the `ak-serverless` module. Each adds the `/a2a` or `/mcp` resources to API Gateway, one method per verb
(`GET`, `POST`, `DELETE`), because the Lambda router looks a route up by resource template and verb:

```hcl
module "ak_serverless" {
  # ...
  queue_mode        = true
  enable_a2a_server = true
  enable_mcp_server = true
}
```

Both flags need `queue_mode = true` and are refused with SSE (`rest_sync` + `delta`, see [SSE Streaming](#sse-streaming-rest_sync--delta)), which the module checks at plan. A REST mode is checked when the request handler starts: it refuses `async`.

### Authentication

The A2A and MCP routes carry **no API Gateway authorizer**, the same as on ECS. The request-handler Lambda authenticates the
bearer token itself, through the `identity` block of its own `config.yaml`: A2A reads the caller's principal from it, and
MCP (FastMCP) refuses a missing or bad token.

- **The request handler's `config.yaml` must carry the `identity` block.** Without one, every caller is the anonymous
  principal, exactly as on ECS. An authorizer Lambda on the same API protects the chat route only.
- **A2A:** a call with **no token** reaches the agent as the anonymous principal (API Gateway used to answer such a call with a
  401 when an authorizer sat in front); a call with a **bad token** gets a 401 from the app.
- **MCP:** with an `identity` block, a call with **no token or a bad one** gets a 401 from FastMCP.
- Authenticated-only A2A access is a feature for both deployments (ECS and Lambda), not a Lambda setting.

### Declare the protocols in two places

| Where | What | When it is missing |
|---|---|---|
| Request-handler Lambda | `Lambda.register(path, method=method)(protocol.handle)` for each `ProtocolPaths.ROUTES` | a 500: the router has no route |
| Terraform | `enable_a2a_server`, `enable_mcp_server` | a 403 from API Gateway: no `/a2a` or `/mcp` route |

### Public URL

The agent card advertises `a2a.url`, and MCP names `mcp.url` in its login metadata. Both have to be the API's public URL,
stage and base path included (`https://<id>.execute-api.<region>.amazonaws.com/<stage>/api/v1/a2a`). Set both: they default to `localhost`,
which the host does not check, so a missed second apply leaves the card advertising an address no client can reach. The API id exists only after the API does, so deploy twice: the second apply passes the
first one's URL to the request handler as `AK_A2A__URL` and `AK_MCP__URL`. With a custom domain you know the URL up front.

### Session store

Registering an agent builds the runtime's session store. In queue mode the module gives the request handler no session table
(the agent runner owns the sessions), so a `dynamodb` session type in `config.yaml` fails the request handler at start. Set
`AK_SESSION__TYPE=in_memory` on the request-handler Lambda, as the example does; it never runs an agent and holds no session.

### Limits

- **29 seconds.** API Gateway stops waiting at 29 s. When A2A or agent MCP runs, `(execution.response_store.retry_count - 1) x delay` has to be at most 29, or the host refuses to start.
- **A2A tasks**: `tasks/{id}` across instances is not supported, on Lambda or ECS. Both `a2a.task_store_type` values (`in_memory`, `redis`) keep tasks in the memory of one process.
- **No streaming**: `message:stream` and streamed MCP replies are not supported.
- **MCP login metadata** (RFC 9728, with an OpenID identity provider) is served at the root of the host, a path this deployment does not route, so that OAuth discovery is not supported (ECS does not route it either).
- **Memory**: the request handler loads the agents, so deploy it as a container image with far more than the 128 MB default.
- **WebSocket `async` mode** is not supported (#985); direct mode is tracked in #959.

On cold start the host checks what is specific to Lambda (a REST mode, the base-path variables, `mcp.stateless_http: true` since any call can land on another instance, the `sqs` transport, the 29 s budget) and the same topology checks ECS runs (a shared response store, and with `identity.credentials` a shared credential store, since the agent-runner Lambda reads the caller's token), and fails the Lambda's init with a message naming the setting. The public URLs are not checked.

## Cost Optimization

### Lambda Configuration

Memory: 512 MB
Timeout: 30

Refer to [Terraform modules](https://registry.terraform.io/modules/yaalalabs/ak-serverless/aws) to update the configurations.


### Cold Start Mitigation

- Use provisioned concurrency for critical endpoints
- Keep Lambda warm with scheduled pings
- Optimize package size
- For messaging webhooks, see [Cold starts and Slack's 3 seconds](#cold-starts-and-slacks-3-seconds)

## Fault Tolerance

AWS Lambda deployment is inherently fault-tolerant with fully managed infrastructure.

### Serverless Resilience by Design

Lambda provides built-in fault tolerance without any configuration:

```mermaid
graph TB
    A[API Gateway] --> B{Request Router}
    B --> C[Lambda AZ-1a]
    B --> D[Lambda AZ-1b]
    B --> E[Lambda AZ-1c]
    
    C --> F[Agent Execution]
    D --> F
    E --> F
    
    F --> G[DynamoDB<br/>Multi-AZ]
    
    style B fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style G fill:#3F598A,stroke:#fff,stroke-width:2px,color:#fff
```

**Key Features:**
- Multi-AZ execution automatically
- No infrastructure to manage
- Automatic scaling to demand
- Built-in retry mechanisms
- AWS handles all failures

### Multi-AZ Architecture

**Automatic Distribution:**
- Lambda functions run across all availability zones
- No configuration required
- Survives entire AZ failures
- Transparent to application code

**Benefits:**
- Zone-level isolation
- Geographic redundancy
- No single point of failure
- AWS-managed failover

### Automatic Retry Logic

Lambda automatically retries failed invocations:

**Synchronous Invocations (API Gateway):**
```
1st attempt → Failure
↓
2nd attempt (immediate retry)
↓
3rd attempt (immediate retry)
↓
Error response to client
```

**Error Types with Automatic Retry:**
- Function errors (unhandled exceptions)
- Throttling errors (429)
- Service errors (5xx)
- Timeout errors

### Scaling and Availability

**Infinite Scaling:**
- Automatically scales to handle any number of requests
- Each request can run in isolated execution environment
- No capacity planning needed
- No manual intervention required

**Concurrency Management:**
```hcl
# Optional: Reserve capacity for critical functions
resource "aws_lambda_function" "agent" {
  reserved_concurrent_executions = 100
}

# Optional: Provisioned concurrency (eliminates cold starts)
resource "aws_lambda_provisioned_concurrency_config" "agent" {
  provisioned_concurrent_executions = 10
}
```

**Benefits:**
- Handle traffic spikes automatically
- No over-provisioning
- Pay only for actual usage
- No capacity limits (within AWS quotas)

### State Persistence with DynamoDB

Serverless-native state management with maximum resilience:

```bash
export AK_SESSION__TYPE=dynamodb
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions
```

**DynamoDB Fault Tolerance:**
- **Multi-AZ replication** - Data replicated across 3 AZs automatically
- **Point-in-time recovery (PITR)** - Restore to any second in last 35 days

:::tip
For detailed DynamoDB session configuration and best practices, see the [Session Management](https://github.com/yaalalabs/agent-kernel/tree/develop/docs/docs/core-concepts/session.md) documentation.
:::
- **Continuous backups** - Automatic and continuous
- **99.999% availability SLA** - Five nines uptime
- **Global tables** (optional) - Multi-region replication


### Recovery Time and Point Objectives

**Recovery Time Objective (RTO):**
- Function failure: < 1 second (automatic retry)
- AZ failure: 0 seconds (multi-AZ by default)
- Region failure: Requires multi-region setup

**Recovery Point Objective (RPO):**
- DynamoDB: Continuous (synchronous multi-AZ replication)
- Data loss: 0 (with proper DynamoDB configuration)

### Fault Tolerance Benefits

**Compared to Traditional Servers:**
- ✅ No server failures (serverless)
- ✅ No patching required (managed by AWS)
- ✅ No capacity planning
- ✅ Automatic scaling
- ✅ Built-in redundancy

**Compared to ECS:**
- ✅ Zero infrastructure management
- ✅ Infinite scaling
- ✅ Pay only for usage
- ⚠️ Higher latency (cold starts)
- ⚠️ 15-minute execution limit

[Learn more about fault tolerance →](https://github.com/yaalalabs/agent-kernel/tree/develop/docs/docs/core-concepts/fault-tolerance.md)

## Session Storage

For serverless deployments, use DynamoDB or ElastiCache Redis for session persistence:

### DynamoDB (Recommended for Serverless)

```bash
export AK_SESSION__TYPE=dynamodb
export AK_SESSION__DYNAMODB__TABLE_NAME=agent-kernel-sessions
export AK_SESSION__DYNAMODB__TTL=3600  # 1 hour
```

**Benefits:**
- Serverless, fully managed
- Auto-scaling
- No cold starts
- Pay-per-use
- AWS-native integration

**Requirements:**
- DynamoDB table with partition key `session_id` (String) and sort key `key` (String)
- Lambda IAM role with DynamoDB permissions (`dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DescribeTable`)

### ElastiCache Redis

```bash
export AK_SESSION__TYPE=redis
export AK_SESSION__REDIS__URL=redis://elasticache-endpoint:6379
```

**Benefits:**
- High performance
- Shared cache across functions

**Note:** Redis requires VPC configuration for Lambda, which can impact cold start times.

### ElastiCache for Valkey

```bash
export AK_SESSION__TYPE=valkey
export AK_SESSION__VALKEY__URL=valkey://elasticache-endpoint:6379  # valkeys:// for SSL
```

Provision the cluster with `create_valkey_cluster = true` (the module injects
`AK_SESSION__VALKEY__URL` automatically). Valkey is the open-source Redis fork; it is offered on
ElastiCache at a lower price point than the Redis OSS engine and is wire-compatible with Redis.
Requires the `agentkernel[valkey]` extra and, like Redis, VPC configuration for the Lambda.

## Monitoring

CloudWatch metrics automatically available:
- Invocation count
- Duration
- Errors
- Concurrent executions

## Best Practices

- Use DynamoDB for session storage (serverless-native)
- Alternatively, use Redis for session storage if already using ElastiCache
- Set appropriate timeout (30-60s for LLM calls)
- **Security**: Authentication is mandatory for WebSocket mode and recommended for REST modes - configure an `identity` block and deploy the authorizer Lambda for the REST API
- **Performance**: If using authentication, cache authorizer results with appropriate TTL
- **Monitoring**: Monitor authorizer latency and error rates separately
- **Deployment**: Always create separate packages for each Lambda function (request handler, agent runner, response handler, WebSocket connection handler if applicable)
- **WebSocket**: Package `config.yaml` with the connection handler; connections are keyed by the authenticated principal's subject
- **WebSocket**: Configure appropriate TTL for DynamoDB connection table to clean up stale connections
- **WebSocket**: Use custom routes to organize different message types in WebSocket mode

## Example Deployments

| Example | Mode | Queues | Description |
|---------|------|--------|-------------|
| [scalable-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/scalable-openai) | `rest_sync` / `rest_async` | Yes | REST API with SQS-backed queue processing |
| [websocket-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/websocket-openai) | `async` | Yes | Full-response WebSocket delivery |
| [streaming-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/streaming-openai) | `async` + `message_type: delta` | Yes | Event streaming over WebSocket with `ServerlessStreamAgentRunner` |
| [sse-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/sse-openai) | `rest_sync` + `message_type: delta` | Yes | SSE streaming from Lambda with `LambdaStreamServer` behind the Lambda Web Adapter, Redis response store and `identity` auth |
| [openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/openai) | `rest_sync` | Yes | REST API with SQS-backed queue processing, with the OpenAI key read from SSM Parameter Store (`ssm_enabled`); also the base deployment the weekly integration test pipeline's other `aws-serverless` examples reuse the VPC/subnets/security groups of |
| [schedule-openai](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/schedule-openai) | `rest_sync` | Yes | Deferred and recurring chats on EventBridge Scheduler with a DynamoDB schedule store |
| [openai-langfuse-trace-evaluation](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless/openai-langfuse-trace-evaluation) | `rest_sync` | Yes | Grades the agent's Langfuse traces with Opik LLM judges behind custom `/eval` and `/check` routes (an asynchronous self-invocation runs the judges) and stores the results in DynamoDB |

See [examples/aws-serverless](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/aws-serverless) for all available examples.