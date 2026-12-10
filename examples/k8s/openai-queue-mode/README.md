# Open Agent Kernel on Kubernetes: OpenAI agents in queue mode

Deploys OpenAI Agents SDK based agents as the Open Agent Kernel two-process pipeline on a
Kubernetes micro-cluster, using [the Helm chart](../../../ak-deployment/ak-k8s/): an
`rest-gateway` Deployment (REST, A2A and MCP + Response Handler) and an `agent-runner` Deployment (the
consumers executing the agents), talking through in-cluster NATS JetStream with Valkey for
sessions and responses. A Kafka variant is one values switch away.

```
app_agents.py           the agents, shared by the rest-gateway and agent-runner images
app_rest_gateway.py     OpenAIModule(agents) + RESTGateway.run()  the rest-gateway image's entry point
app_agent_runner.py     OpenAIModule(agents) + AgentRunner.run()  the runner image's entry point
app_ws_gateway.py       WebSocketGateway.run()                    the gateway image's entry point
ws_client.py            demo client for the WebSocket walkthrough (runs on your machine)
protocol_client.py      demo A2A + MCP client, sends DEMO_AUTH_TOKEN as the bearer token (runs on your machine, and in CI's kind smoke)
config.nats.yaml        baked in as config.yaml by package.sh (default)
config.kafka.yaml       the Kafka variant
deploy/Dockerfile.*     one image per component, python:3.12-slim + staged dependencies
deploy/package.sh       stages dependencies and builds the three images
deploy/deploy.sh        installs the chart release: the published chart, or "local" for this checkout's chart
ak-values.yaml          chart overlay: the example images + the OpenAI credentials Secret mount + the demo credential for the REST and WebSocket gateway tiers
```

The same wire behavior can be exercised without Kubernetes:
[examples/transport/nats](../../transport/nats/) runs the identical pipeline as two local
processes over docker compose.

## Prerequisites

