# Open Agent Kernel with MCP enabled on ECS

This project demonstrates how to deploy an **Open Agent Kernel (OAK)** running containerized agents on **AWS ECS** with **MCP (Model Context Protocol)** enabled.
Agents are exposed as MCP tools and can be accessed via both the **REST API** and the **MCP Client API**.

---

## Features

* Containerized OAK running on AWS ECS
* MCP server enabled and exposed via `/mcp` endpoint
* Supports Smolagents and OpenAI Agent SDK agents
* Agents automatically registered as MCP tools
* Redis-backed state (optional)

The deployment runs two ECS services over SQS:

* the **rest service** (`server.py`) serves the REST API and the MCP server. Each chat request and each MCP
  agent-tool call goes on the SQS input queue, and its reply is read back from the DynamoDB response store;
* the **agent runner service** (`app_agent_runner.py`) takes each request off the queue and runs the agent.

Both load the agents from `app_agents.py`: the agent runner runs them, and the rest service needs them because MCP
builds one tool per agent from the agents its process knows. Expect each reply to take at least about one second,
since the reply is picked up by polling the store. `stateless_http: true` keeps every MCP request self-contained,
so any task behind the load balancer can serve it.

---

## Enabling MCP in Terraform

MCP support is enabled directly through the Terraform module by setting:

```hcl
enable_mcp_server = true
```

This automatically creates an MCP endpoint at:

```
/<api_base_path>/<api_version>/mcp
```

### Example `main.tf`

```hcl
# Containerized module configuration for deploying MCP in ECS
module "containered_agents" {
  source    = "yaalalabs/ak-containerized/aws"
  version   = "0.8.1"
  providers = { aws = aws, docker = docker }

  # Basic ECS configuration
  prefix               = var.prefix
  container_type       = "ecs"
  region               = var.region

  vpc_id             = "vpc-09033229d67314c1c"
  private_subnet_ids = [ "subnet-00e888e445f16d1b1","subnet-0ab5240262cd77119" ]

  product_display_name = "MCP Containerized Example"

  # Optional dependencies
  create_redis_cluster = true

  # Enable MCP server
  enable_mcp_server = true  # MCP endpoint => /<api_base_path>/<api_version>/mcp

  # OPENAI_API_KEY is read from SSM (/ak/<prefix>/openai_api_key) via config.yaml's aws_ssm secret provider
  ssm_enabled = true

  # Every request goes through SQS to the agent runner service
  queue_mode     = true
  execution_mode = "rest_sync"

  # REST service (container build and networking): the REST API and the MCP server
  rest_service = {
    package_path   = "../dist-rest-service"
    container_port = 8000
    command        = ["python", "server.py"]
  }

  # Agent runner service: runs the agents
  agent_runner = {
    package_path = "../dist-agent-runner"
    command      = ["python", "app_agent_runner.py"]
  }
}
```

---

## MCP Configuration (`config.yaml`)

In addition to Terraform, MCP must be enabled at the application level using `config.yaml`.

### Example `config.yaml`

```yaml
mcp:
  enabled: true
  expose_agents: true
  stateless_http: true  # recommended for load-balanced/recyclable ECS deployments
```

> **Endpoint**: The MCP server is always mounted internally at `/mcp` on the main API server. If you are connecting directly to the app, the internal URL is `http://{api.host}:{api.port}/mcp` (and `api.port` controls that port). In this AWS deployment, the external/public endpoint may include additional gateway or base-path prefixes, for example `/<api_base_path>/<api_version>/mcp`.

### Configuration Explanation

| Field              | Description                                                                                      |
| ------------------ | ------------------------------------------------------------------------------------------------ |
| `enabled`          | Enables the MCP server                                                                           |
| `expose_agents`    | Automatically exposes agents as MCP tools                                                        |
| `stateless_http`   | Older (2025-11-25) clients only: no `Mcp-Session-Id`, any replica answers (default: `false`)     |


Every agent becomes an MCP tool unless its descriptor says otherwise. To keep one off MCP, list the surfaces it
should be on under `registry.agents.<agent>.surfaces` (for example `[rest]`). Each tool is described by the
description the agent declares, which `app_agents.py` sets with `Module.describe`; an agent's instructions are never
published.

> **Both Terraform (`enable_mcp_server = true`) and `config.yaml` MCP settings are required** for MCP to work correctly.

---

## MCP Endpoint

Once deployed, the MCP endpoint will be available at:

```
https://<invoke-url>/<api_base_path>/<api_version>/mcp
```

Example:

```
https://<api-id>.execute-api.<region>.amazonaws.com/agents/api/v1/mcp
```

This endpoint supports MCP clients such as `fastmcp`.

---

## OAK Overview

This package contains a demo of **OAK** running agents built with:

* Smolagents
* OpenAI Agent SDK

Agents run in a single runtime and are exposed as **MCP tools**, allowing:

* Tool discovery
* Remote tool execution
* Structured agent interaction via MCP clients

Agents become MCP-accessible when:

```yaml
mcp:
  enabled: true
  expose_agents: true
```

---

## Local Development

### Install dependencies

```bash
./build.sh
```

### Install dependencies in development mode

```bash
./build.sh local
```

---

## Running the Server

```bash
export OPENAI_API_KEY=<OPENAI_API_KEY>
export AK_SECRET__PROVIDER__TYPE=env  # config.yaml reads secrets from SSM on AWS; use the environment locally
# config.yaml names SQS and DynamoDB for AWS. Locally, one process runs the whole pipeline on the in-memory queue.
export AK_EXECUTION__QUEUES__TYPE=in_memory
export AK_EXECUTION__RESPONSE_STORE__TYPE=in_memory
python server.py
```

The server will start on:

```
http://localhost:8000
```

MCP endpoint:

```
http://localhost:8000/mcp
```

---

## Running Tests

```bash
uv run pytest -s
```

---

    