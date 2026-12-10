# Open Agent Kernel on Kubernetes

A Helm chart deploying the Open Agent Kernel queue-execution pipeline to any Kubernetes cluster:
a `rest-gateway` Deployment (Request Handler REST API + Response Handler), an `agent-runner`
Deployment (the consumers executing your agents), and an optional `ws-gateway` Deployment for
WebSocket delivery. Backing services (Valkey, NATS) ship as condition-gated dependencies of
the official charts; flavors are values files over one set of templates.

```mermaid
flowchart LR
    C[Client] --> GW[Gateway API<br/>HTTPRoute]
    GW -->|REST| IO[rest-gateway<br/>Request + Response Handler]
    GW -->|WebSocket| WSG[ws-gateway]
    IO --> IN[(Input queue<br/>nats / kafka / sqs)]
    WSG --> IN
    IN --> AR[agent-runner<br/>executes agents]
    AR --> OUT[(Output queue)]
    OUT --> IO
    IO -->|reply push| WSG
    IO --> RS[(Valkey<br/>responses + sessions)]
    AR --> RS
```

## Quick start (dev flavor)

Build the application images (see [the example](../../examples/k8s/openai-queue-mode/), which
walks this end to end on k3d, microk8s, and k3s), load them into your cluster, then:

```bash
helm repo add valkey https://valkey-io.github.io/valkey-helm/
helm repo add nats https://nats-io.github.io/k8s/helm/charts/
helm dependency build ./chart
helm install ak ./chart -f ./chart/values-dev.yaml \
  --set restGateway.image.repository=<rest gateway image> \
  --set agentRunner.image.repository=<runner image> --set image.tag=<tag> \
  --set extraEnv[0].name=OPENAI_API_KEY,extraEnv[0].value=<key>
kubectl port-forward service/ak-agent-kernel-rest-gateway 8000:80
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Hello", "session_id": "s1", "agent": "triage"}'
```

The dev flavor runs single replicas over in-cluster NATS JetStream and Valkey, with the
JetStream streams and consumers auto-provisioned at startup. The smallest possible install is
the single-process profile documented at the bottom of `values-dev.yaml`: one pod, in-process
queues, no backing services.

## What the chart installs, and what it expects

First-party templates: the two (or three) Deployments, the rest-gateway `Service` (ClusterIP) and the
gateway's headless `Service`, `Gateway`/`HTTPRoute` objects (or a plain
`Service type=LoadBalancer` fallback), the `AK_*` ConfigMap, the push-token Secret, a
NetworkPolicy for the gateway pods, an optional KEDA `ScaledObject` and HPA, an optional
`ServiceMonitor`, NACK Stream/Consumer CRs, and Strimzi Kafka CRs.

Condition-gated dependencies: `valkey` (official `valkey-io/valkey-helm`) and `nats`
(official `nats-io/k8s`). Disable either to point the values at an external instance.

Documented prerequisites, deliberately never installed by this chart:

| Prerequisite | Needed when | Notes |
|---|---|---|
| Gateway API CRDs + implementation | `gateway.enabled` | Envoy Gateway (baremetal), AWS Load Balancer Controller v3+ (EKS), or any conformant implementation via `gateway.className` |
| MetalLB | baremetal LoadBalancer IPs | L2 mode needs nothing from the network team; BGP for high throughput |
| cert-manager | gateway TLS on baremetal | annotate the Gateway with your ClusterIssuer |
| KEDA | `keda.enabled` | queue-depth autoscaling of the runner tier |
| NACK controller | `natsResources.enabled` | declarative JetStream objects (production posture) |
| Strimzi operator | `kafka.enabled` | in-cluster Kafka as CRs |

## Flavors

| File | Posture |
|---|---|
| `values.yaml` | Neutral defaults: NATS transport, in-cluster NATS + Valkey, no gateway, two replicas per tier |
| `values-dev.yaml` | Micro-cluster: single replicas, `auto_provision` JetStream, TLS off, port-forward entry; single-process profile in comments |
| `values-baremetal.yaml` | Envoy Gateway class, cert-manager issuer annotation, NACK CRs, OpenEBS hostpath storage, MetalLB prerequisite |
| `values-eks.yaml` | ALB gateway class, ACM via controller annotations, EBS gp3 storage, Pod Identity for SQS; `sqs`, `kafka`, and `nats` all valid |