- Docker, [uv](https://docs.astral.sh/uv/), Helm 3.14+ (or 4), kubectl
- A micro-cluster: [k3d](https://k3d.io) on macOS, microk8s on native Ubuntu, or k3s
  (kind works the same way and is what CI uses)
- An OpenAI API key

## Build the images

```bash
./build.sh                  # or ./build.sh local to use a locally built agentkernel wheel
cd deploy
./package.sh                # or ./package.sh local; add "kafka" for the Kafka variant
cd ..
```

`package.sh` stages each component's dependencies into `dist-<component>/data` (uv
cross-installs Linux wheels, so the build works from macOS too), bakes the chosen config
variant in as `config.yaml`, and builds all three images: `ak-example-rest-gateway:dev`,
`ak-example-agent-runner:dev`, and `ak-example-ws-gateway:dev` (the last one is only deployed
in the WebSocket walkthrough below).

## k3d (macOS and Linux)

```bash
k3d cluster create ak
k3d image import -c ak ak-example-rest-gateway:dev ak-example-agent-runner:dev
```

Give the pods the OpenAI key and the demo credential as Secrets, then install the chart release with
the dev flavor (`ak-values.yaml` layers the example images, the Secret mount and the credential's
environment variable on top of it). `DEMO_AUTH_TOKEN` is the one credential the `identity` block in
`config.*.yaml` accepts: REST requests may carry it as a bearer token, and the WebSocket walkthrough
below must. Keep it exported, the client reads it. To authenticate against a real issuer instead,
replace the `static` block with an `oidc` one (Auth0, Keycloak and Okta are `oidc` configurations;
Cognito, Entra ID and Firebase have their own types), which needs no Secret: see
[Identity and Access](https://kernel.yaala.ai/docs/next/advanced/identity-and-access).

```bash
kubectl create secret generic openai-credentials --from-literal=OPENAI_API_KEY="$OPENAI_API_KEY"
export DEMO_AUTH_TOKEN="$(openssl rand -hex 16)"
kubectl create secret generic demo-credentials --from-literal=DEMO_AUTH_TOKEN="$DEMO_AUTH_TOKEN"

deploy/deploy.sh            # or deploy/deploy.sh local to install this checkout's chart
kubectl rollout status deployment/ak-agent-kernel-rest-gateway deployment/ak-agent-kernel-agent-runner
```

`deploy.sh` installs the published chart (`oci://ghcr.io/yaalalabs/charts/agent-kernel`,
pinned to the current OAK release; the release pipeline keeps the pin current) and
follows the same contract as `build.sh` and `package.sh`: `local` switches to the chart in
`../../../ak-deployment/ak-k8s/chart`, which is how CI runs it, so a branch's chart changes
are what gets tested. Anything after that is passed to `helm upgrade --install`, which the
variants below use for their `--set` overrides.

The dev flavor has no gateway: port-forward to the REST gateway Service and talk to the agents. The
first request also provisions the JetStream streams (`auto_provision: true` in the dev
posture):

```bash
kubectl port-forward service/ak-agent-kernel-rest-gateway 8000:80 &

curl -s -X POST http://localhost:8000/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Who is Napoleon?", "session_id": "session-1", "agent": "triage"}'
```

The triage agent hands off to the history agent and the reply comes back through
NATS -> agent-runner -> NATS -> Response Handler -> Valkey -> your waiting request. Watch it
happen:

```bash
kubectl logs deployment/ak-agent-kernel-agent-runner -f
```

Cleanup:

```bash
helm uninstall ak
k3d cluster delete ak
```

kind differs only in the image step: `kind load docker-image ak-example-rest-gateway:dev
ak-example-agent-runner:dev`. CI's kind smoke
([chart-test.yaml](../../../.github/workflows/chart-test.yaml)) runs this walkthrough with
`deploy/deploy.sh local`, plus the chart's `chart/ci/kind-smoke-values.yaml` overlay to size
it for a CI node.

## microk8s (native Ubuntu)

The MetalLB addon does not work under Multipass on macOS, so use microk8s on native Ubuntu
only (macOS: k3d above).

```bash
sudo snap install microk8s --classic
microk8s enable hostpath-storage registry metallb   # metallb prompts for an IP range
```

Push the images to the built-in registry instead of importing them:

```bash
docker tag ak-example-rest-gateway:dev localhost:32000/ak-example-rest-gateway:dev
docker tag ak-example-agent-runner:dev localhost:32000/ak-example-agent-runner:dev
docker push localhost:32000/ak-example-rest-gateway:dev
docker push localhost:32000/ak-example-agent-runner:dev
```

Install as under k3d, with the registry prefix and (optionally) a MetalLB-backed
LoadBalancer instead of the port-forward:

```bash
HELM="microk8s helm" deploy/deploy.sh \
  --set global.imageRegistry=localhost:32000 \
  --set image.pullPolicy=IfNotPresent \
  --set serviceLB.enabled=true
microk8s kubectl get service ak-agent-kernel-rest-gateway-lb   # EXTERNAL-IP from the MetalLB pool
```

## k3s

Closest-to-production baremetal parity: install k3s with its bundled ServiceLB and Traefik
disabled, then run the real `values-baremetal.yaml` flavor (MetalLB, Envoy Gateway,
cert-manager as prerequisites) instead of the dev flavor:

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--disable=traefik --disable=servicelb" sh -
```

The chart install follows [ak-deployment/ak-k8s/README.md](../../../ak-deployment/ak-k8s/README.md)
with `-f ./chart/values-baremetal.yaml` in place of the dev flavor, plus one step that install does
not take: this example's images need the identity block's credential, and without it the rest-gateway pod
crash-loops (the `static` provider cannot resolve `DEMO_AUTH_TOKEN` at startup). Create the Secret
as in the k3d walkthrough and hand it to the REST gateway (and to `wsGateway.extraEnv` too once the
gateway tier is on):

```bash
kubectl create secret generic demo-credentials --from-literal=DEMO_AUTH_TOKEN="$DEMO_AUTH_TOKEN"
helm install ak ./chart -f ./chart/values-baremetal.yaml <the image and OpenAI key flags> \
  --set 'restGateway.extraEnv[0].name=DEMO_AUTH_TOKEN' \
  --set 'restGateway.extraEnv[0].valueFrom.secretKeyRef.name=demo-credentials' \
  --set 'restGateway.extraEnv[0].valueFrom.secretKeyRef.key=DEMO_AUTH_TOKEN'
```

`FLAVOR=baremetal deploy/deploy.sh` does the same from this directory: it layers `ak-values.yaml`,
which carries those entries and the `openai-credentials` mount, on the baremetal flavor. The
dev-flavor walkthrough above also works on k3s unchanged (k3s ships a local-path StorageClass).

## A2A and MCP

The REST gateway also serves A2A (`/a2a/triage`) and MCP (`/mcp/`), both turned on by the `a2a`
and `mcp` blocks in the baked-in config. They go through the queue exactly like a REST chat
request: the REST gateway enqueues, the agent runner executes, and the reply waits in Valkey until
the waiting caller reads it. Two consequences:

- Both entry points register the same agents, defined once in `app_agents.py`. The runner
  executes them; the REST gateway builds the A2A cards and the MCP agent tools from them.
  A REST gateway without them logs a warning at startup and serves an empty A2A catalog and no
  MCP agent tools.
- What each agent publishes comes from the `registry` block of the baked-in config. Every agent
  declares its description there (the A2A card and the MCP tool carry it; an agent's instructions
  are never published), and `math` and `history` are kept off A2A and MCP with
  `surfaces: [rest]`, so only `triage` is served on those two.
- A reply is picked up by polling the response store, so it takes at least about one
  `execution.response_store.delay` (1 s here), however fast the agent is.

`mcp.stateless_http` is on because outside the dev flavor the chart runs two rest-gateway
replicas, and a stateful MCP session would be pinned to one of them. A2A answers `message:send`
only: the cards declare `streaming: false`, so `message:stream` is refused.

With the port-forward from the walkthrough running, and `DEMO_AUTH_TOKEN` still exported (the
client sends it as the bearer token on both calls; MCP refuses a call without one once an
`identity` block is configured, A2A would run it anonymous):

```bash
uv run python protocol_client.py http://localhost:8000
```

It prints both replies and exits non-zero when either is empty or an error. CI's kind smoke runs
it right after the chat request, with the same credential it created the `demo-credentials`
Secret from.

## Secrets

The agent runner reads `OPENAI_API_KEY` through OAK's secret resolution
(`secret.provider.type: kubernetes` in `config.*.yaml`), not from an environment variable. The
chart's `secretStore` in `ak-values.yaml` mounts each listed Secret read-only at
`/var/run/secrets/agentkernel/<secret-name>/`, one file per data key, so the key is the file
`/var/run/secrets/agentkernel/openai-credentials/OPENAI_API_KEY`.

- **An environment variable wins.** If `OPENAI_API_KEY` is set and non-empty in the container, it is used and the
  mount is not read.
- **Key naming.** The data key must be named `OPENAI_API_KEY` exactly. The old `openai` Secret's `api-key` key is
  never read.
- **A second Secret** (for example `slack-credentials`): add it to `secretStore.secrets` in `ak-values.yaml`
  (or with `--set`) and roll out. **A new key in an existing Secret** needs no values edit: it appears in the mount
  after the kubelet's refresh delay.
- **Running the runner locally:** export `OPENAI_API_KEY` (the environment wins), or point
  `AK_SECRET__PROVIDER__KUBERNETES__MOUNT_PATH` at a directory holding `openai-credentials/OPENAI_API_KEY`.
- **Rotation.** This example hands the key to the OpenAI SDK once, at import, so after rotating
  `openai-credentials` run `kubectl rollout restart deployment/ak-agent-kernel-agent-runner`. Code that calls
  `SecretManager.current().get(...)` on each use picks the new value up after the kubelet refresh plus
  `secret.cache_ttl`.
- **Upgrading from the `extraEnv` version of this example:** create `openai-credentials` as above; the old `openai`
  Secret is no longer referenced.
- **The demo credential is the exception.** `DEMO_AUTH_TOKEN`, the credential of the `identity` block, is read by
  the REST gateway and the WebSocket gateway at startup, and neither of those tiers has the `secretStore` mount, so
  `ak-values.yaml` injects it as an environment variable from the `demo-credentials` Secret through
  `restGateway.extraEnv` and `wsGateway.extraEnv`. The per-tier keys keep it off the agent runner, the tier that
  runs the LLM's tools and never builds the provider; the top-level `extraEnv` would reach every tier.
- **Published flow.** `deploy/deploy.sh` without `local` works only once a release publishes a chart and an
  `agentkernel` version that carry the Kubernetes provider and `secretStore`; `deploy/deploy.sh local` uses this
  checkout for both.

## The Kafka variant

Kafka expects its topics to exist before the pipeline starts (OAK never creates
them), and the transport keeps its retry/dedup bookkeeping in the session store. The chart
renders the cluster and topics as Strimzi CRs:

```bash
# once per cluster: the Strimzi operator
kubectl create namespace kafka
kubectl create -f 'https://strimzi.io/install/latest?namespace=kafka' -n kafka
kubectl set env deployment/strimzi-cluster-operator -n kafka STRIMZI_NAMESPACE=default

cd deploy && ./package.sh kafka && cd ..   # bake config.kafka.yaml in as config.yaml
k3d image import -c ak ak-example-rest-gateway:dev ak-example-agent-runner:dev

deploy/deploy.sh \
  --set transport.type=kafka --set kafka.enabled=true --set kafka.replicas=1 \
  --set kafka.partitions=4 --set kafka.topicReplicas=1 --set nats.enabled=false
```

The chat request is byte-for-byte the same as under NATS: the transport is infrastructure,
not API.

## WebSocket streaming (async mode)

The REST modes above need no gateway tier. For token streaming, the third image
(`ak-example-ws-gateway`, from `app_ws_gateway.py`) runs the WebSocket gateway: it
authenticates each handshake's `?token=` through the identity provider in `config.*.yaml` (the
`static` provider, whose one credential is the `DEMO_AUTH_TOKEN` you created above, mapped to the
principal `demo-user`), enqueues chat frames straight to the transport, and receives
each reply chunk from the Response Handler on its authenticated `/internal/push` endpoint.
The connection table rides the session store, which values-dev already puts on Valkey.

Switch the running release to `async` + `delta` with the gateway enabled (config unchanged:
each override is one env var away). `execution.messageType` only reaches the pods from a chart
that renders it: until a release publishes one, run `deploy/deploy.sh local` with the same flags,
or the published chart silently drops the override and replies arrive whole:

```bash
k3d image import -c ak ak-example-ws-gateway:dev    # kind: kind load docker-image ...

deploy/deploy.sh \
  --set execution.mode=async --set execution.messageType=delta \
  --set wsGateway.enabled=true --set wsGateway.replicaCount=1 \
  --set wsGateway.image.repository=ak-example-ws-gateway \
  --set wsGateway.auth.token="$(openssl rand -hex 16)"
kubectl rollout status deployment/ak-agent-kernel-ws-gateway
```

Then connect and stream (the client lives in this directory; `./build.sh` installed its
dependencies, and it sends the `DEMO_AUTH_TOKEN` you exported as the handshake's token):

```bash
kubectl port-forward service/ak-agent-kernel-ws-gateway 18001:8000 &
uv run python ws_client.py ws://localhost:18001/ws "Tell me about Napoleon in two sentences."
```

The client prints a `CHAT_QUEUED` acknowledgement, then the `STREAM_CHUNK` frames as the
runner produces them, the last one carrying `done: true` (in `async` mode a single
`CHAT_RESPONSE` frame arrives instead). Each chunk traveled
gateway -> NATS -> agent-runner -> NATS -> Response Handler -> the gateway pod holding your
socket, resolved through the shared connection store, so the reply finds you on whichever
gateway pod you are connected to.
