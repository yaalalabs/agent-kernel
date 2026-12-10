---
sidebar_position: 6
---

# Azure Containerized Deployment

Deploy agents to Azure Container Apps for consistent, low-latency execution.

:::note Supported execution modes
Container Apps runs Open Agent Kernel's built-in REST server (`RESTAPI.run`), so it supports synchronous JSON REST **and SSE event streaming** (`execution.mode: rest_sync` with `execution.message_type: delta`) with any built-in framework adapter (OpenAI Agents SDK, CrewAI, LangGraph, Google ADK, Smolagents, Pydantic AI, Microsoft Agent Framework, Claude Agent SDK). Queue-based execution and WebSocket delivery are currently AWS-only; see the [Deployment Overview](./overview#execution-modes).
:::

## Architecture

```mermaid
graph TB
    A[User] --> B[Azure Front Door / App Gateway]
    B --> C[Container App Environment]
    C --> D[Container App Replica 1]
    C --> E[Container App Replica 2]
    C --> F[Container App Replica N]
    
    D --> G[OAK]
    E --> G
    F --> G
    
    G --> H[Azure Cache for Redis]
    G --> I[Cosmos DB]
    
    style C fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

## Prerequisites

- Docker installed
- Azure CLI configured
- Azure Container Registry (ACR) created
- OAK with Azure extras

## Deployment

Refer to [example Azure Container Apps implementation](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/openai-cosmos) which leverages OAK's [terraform module](https://registry.terraform.io/modules/open-agent-kernel/ak-containerized/azurerm) for Container Apps deployment.

The module is provider-agnostic: it does not configure the `azurerm` provider itself, so your root `main.tf` must configure it and pass it into the module explicitly:

```hcl
provider "azurerm" {
  features {}
  resource_provider_registrations = "none"
}

module "container_app" {
  source    = "open-agent-kernel/ak-containerized/azurerm"
  version   = "0.8.1"
  providers = { azurerm = azurerm }

  # ... other configuration
}
```

See the [ak-azure/containerized module docs](https://github.com/open-agent-kernel/agent-kernel/tree/develop/ak-deployment/ak-azure/containerized#-providers) for details.

## Advantages

- **No cold starts** - containers always warm
- **Consistent performance** - predictable latency
- **Better for high traffic** - efficient resource usage
- **Full control** - customize container, resources, etc.
- **High availability** - multi-zone deployment with automatic failover
- **Fault tolerant** - automatic recovery and health-based routing
- **KEDA scaling** - Event-driven autoscaling built-in

## Fault Tolerance

Azure Container Apps deployment provides comprehensive fault tolerance features with extensive configurability.

### Multi-Zone Architecture

Replicas are automatically distributed across availability zones:

```mermaid
graph TB
    A[Azure Front Door / Application Gateway] --> B[Zone 1]
    A --> C[Zone 2]
    A --> D[Zone 3]
    
    B --> E[Replica 1]
    C --> F[Replica 2]
    D --> G[Replica 3]
    
    E --> H[Session Store<br/>Redis/Cosmos DB]
    F --> H
    G --> H
    
    style A fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style H fill:#3F598A,stroke:#fff,stroke-width:2px,color:#fff
```

**Benefits:**
- Survives entire zone failures
- No single point of failure
- Automatic traffic distribution
- Geographic redundancy

### Automatic Replica Recovery

Container Apps maintains desired replica count with automatic recovery:

**Features:**
- Failed replicas automatically restarted
- Desired count maintained at all times
- Rolling deployments with zero downtime
- Gradual replica replacement during updates
- Built-in revision management

### Health Check Configuration

Container Apps performs continuous health monitoring:

**How it works:**
1. Container Apps sends requests to `/health` endpoint periodically
2. Unhealthy replicas removed from load balancer rotation
3. Traffic routed only to healthy replicas
4. Failed replicas replaced automatically
5. Connection draining ensures graceful shutdown

### Auto-Scaling for Resilience

Container Apps auto-scaling maintains capacity during failures and load spikes with KEDA support.

**Auto-scaling triggers:**
- HTTP requests
- CPU utilization
- Memory utilization
- Custom metrics (KEDA scalers)
- Queue depth
- Event Grid events

**Benefits:**
- Automatic capacity adjustment
- Handles traffic spikes
- Compensates for replica failures
- Cost optimization during low traffic
- Scale to zero capability

### Network Resilience

**Connection Draining:**
- Existing connections complete before replica termination
- Configurable timeout
- Prevents abrupt connection drops
- Graceful shutdown process

**Load Balancer Features:**
- Built-in ingress controller
- Session affinity (optional) for stateful apps
- Cross-zone load balancing enabled
- Health-based routing
- Automatic DNS management

### Recovery Time Objectives

**Typical Recovery Times:**
- Replica failure detection: 5-30 seconds (health check interval)
- Replica replacement: 30-60 seconds (container startup)
- Traffic rerouting: Immediate (ingress handles)
- **Total RTO**: < 2 minutes for most failures

**Recovery Point Objectives:**
- With Cosmos DB: Near-zero (multi-region replication)
- With Redis Cluster: < 1 second (automatic failover)

### Configuration Best Practices

**Minimum Replica Count**: Run at least 2 replicas (3+ recommended)
   ```hcl
   min_replicas = 3
   max_replicas = 10
   ```

**Health Probes**: Configure liveness and readiness probes
   ```hcl
   liveness_probe {
     path = "/health"
     port = 8080
     interval_seconds = 10
     timeout = 3
     failure_threshold = 3
   }
   
   readiness_probe {
     path = "/health"
     port = 8080
     interval_seconds = 5
     timeout = 3
     failure_threshold = 3
   }
   ```

**Auto-Scaling Rules**: Set up appropriate scaling rules
   ```hcl
   scale_rule {
     name = "http-rule"
     http {
       concurrent_requests = 100
     }
   }
   ```

### Testing Fault Tolerance

**Simulate Failures:**
```bash
# Stop a replica to test auto-recovery
az containerapp replica delete --name my-app --replica-name replica-id