Flavors never fork templates: every difference is a value.

## The application image contract

The chart runs *your* images. Mirror
[examples/k8s/openai-queue-mode](../../examples/k8s/openai-queue-mode/): one Dockerfile per
component (each component's `image` block overrides the shared `image` defaults), or one
shared image whose per-Deployment `command` selects the entry file.

| Deployment | Default command | Entry point |
|---|---|---|
| rest-gateway | `python app_rest_gateway.py` | `RESTGateway.run()`; REST routes authenticate through the `identity` block in `config.yaml`, which the in_memory single-process profile's WebSocket co-hosting requires |
| agent-runner | `python app_agent_runner.py` | registers your agent modules, then `AgentRunner.run()` |
| ws-gateway | `python app_ws_gateway.py` | `WebSocketGateway.run()`; authenticates each handshake's `?token=` through the `identity` block in `config.yaml` and refuses to start without one |

Your `config.yaml` (baked into the image) declares what runs: `execution.mode`, agents,
logging. The chart injects where it runs as environment variables, which override the
corresponding `config.yaml` fields (the same app/infra split the ECS Terraform deployment
uses):

| Variable | Source |
|---|---|
| `AK_EXECUTION__MODE` | `execution.mode` |
| `AK_EXECUTION__MESSAGE_TYPE` | `execution.messageType` (only when set) |
| `AK_EXECUTION__QUEUES__TYPE` | `transport.type` |
| `AK_EXECUTION__QUEUES__NATS__*` / `__KAFKA__*` | `transport.nats.*` / `transport.kafka.*` connection values |
| `AK_EXECUTION__QUEUES__INPUT__URL` / `__OUTPUT__URL` | `transport.sqs.*` (sqs transport) |
| `AK_EXECUTION__QUEUES__INPUT__*` / `__OUTPUT__*` | `transport.input.*` / `transport.output.*` |
| `AK_EXECUTION__QUEUES__BATCH_SIZE` | `transport.batchSize` |
| `AK_EXECUTION__RESPONSE_STORE__*` | `responseStore.*` (in-cluster Valkey by default) |
| `AK_SESSION__*` | `session.*` (in-cluster Valkey by default) |
| `AK_WEBSOCKET_API__PUSH_AUTH_TOKEN` | the push-token Secret (rest-gateway and ws-gateway pods) |
| `AK_POD_IP` | downward API, `status.podIP` (ws-gateway pods) |

Model provider credentials (e.g. `OPENAI_API_KEY`) are yours to provide, either as an environment
variable through `extraEnv` (ideally from a Secret) or as mounted files through `secretStore`
(see [Secrets](#secrets)).

## Secrets

`secretStore` mounts Kubernetes Secrets you created into the pod, for the application's
`secret.provider.type: kubernetes`:

```yaml
secretStore:
  enabled: true
  secrets:
    - name: openai-credentials
    - name: slack-credentials
```

- Each listed Secret becomes a non-optional `secret` volume (`ak-secret-<index>`) mounted read-only and whole at
  `/var/run/secrets/agentkernel/<name>`, one file per data key. The Secrets must exist in the release
  namespace, or the pod stays `ContainerCreating` (`FailedMount`).
- **Placement.** Only the tier that executes agents mounts them: `agentRunner` or, in the
  single-process profile (`agentRunner.enabled: false`, `transport.type: in_memory`), `restGateway`.
  `wsGateway` and `sandboxWorker` never do. `secretStore.enabled` with no such tier, an empty list, a
  duplicate name, or an entry without a string `name` fails `helm template` / `install`.
- **Mount path.** Leave the application's `secret.provider.kubernetes.mount_path` at its default
  (`/var/run/secrets/agentkernel`); the chart always mounts there and has no value to move it.
- **No RBAC.** The app reads files; it never calls the Kubernetes API. The chart creates no Role,
  RoleBinding or ServiceAccount for this.
- **Key names.** Data keys must be the OAK key name (`OPENAI_API_KEY`); other keys are never read.
- **Security.** Every key of every listed Secret is readable by any code in that tier, including code
  run by a `local_subprocess` sandbox. List only what agents need, keep unrelated keys out of those
  Secrets, and run untrusted code in an isolated sandbox provider.
- **Rotation.** Kubelet refreshes the files after a short delay; no checksum annotation is added, so
  a Secret change does not roll the pods. Values the app reads once at startup need a rollout restart.

- **Identity credentials.** The keys of a `static` identity provider (`identity.provider.static.principals`)
  name secrets too, never values. The rest-gateway and ws-gateway tiers build the provider, and the mount
  reaches only the agent-executing tier, so in the split topology deliver the credential through
  `extraEnv` from a Secret: the per-tier `restGateway.extraEnv` and `wsGateway.extraEnv` keep it off the
  agent runner, as [examples/k8s/openai-queue-mode](../../examples/k8s/openai-queue-mode/) does with its
  `demo-credentials` Secret and `DEMO_AUTH_TOKEN`. In the single-process profile the REST gateway is that
  tier and can read the credential from its mount. An `oidc`, `cognito`, `entra` or `firebase`
  provider needs no secret, only the `auth` extra in the image.

- **Credentials for downstream calls.** With an `identity.credentials` block, every tier builds the
  capability when it starts: the REST gateway and the ws gateway keep each caller's token, and the agent
  runner reads it. So the `encryption_key` secret, and the secret of an `rfc8693` exchanger's default
  client (`rfc8693.client_secret_key`), must reach all three, or the tier that lacks one stops at
  startup. The mount reaches only the agent-executing tier: deliver both to the REST gateway and the
  gateway through `restGateway.extraEnv` and `wsGateway.extraEnv` from a Secret, as above. An agent's
  own client secret (`registry.agents.<id>.identity.client_secret_key`) is read only where agents run.
  `rfc8693` needs the `auth` extra in the image.

The environment still wins: a set, non-empty `OPENAI_API_KEY` in the container (for example from
an `extraEnv` `secretKeyRef`) is used before any mounted file. See [Secret Resolution](https://github.com/yaalalabs/agent-kernel/tree/develop/docs/docs/advanced/secrets.md) for the
provider side.

## Transports

`transport.type` selects the broker; the pipeline and its semantics (per-session ordering,
bounded retry, dedup, permanent-failure replies) are identical over all of them.

- **`nats` (default, recommended on-prem)**: JetStream work-queue streams with one durable
  consumer per partition. Dev clusters set `transport.nats.autoProvision: true` and Agent
  Kernel creates the objects at startup. Production keeps it `false` and manages them
  declaratively: `natsResources.enabled` renders NACK CRs that match exactly what the
  transport verifies (streams with `workqueue` retention and the `duplicateWindow`, one
  consumer per partition filtering `<prefix>.<partition>.>` with `ackWait`,
  `maxDeliver = max_receive_count + 1`, `maxAckPending: 1`). Partitioning is computed
  client-side, so the CRs need no subject transform.
- **`kafka`**: pair with the Strimzi operator; `kafka.enabled` renders the cluster, node
  pool, and the four topics (input/output plus `.dlq` counterparts) with
  `kafka.partitions` as the up-front capacity parameter. The Kafka transport's retry/dedup
  bookkeeping follows the session store, so keep `session.type` on a shared backend.
- **`sqs`**: no broker to operate; the EKS option via Pod Identity. Set the two queue URLs.

Sizing rule: `replicas * transport.input.noOfConsumers <= partitions`, or extra consumers
find no free partition.

## WebSocket delivery (`async` mode)

Enable the gateway tier for `async` mode on a broker transport, with either message type:

```yaml
execution:
  mode: async
  messageType: delta   # one STREAM_CHUNK per chunk; omit (or complete) for one CHAT_RESPONSE per reply
wsGateway:
  enabled: true
  auth:
    token: <random shared secret>   # or existingSecret
```

The gateway owns client sockets and nothing else: it authenticates the handshake's `?token=`
through the identity provider named by the `identity` block in your `config.yaml`, enqueues chat
frames directly to the transport, and records each
connection in the shared connection store (provided by the session backend, so `session.type`
must be a shared store such as `valkey`). Response Handlers on the rest-gateway pods resolve the user's
current connections and POST each frame to the owning pod's `/internal/push`, authenticated
by the shared token; replies reach all of a user's connections on whichever gateway pod holds
them, and rest-gateway/runner pods roll without dropping a single connection.

`execution.mode: stream` was removed. The chart validates neither `execution.mode` nor
`execution.messageType`, so `--set execution.mode=stream` still renders, but the pods fail at
config load with a migration message: use `mode: async` with `messageType: delta` for chunks over
WebSocket. SSE (`mode: rest_sync` with `messageType: delta`) needs no gateway tier, but on a broker
transport it needs a shared response store that can stream chunks (`redis` or `valkey`); with any
other store the rest-gateway fails at startup.

The WebSocket HTTPRoute carries raised timeouts (`gateway.websocket.requestTimeout: 0s`
disables them) and must never have request buffering enabled: Envoy Gateway deadlocks
buffered WebSocket upgrades (envoyproxy/gateway#8578). The NetworkPolicy restricts ingress to
the gateway pods to the Gateway API data plane and this release's own pods, which keeps
`/internal/push` unreachable from other cluster workloads. If WebSocket clients arrive
through the `serviceLB` fallback instead of a Gateway API implementation, that traffic comes
via kube-proxy with no pod identity and the policy blocks it on most CNIs: append an
`ipBlock` rule through `networkPolicy.extraIngress`, or set `networkPolicy.enabled: false`.

## Sandbox worker tier (#503)

Enable the sandbox broker worker to run queue-decoupled sandbox execution next to the
pipeline:

```yaml
sandboxWorker:
  enabled: true
```

The worker consumes sandbox execution requests from the sandbox input queue, drives the
sandbox provider (typically `kubernetes` pods), and returns completions over the sandbox
output queue into the shared response store; agents wait a bounded time and recover late
results with the `check_sandbox_task` tool. The transport type and broker connection follow
the top-level `transport` block; only the queue names are sandbox-specific
(`sandboxWorker.queue.<transport>`), and completions land in the `responseStore` backend
under the `ak:sandbox:` prefix.

The split of responsibilities stays the chart's usual one: the chart injects the broker
wiring as `AK_SANDBOX__BROKER__*` env vars, while the application image's `config.yaml`
declares the sandbox capability itself (profiles, policies, provider config) and provides
the entry file that calls `QueueBrokerWorker.run()` (`sandboxWorker.command`, default
`app_sandbox_worker.py`).

The sandbox queues are provisioned like the chat ones: with the in-cluster brokers,
`natsResources.enabled` renders NACK Stream/Consumer CRs and `kafka.enabled` renders
Strimzi KafkaTopic CRs for the `sandboxWorker.queue.<transport>` pair (plus Kafka
dead-letter topics) whenever `sandboxWorker.enabled` is set. On NATS the dev alternative is
`transport.nats.autoProvision: true`, which the chart mirrors into the sandbox broker's
config; on SQS, bring your own queues and set `sandboxWorker.queue.sqs.*`. Keep
`sandboxWorker.queue.nats.ackWait` (default 900) above your longest sandbox effective
timeout (`policy.timeout`, or `policy.package_install.timeout` for installs) plus the
worker's 10-second backstop, or a still-running execution is redelivered and re-run.
When upgrading, roll the sandbox worker before the agent tier: the worker enforces the
sandbox permissions the agent side sends, and an older worker ignores them.

This is the chart's first tier with its own identity:

- The **worker SA** (`<fullname>-sandbox-worker`) is bound to a Role in the sandbox-pods
  namespace with exactly the pod-lifecycle and `pods/exec` verbs, plus `networkpolicies`
  create/delete only when `sandboxWorker.rbac.networkPolicies: true` (needed for the app
  config's `kubernetes.network_policy: true` posture). For `identity.mode: user` profiles
  (RBAC impersonation), `sandboxWorker.rbac.impersonate: true` additionally grants the
  worker the cluster-scoped `impersonate` verb on users/groups, the chart's only
  ClusterRole; sandboxed code then runs under the invoking user's own RBAC.
- The **sandbox-pod SA** (`<fullname>-sandbox-pod`) is what sandbox pods run as; point the
  app config's `kubernetes.service_account` at it. The chart deliberately binds it to
  nothing: what code inside a sandbox may do against the cluster is application policy, so
  bind it to `view` (read-only kubectl) or a custom role in your app manifests. That RBAC is
  the security boundary; OAK never treats command-string parsing as one.

`sandboxWorker.hardening` gates namespace guardrails: a default-deny egress NetworkPolicy
over all sandbox pods (with `egressAllow` re-opening required peers such as the API server),
optional ResourceQuota/LimitRange, and Pod Security Admission labels. The PSA-labeled
Namespace is rendered only when `sandboxWorker.sandboxPods.namespace` names a dedicated
namespace the release does not live in; labeling a pre-existing release namespace is an
operator step (`kubectl label ns <ns> pod-security.kubernetes.io/enforce=restricted`). Under
PSA `restricted`, the sandbox image must run as non-root (set
`kubernetes.container_security_context` accordingly in the app config); the provider's
hardened defaults (no privilege escalation, seccomp `RuntimeDefault`, all capabilities
dropped) already satisfy the rest.

With `keda.enabled: true` the tier scales on the sandbox input queue's backlog, mirroring
the agent-runner scaler; drain follows the same SIGTERM discipline, so keep
`sandboxWorker.terminationGracePeriodSeconds` (default 600) above your longest sandbox
effective timeout (including `policy.package_install.timeout`) plus the worker's 10-second
backstop and a shutdown margin, so a hung operation is still recorded as timed out before the pod is killed.

### Standalone sandbox worker (agents in Lambda or ECS)

The sandbox worker does not require the rest of the pipeline in the same cluster. When the
agent side of OAK runs elsewhere (Lambda mode, ECS), this chart can deploy the
worker tier alone; the two sides meet only on the sandbox queues and the response store:

```yaml
restGateway:
  enabled: false          # no API tier in this cluster
agentRunner:
  enabled: false          # no agent execution in this cluster
sandboxWorker:
  enabled: true

# Point the transport at the broker both sides share, e.g. an existing Kafka cluster:
transport:
  type: kafka
  kafka:
    bootstrapServers: kafka.example.internal:9092
nats:
  enabled: false          # no in-cluster broker needed
kafka:
  enabled: false          # the cluster already exists; no Strimzi CRs

# The response store must be the SAME backend the agent side reads its completions from:
responseStore:
  type: redis
  url: redis://cache.example.internal:6379
valkey:
  enabled: false
session:
  type: redis             # unused by the worker, but the value must be renderable
  url: redis://cache.example.internal:6379
```

With every pipeline tier disabled, the ConfigMap omits the chat pipeline's
`AK_EXECUTION__QUEUES__*` values entirely (nothing in this cluster consumes them), so an SQS
deployment does not have to invent chat queue URLs; only `sandboxWorker.queue.<transport>`
and the response store matter. Backends the values do not model (a DynamoDB response store
for a Lambda deployment, for example) are configured through `extraEnv` /
`sandboxWorker.extraEnv` as `AK_SANDBOX__BROKER__RESPONSE_STORE__*` variables.

The agent side needs the mirror-image configuration: `sandbox.broker.flavor: queue` with the
same queue names and the same response store (and, on Lambda, `worker_timeout_ceiling` per
its runtime limit). Its tool calls then submit over the shared queue, this cluster's worker
executes and persists, and the agent's bounded wait or a later `check_sandbox_task` reads
the completion from the shared store.

## Autoscaling and drain

- **agent-runner** scales on queue depth (`keda.enabled`, KEDA prerequisite): Kafka consumer
  lag, NATS JetStream pending messages (via the NATS monitoring endpoint on `:8222`), or SQS
  queue length, selected by `transport.type`. `minReplicaCount: 1` because cold starts are
  slow (image pull + Python imports); `maxReplicaCount` defaults to
  `partitions / input.noOfConsumers`, past which a new replica finds no free partition.
- **rest-gateway** scales on plain CPU (`restGateway.autoscaling`), being request-bound.
- **sandbox-worker** (when enabled) scales on the sandbox input queue the same way; see the
  sandbox worker tier section above.
- Drain: runner consumers observe SIGTERM, stop claiming work, and finish in-flight runs;
  `agentRunner.terminationGracePeriodSeconds` (default 120) must exceed your longest agent
  turn, and a short `preStop` sleep covers endpoint deregistration.

## Air-gapped installs

Set `global.imageRegistry` to your private registry: it prefixes the application image and
the Valkey subchart's images. The NATS subchart reads `global.image.registry` instead, so set
both when the in-cluster NATS is enabled. Every release publishes an `images.txt` manifest (see
[the publish workflow](../../.github/workflows/publish-chart.yaml)) listing every image the
chart references, for mirroring. The chart itself is published as an OCI artifact, so it can
be copied into the same registry and installed by digest:

```bash
helm pull oci://ghcr.io/yaalalabs/charts/agent-kernel --version <version>
helm install ak oci://registry.example.internal/charts/agent-kernel --version <version>
```

## Observability

Observability ships as recipes, not chart dependencies: nothing here adds subcharts.

**Metrics stack** (Prometheus Operator + Grafana):

```bash
helm install monitoring oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  -n monitoring --create-namespace
```

Then set `serviceMonitor.enabled: true` here if your image exposes an app metrics endpoint.

**Broker metrics**:

- NATS: the subchart bundles a Prometheus exporter sidecar; enable it with
  `--set nats.promExporter.enabled=true --set nats.promExporter.podMonitor.enabled=true`.
- Kafka (Strimzi): add `spec.kafka.metricsConfig` (JMX Prometheus exporter) to the Kafka CR
  via your own values overlay, and deploy Strimzi's Kafka Exporter for consumer-lag metrics
  (`spec.kafkaExporter: {}` on the Kafka CR).

**Tracing**: OAK's tracing providers (Langfuse, OpenLLMetry, Logfire, CloudWatch) are app-level
and configured through `config.yaml`/`AK_TRACE__*` in your image; on-cluster, run one
OpenTelemetry Collector as the single funnel and point OTLP-capable providers at it:

```bash
helm install otel-collector oci://ghcr.io/open-telemetry/opentelemetry-helm-charts/opentelemetry-collector \
  -n monitoring --set mode=deployment --set image.repository=otel/opentelemetry-collector-k8s
```

**Self-hosted Langfuse** (optional companion): the official `langfuse/langfuse-k8s` chart.
Budget for it separately: Postgres + ClickHouse + Redis/Valkey + S3-compatible storage at
roughly 9+ CPU / 22+ GiB for the Langfuse profile alone. Its bundled single-replica
subcharts are smoke-test conveniences, not production settings.

## CI

`ci/ct.yaml` configures [chart-testing](https://github.com/helm/chart-testing):

```bash
ct lint --config ak-deployment/ak-k8s/ci/ct.yaml
ct install --config ak-deployment/ak-k8s/ci/ct.yaml \
  --helm-extra-set-args "--set extraEnv[0].name=OPENAI_API_KEY --set extraEnv[0].value=placeholder"   # against a kind cluster
```

`chart/ci/kind-smoke-values.yaml` is the values file ct installs with: the dev flavor sized
for a CI node, expecting the example image preloaded via `kind load docker-image`. The placeholder
`OPENAI_API_KEY` keeps the example's agent runner (which reads the key at import) from crash-looping, since
`ct install` provides neither the key nor the Secret mount; the gate checks that pods start, not that chat works.

## Publishing

The chart is pushed as an OCI artifact to `oci://ghcr.io/yaalalabs/charts` by the
`publish-chart` workflow, which the release pipeline (`publish.yaml`) dispatches for every
release tag once the GitHub release exists (it can also be dispatched by hand to republish a
tag). The tag minus its `v` is the chart version; the same release run pins the install
commands in the examples, the docs site, and the bundled `ak-cloud-deploy` skill to it, and
`Chart.yaml`'s own `version` and `appVersion` keys, with `scripts/update_chart_versions.py`
(`helm package` stamps both from the tag as well), and the workflow attaches the `images.txt`
manifest to the GitHub release.
