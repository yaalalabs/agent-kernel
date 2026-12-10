---
sidebar_position: 1
---

# Deployment Overview

:::warning Direct mode is removed in a later release
A later release of Agent Kernel runs every agent behind a queue: direct mode, the `queue_mode`
Terraform variable, `RESTAPI.run()` and `IOHandler` are removed. See
[Migrate to queue mode](https://kernel.yaala.ai/docs/next/deployment/migrate-to-queue-mode).
:::

Open Agent Kernel (OAK) is a **multi-cloud AI agent runtime** that supports multiple deployment flavors across AWS, Azure, and GCP, from a single REST container to queue-backed, auto-scaling, WebSocket-streaming topologies.

## Deployment Flavors

```mermaid
graph TB
    A[OAK Application] --> B{Deployment Flavor}
    B --> C[Local / CLI]
    B --> D[Self-hosted REST API]
    B --> K[MCP Server]
    B --> L[A2A Server]

    subgraph AWS["AWS"]
        E[Lambda Serverless<br/>REST · Queue · WebSocket · Streaming]
        F[ECS Fargate Containerized<br/>REST · Scalable Queue Mode · WebSocket]
    end

    subgraph AZ["Azure"]
        G[Azure Functions<br/>REST]
        H[Container Apps<br/>REST · SSE Streaming]
    end

    subgraph GCP["GCP"]
        I[Cloud Run Serverless<br/>REST · SSE Streaming · Pub/Sub queue · scale-to-zero]
        J[Cloud Run Containerized<br/>REST · SSE Streaming · Pub/Sub queue · always-on]
    end

    subgraph K8S["On-Prem / Kubernetes"]
        M[Helm Chart · baremetal + EKS<br/>REST · Queue Kafka/NATS · WebSocket · KEDA autoscaling]
    end

    B --> E
    B --> F
    B --> G
    B --> H
    B --> I
    B --> J
    B --> M

    style A fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style E fill:#FF9900,stroke:#fff,stroke-width:2px,color:#fff
    style F fill:#FF9900,stroke:#fff,stroke-width:2px,color:#fff
    style G fill:#0078D4,stroke:#fff,stroke-width:2px,color:#fff
    style H fill:#0078D4,stroke:#fff,stroke-width:2px,color:#fff
    style I fill:#4285F4,stroke:#fff,stroke-width:2px,color:#fff
    style J fill:#4285F4,stroke:#fff,stroke-width:2px,color:#fff
    style M fill:#326CE5,stroke:#fff,stroke-width:2px,color:#fff
```

## Execution Modes

Independently of *where* you deploy, `execution.mode` selects *how* requests are processed and replies delivered, and `execution.message_type` (`AK_EXECUTION__MESSAGE_TYPE`) selects whether a reply arrives whole (`complete`) or as one message per chunk (`delta`). Chat execution always runs on the [queue pipeline](../architecture/overview#the-queue-execution-pipeline): in-process with the default `in_memory` transport on every server flavor, over durable SQS queues on AWS Lambda/ECS, over Pub/Sub on GCP Cloud Run, over Service Bus on Azure Container Apps (`queue_mode`), or over Kafka/NATS on-prem or Kubernetes via the [Helm chart](./onprem-kubernetes). WebSocket delivery runs on API Gateway on AWS and on the pipeline's own [WebSocket gateway tier](../advanced/queue-mode-guide#websocket-delivery-on-the-pipeline-async) everywhere else.

| Mode | Message type | Transport | How the client gets the reply | Queues | Response store | Supported on |
|------|--------------|-----------|-------------------------------|--------|----------------|--------------|
| `rest_sync` (also when `mode` is unset) | `complete` (default) | HTTP | JSON on the same connection (server awaits the store internally) | `in_memory` / SQS FIFO / Kafka / NATS / Pub/Sub / Service Bus | In-memory / DynamoDB / Redis / Valkey | All server flavors (in-process); AWS Lambda, AWS ECS (SQS); GCP Cloud Run (Pub/Sub); Azure Container Apps (Service Bus); Kubernetes (Kafka/NATS/SQS) |
| `rest_sync` (also when `mode` is unset) | `delta` | SSE | One `StreamChunk` per stream event as they are generated, ending with the done chunk | Any transport | Must stream chunks: `in_memory` (one process), `redis` or `valkey` (any transport) | REST API surfaces; not AWS Lambda or the ECS IO container |
| `rest_async` | `complete` only | HTTP | `202 ACCEPTED` + `request_id`, client polls | `in_memory` / SQS FIFO / Kafka / NATS / Pub/Sub / Service Bus | In-memory / DynamoDB / Redis / Valkey | All server flavors (in-process); AWS Lambda, AWS ECS (SQS); GCP Cloud Run (Pub/Sub); Azure Container Apps (Service Bus); Kubernetes (Kafka/NATS/SQS) |
| `async` | `complete` (default) | WebSocket | Single `CHAT_RESPONSE` push when the agent finishes | Any transport | Not used | AWS Lambda, AWS ECS (API Gateway); Kubernetes and self-hosted (the pipeline's gateway tier) |
| `async` | `delta` | WebSocket | One `STREAM_CHUNK` per stream event, ending with `done: true` | Any transport | Not used | AWS Lambda, AWS ECS (API Gateway); Kubernetes and self-hosted (the pipeline's gateway tier) |

`rest_async` with `delta` is rejected when the configuration loads. `execution.mode: stream` was removed: for SSE over REST use `rest_sync` with `message_type: delta`; for chunks over WebSocket use `async` with `message_type: delta`. SSE on a broker transport (SQS, Kafka, NATS, Pub/Sub, Service Bus) needs a shared response store that can stream chunks: `redis` or `valkey` (DynamoDB cannot).

Surfaces mounted with explicit handlers (the thread handler, messaging integrations, custom handlers) execute inline rather than through the pipeline.

:::note
AWS ECS supports `execution_mode = "async"` with `message_type = "delta"` for WebSocket streaming in both direct and queue-backed topologies: in direct mode the chat route broadcasts each chunk inline via `ChatService.process_stream_chat_async`; in queue mode `ECSAgentRunner.run()` dispatches to `ECSStreamAgentRunner`, which fans out one Output Queue message per chunk instead of one for the full reply. See [AWS Containerized](./aws-containerized) for details.
:::

**Protocol support by flavor:**

| Flavor | JSON REST | SSE streaming | WebSocket (async + streaming) | Queue mode |
|--------|-----------|---------------|-------------------------------|------------|
| Local REST API / self-hosted | ✅ | ✅ | - | ✅ in-process (`in_memory`) |
| AWS Lambda | ✅ | - (use WebSocket) | ✅ | ✅ SQS |
| AWS ECS Fargate | ✅ | - | ✅ (`async`, `complete` or `delta`) | ✅ SQS |
| Azure Functions | ✅ | - | - | - (per-invocation, inline) |
| Azure Container Apps | ✅ | ✅ | - | ✅ in-process (`in_memory`) or Service Bus (`queue_mode`) |
| GCP Cloud Run (both flavors) | ✅ | ✅ | - | ✅ Pub/Sub (the default; `queue_mode = false` runs it in-process) |
| Kubernetes (Helm chart) | ✅ | - | ✅ (`async`, `complete` or `delta`, ws-gateway tier) | ✅ NATS / Kafka / SQS |

:::info
SSE streaming is served by the built-in FastAPI `RESTAPI` server, so it is available anywhere that server runs (local, ECS single-container REST, Azure Container Apps, GCP Cloud Run). AWS Lambda delivers streaming over **WebSocket** instead, since API Gateway REST endpoints don't support SSE responses from standard Lambda integrations. CrewAI and Smolagents don't support token streaming; keep `message_type: complete` with those frameworks.
:::

## Quick Comparison

| Flavor | Best For | Scalability | Cold Start | Cost | Fault Tolerance |
|------|----------|-------------|------------|------|-----------------|
| **Local/CLI** | Development, testing | N/A | Instant | Free | Manual restart |
| **REST API** | Web apps, APIs | Manual scaling | Instant | Server costs | Manual |
| **AWS Lambda** | Variable load (AWS) | Auto-scaling | 1-3s | Pay per use | **High** - Auto-retry, multi-AZ, SQS retry/DLQ in queue mode |
| **AWS ECS** | Consistent/high load (AWS) | Auto-scaling (backlog-based in queue mode) | Instant | Running containers | **Very High** - Multi-AZ, auto-recovery |
| **Azure Functions** | Variable load (Azure) | Auto-scaling | 1-3s | Pay per use | **High** - Auto-retry, multi-region |
| **Azure Container Apps** | Consistent load (Azure) | Auto-scaling (KEDA) | Instant | Running containers | **Very High** - Multi-zone, auto-recovery |
| **GCP Cloud Run Serverless** | Variable load (GCP) | Auto-scaling (scale-to-zero) | 1-3s | Pay per use | **High** - Auto-retry, multi-zone |
| **GCP Cloud Run Containerized** | Consistent load (GCP) | Auto-scaling (min≥1) | Instant | Running containers | **Very High** - Always-on, auto-recovery |
| **Kubernetes (Helm)** | On-prem, any cluster, EKS | Auto-scaling (KEDA queue depth) | Instant | Cluster capacity | **Very High** - Broker-backed retry/DLQ, rolling deploys, graceful drain |
| **MCP Server** | AI integrations | Manual | Instant | Server costs | Manual |
| **A2A Server** | Agent networks | Manual | Instant | Server costs | Manual |

:::note
GCP "serverless" and "containerized" are both Cloud Run: the difference is `min_instance_count = 0` (scale-to-zero) vs `≥ 1` (always-on), not a different compute product.
:::

## Scalable Queue Topologies

Queue mode decouples request ingestion from agent execution. The same five-component pipeline runs everywhere: in-process on any server flavor (the `in_memory` default), split across compute over SQS FIFO queues on AWS or Pub/Sub on GCP Cloud Run, or over Kafka/NATS JetStream on-prem or Kubernetes via the [Helm chart](./onprem-kubernetes) (baremetal + EKS flavors).

```mermaid
graph LR
    CL[Client] --> GW[API Gateway]
    GW --> RH[Request Handler]
    RH --> IQ[/Input Queue<br/>SQS FIFO/]
    IQ --> AR[Agent Runner]
    AR --> OQ[/Output Queue<br/>SQS FIFO/]
    OQ --> RSH[Response Handler]
    RSH --> RS[(Response Store)]
    RS -.->|rest_sync / rest_async| RH
    RSH -.->|"async (API Gateway on AWS, ws-gateway on Kubernetes)"| WS[WebSocket push]

    style RH fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style AR fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
    style RSH fill:#FF5E32,stroke:#fff,stroke-width:2px,color:#02284F
```

| Role | Local / any server flavor (in-process) | AWS Lambda (serverless) | AWS ECS (containerized) | Kubernetes (Helm chart) |
|------|----------------------------------------|------------------------|-------------------------|-------------------------|
| Request handler | `RequestHandler` on the rest-api thread | Request Handler Lambda | `ECSQueueRequestHandler` thread in the IO container | `RequestHandler` thread in the io-handler Deployment |
| Agent runner | `AgentRunner` worker threads (same process) | Agent Runner Lambda (SQS event source mapping) | `ECSAgentRunner` service, a pool of long-poll consumer threads | `AgentRunner` consumer threads in the agent-runner Deployment |
| Response handler | `ResponseHandler` worker thread (same process) | Response Handler Lambda | `ECSOutputConsumer` thread pool in the IO container | `ResponseHandler` thread pool in the io-handler Deployment |
| Reply delivery | Response store (in-memory), or SSE bridging (`rest_sync` + `delta`) | Response store, or WebSocket push (`async`) | Response store, or WebSocket push (`async`) | Response store (Valkey/Redis), or ws-gateway push (`async`) |
| Scaling | `no_of_consumers` threads | Automatic per SQS batch | Backlog-per-task target tracking | KEDA on queue depth (Kafka lag / NATS pending / SQS length) |

See [AWS Serverless](./aws-serverless), [AWS Containerized](./aws-containerized), [On-Prem / Kubernetes](./onprem-kubernetes), and the [Queue Mode Guide](../advanced/queue-mode-guide) for full component walkthroughs.

## Getting Started per Flavor

### Local Development

Uses the `agentkernel.cli` module.

```bash
python my_agent.py
```

- Interactive CLI, instant feedback, no deployment needed

[Learn more →](./local)

### REST API Server

Uses the `agentkernel.api.RESTAPI` module.

```bash
python my_agent.py
```

- HTTP + SSE endpoints, easy integration, self-hosted

[Learn more →](../api/rest-api)

### AWS Serverless

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- Lambda functions, API Gateway (REST + WebSocket)
- Optional SQS queue mode with response store
- Token streaming over WebSocket
- Auto-scaling, pay per request

[Learn more →](./aws-serverless)

### AWS Containerized

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- ECS Fargate + Application Load Balancer
- Optional two-container scalable queue mode with backlog-based auto-scaling
- Optional WebSocket mode (`async`, with `message_type` `complete` or `delta`) for real-time, connection-based interactions
- Consistent performance, lower latency

[Learn more →](./aws-containerized)

### Azure Serverless

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- Azure Functions (Flex Consumption) + API Management
- Auto-scaling, pay per request

[Learn more →](./azure-serverless)

### Azure Containerized

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- Azure Container Apps + API Management
- SSE streaming supported (runs the built-in REST server)

[Learn more →](./azure-containerized)

### GCP Serverless

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- Cloud Run (scale-to-zero) + API Gateway
- Queue mode by default: an edge service and a push-driven agent-runner service over Pub/Sub
- SSE streaming supported, pay per request

[Learn more →](./gcp-serverless)

### GCP Containerized

Uses OAK Terraform modules.

```bash
terraform init && terraform apply
```

- Cloud Run (always-on, `min_instance_count ≥ 1`) + API Gateway
- Queue mode by default: an edge service and a push-driven agent-runner service over Pub/Sub
- SSE streaming supported, no cold starts

[Learn more →](./gcp-containerized)

### On-Prem / Kubernetes

Uses the OAK Helm chart.

```bash
helm install ak oci://ghcr.io/yaalalabs/charts/agent-kernel --version 0.10.1 -f values-<flavor>.yaml
```

- io-handler + agent-runner Deployments over Kafka/NATS JetStream (or SQS on EKS)
- Optional WebSocket gateway tier (`async`, `complete` or `delta`), KEDA queue-depth autoscaling
- Baremetal, EKS, and dev/micro-cluster flavors as values files

[Learn more →](./onprem-kubernetes)

## Choosing a Deployment Mode

- **Development** → **Local/CLI**: fast iteration, no setup
- **Small web app** → **REST API**: simple, self-hosted
- **Variable traffic on AWS** → **AWS Lambda**: auto-scales, pay per use; add queue mode for backpressure and retries
- **High traffic / long-running agents on AWS** → **AWS ECS in queue mode**: consistent performance, backlog-based auto-scaling
- **Real-time UX on AWS** → **WebSocket mode** (`async`): `message_type: complete` for push delivery, `delta` for token streaming: both on Lambda or ECS
- **Variable traffic on Azure** → **Azure Functions**; **high traffic** → **Azure Container Apps** (KEDA scaling, SSE streaming)
- **Variable traffic on GCP** → **Cloud Run scale-to-zero**; **high traffic** → **Cloud Run always-on**: both run queue mode over Pub/Sub by default, with the agents in their own push-driven service
- **On-prem, existing Kubernetes, or cloud-portable** → **the Helm chart**: NATS-backed queue mode with KEDA autoscaling; Kafka where the organization standardizes on it
- **AI integration** → **MCP/A2A**: protocol-based integration

## Multi-Cloud Strategy

OAK's **multi-cloud support** enables you to:

- **Deploy the same agent code** to AWS, Azure, or GCP without modification
- **Avoid vendor lock-in**: switch clouds or run on multiple clouds
- **Optimize costs**: choose the best pricing model for each workload
- **Geographic redundancy**: distribute across cloud providers
- **Leverage cloud-specific services**: use the best of each platform

## Fault Tolerance Considerations

OAK provides different levels of fault tolerance depending on your deployment mode:

### Production-Grade Fault Tolerance

**AWS ECS/Fargate** offers the highest level of fault tolerance on AWS:
- Multi-AZ task distribution for zone-level failures
- Automatic task replacement on failures; graceful in-container thread shutdown (`ThreadRunner`) so a crashed consumer restarts the whole task cleanly
- In queue mode: SQS visibility-timeout retries, optional dead-letter queues, and error responses written to the response store so clients never hang
- Backlog-based auto-scaling of the agent-runner service
- Rolling deployments with zero downtime behind an ALB

[Learn more about AWS ECS fault tolerance →](./aws-containerized#fault-tolerance)

**AWS Lambda** provides built-in fault tolerance:
- Serverless architecture with automatic scaling, multi-AZ execution by default
- In queue mode: partial-batch failure reporting (`batchItemFailures`), visibility-timeout retries, optional DLQs
- Automatic retry on failures, no infrastructure management

[Learn more about AWS serverless fault tolerance →](./aws-serverless#fault-tolerance)

**Azure Container Apps** offers the highest level of fault tolerance on Azure:
- Multi-zone replica distribution, automatic replica replacement
- Health check-based routing, KEDA-based auto-scaling
- Rolling deployments with zero downtime

[Learn more about Azure Container Apps fault tolerance →](./azure-containerized#fault-tolerance)

**Azure Functions** provides built-in serverless fault tolerance with automatic retry and scaling.

[Learn more about Azure serverless fault tolerance →](./azure-serverless#fault-tolerance)

**GCP Cloud Run** (both flavors) provides automatic scaling, multi-zone execution, automatic retries, and no infrastructure management; the containerized flavor adds always-on instances for consistent performance.

[GCP serverless →](./gcp-serverless) · [GCP containerized →](./gcp-containerized)

### State Persistence

All production deployment modes support resilient state management:

**AWS Options:**
- **DynamoDB**: Multi-AZ replication, automatic backups, 99.999% SLA
- **ElastiCache Redis / Valkey**: Cluster mode with automatic failover, replication

**Azure Options:**
- **Cosmos DB**: Multi-region replication, automatic backups, 99.999% SLA
- **Azure Cache for Redis**: Cluster mode with automatic failover, replication

**GCP Options:**
- **Firestore**: Multi-region replication, automatic backups, 99.999% SLA
- **Memorystore Redis**: High availability with automatic failover

[Learn more about fault tolerance →](../core-concepts/fault-tolerance)

## Next Steps

- [Local Deployment](./local)
- **AWS Deployments:**
  - [AWS Serverless](./aws-serverless)
  - [AWS Containerized](./aws-containerized)
- **Azure Deployments:**
  - [Azure Serverless](./azure-serverless)
  - [Azure Containerized](./azure-containerized)
- **GCP Deployments:**
  - [GCP Serverless](./gcp-serverless)
  - [GCP Containerized](./gcp-containerized)
- [On-Prem / Kubernetes](./onprem-kubernetes)
- [Queue Mode Guide](../advanced/queue-mode-guide)
- [Fault Tolerance](../core-concepts/fault-tolerance)
- [Configuration](../core-concepts/configuration)