# Simulate zone failure (in test environment)
# Manually stop all replicas in one zone
```

**Validate:**
- Replicas automatically restarted
- No service interruption
- Load balanced across remaining replicas
- Metrics show recovery

[Learn more about fault tolerance →](../core-concepts/fault-tolerance)

## Session Storage

For containerized deployments, use Azure Cache for Redis or Cosmos DB for session persistence.

:::tip
For detailed session storage configuration and best practices, see the [Session Management](/docs/core-concepts/session#storage-backends) documentation.
:::

### Azure Cache for Redis (Recommended for Performance)

```bash
export AK_SESSION__TYPE=redis
export AK_SESSION__REDIS__URL=redis://your-redis-cache.redis.cache.windows.net:6379
export AK_SESSION__REDIS__SSL=flase
export AK_SESSION__CACHE__SIZE=256  # Enable in-memory caching
```

On Tls mode, the connection URL is `rediss://:password@hostname:port`
  
**Benefits:**
- High performance (sub-millisecond latency)
- Low latency
- In-memory speed
- Shared cache across replicas
- Enterprise-tier clustering support

**Use when:**
- You need sub-millisecond latency
- High throughput requirements
- Already using Redis infrastructure

[See Redis configuration details →](/docs/core-concepts/session#redis-storage)

### Cosmos DB (Serverless Option)

```bash
export AK_SESSION__TYPE=cosmosdb

export AK_SESSION__COSMOSDB__CONNECTION_STRING="AccountEndpoint=https://your-account.documents.azure.com:443/;AccountKey=your-key;"
export AK_SESSION__COSMOSDB__TABLE_NAME=sessions

```

**Benefits:**
- Fully managed, serverless
- Auto-scaling
- Multi-region replication
- No infrastructure to maintain
- Pay-per-use pricing

**Use when:**
- You want serverless infrastructure
- Moderate latency is acceptable (single-digit milliseconds)
- Simplified infrastructure management
- Azure-native integration preferred
- Global distribution required

**Requirements:**
- Cosmos DB account with database and container created
- Container App managed identity or connection string with appropriate permissions
- The Terraform module automatically creates the resources and configures permissions when enabled

## Queue Mode (Service Bus)

Set `queue_mode = true` on the `ak-containerized/azurerm` module to split the deployment in two: the
existing Container App becomes the edge (REST behind APIM, `IOHandler.run()`), and a second, ingress-less
agent runner app (`AgentRunner.run()`) works the queue. The module adds:

- A Standard Service Bus namespace (`<prefix>-queues`, key-based access off) with session-enabled `input` and
  `output` queues
- The agent runner app, started with `agent_runner_command` (default `["python", "app_agent_runner.py"]`) in
  the same image, and scaled by KEDA on the input queue's length
- Managed-identity roles for both apps at queue scope

```hcl
module "agent" {
  source               = "open-agent-kernel/ak-containerized/azurerm"
  # ...
  queue_mode           = true
  create_redis_cluster = true   # required: the response store the edge reads replies from
}
```

Your `config.yaml` declares `execution.queues.type: servicebus` and `execution.response_store.type: redis`; the
module injects the queue URLs and the Redis URL. Supported modes are `rest_sync` and `rest_async`. WebSocket
delivery and scheduling are not supported yet (scheduling is tracked in #952). See the
[Queue Mode Guide](../advanced/queue-mode-guide#running-queue-mode-on-azure-service-bus) and
[examples/azure-containerized/openai-queue-mode](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/openai-queue-mode).

## Authentication (Entra ID)

The Container App authenticates every request through the `identity` block of the `config.yaml` packaged
with it; API Management passes the `Authorization` header through unchanged. For Microsoft Entra ID, the
block is `type: entra`, and the module's `environment_variables` fill in the tenant and the API's
application id:

```hcl
  environment_variables = {
    AK_IDENTITY__PROVIDER__ENTRA__TENANT_ID = data.azuread_client_config.current.tenant_id
    AK_IDENTITY__PROVIDER__AUDIENCE         = azuread_application.api.client_id
  }
```

The provider accepts v2.0 tokens only, so the API's app registration sets
`api { requested_access_token_version = 2 }`, and Entra ID issues tokens for it once it has a service
principal in the tenant. See
[examples/azure-containerized/openai-entra](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/openai-entra) and
[Identity and Access](../advanced/identity-and-access.md#microsoft-entra-id-entra).

## Monitoring

Use Azure Monitor Container Insights:
- CPU/Memory utilization
- Replica count
- Network metrics
- Application logs
- Request metrics

## Health Checks

OAK provides a health endpoint:

```python
# Automatically available at /health
# Returns 200 OK if healthy
```

## Application Endpoints

Users can expose their own API endpoints alongside the OAK endpoints without having to do any custom implementation. Refer to [example](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized/crewai).

## Best Practices

- Use at least 2 replicas for high availability
- Configure auto-scaling based on traffic patterns
- Use Azure Cache for Redis for session persistence when latency is critical
- Use Cosmos DB for session persistence for serverless-style infrastructure
- Enable Container Insights for monitoring
- Set up log aggregation with Log Analytics
- Use Azure Key Vault for API keys and secrets
- Enable zone redundancy for production workloads
- Configure appropriate health probes

## Example Deployment

See [examples/azure-containerized](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/azure-containerized)
