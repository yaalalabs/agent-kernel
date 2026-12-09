# Sandbox Queue Broker on Kubernetes: the NATS chart shape

The #503 fully-in-cluster shape: the Open Agent Kernel two-process pipeline AND the sandbox
broker worker, all deployed by [the Helm chart](../../../ak-deployment/ak-k8s/) over NATS
JetStream. Agents run in the `agent-runner` pods; their sandbox executions travel the
sandbox queues to the `sandbox-worker` pod, which runs them as pods in a **hardened
namespace** (Pod Security Admission `restricted`, default-deny egress, a pinned non-root
securityContext) under a ServiceAccount bound to nothing.

```
app_rest_gateway.py       RESTGateway.run()            the rest-gateway image's entry point
app_agent_runner.py       agents + AgentRunner.run()   the runner image's entry point
app_sandbox_worker.py     QueueBrokerWorker.run()      the sandbox worker image's entry point
config.nats.yaml          baked in as config.yaml by package.sh (sandbox block included)
sandbox-values.yaml       chart overlay: images + sandboxWorker + hardening
deploy/Dockerfile.*       one image per component, python:3.12-slim + staged dependencies
deploy/package.sh         stages dependencies and builds the three images
deploy/deploy.sh          installs the chart release: the published chart, or "local" for this checkout's chart
app_test.py               the automated walkthrough (kind + helm; self-skips without them)
```

This example builds on [examples/k8s/openai-queue-mode](../../k8s/openai-queue-mode/) (read
its README for the pipeline itself and the cluster options); the Kafka half of #503, where
the agent side lives OUTSIDE the cluster, is [../broker-kafka](../broker-kafka/).

## Prerequisites

- Docker, [uv](https://docs.astral.sh/uv/), Helm 3.14+ (or 4), kubectl
- A micro-cluster: [k3d](https://k3d.io) on macOS, kind, microk8s, or k3s
- An OpenAI API key

## Build and deploy

```bash
./build.sh                  # or ./build.sh local to use a locally built agentkernel wheel
cd deploy && ./package.sh && cd ..    # or ./package.sh local

k3d cluster create ak
k3d image import -c ak ak-sbx-rest-gateway:dev ak-sbx-agent-runner:dev ak-sbx-sandbox-worker:dev
# kind instead: kind load docker-image ak-sbx-rest-gateway:dev ak-sbx-agent-runner:dev ak-sbx-sandbox-worker:dev

kubectl create secret generic openai --from-literal=api-key="$OPENAI_API_KEY"

deploy/deploy.sh            # or deploy/deploy.sh local to install this checkout's chart
kubectl rollout status deployment/ak-agent-kernel-rest-gateway deployment/ak-agent-kernel-agent-runner \
  deployment/ak-agent-kernel-sandbox-worker
```

`deploy/deploy.sh` installs the published chart (`oci://ghcr.io/yaalalabs/charts/agent-kernel`,
pinned to the current release) with the dev flavor and this example's `sandbox-values.yaml`
overlay, on the same contract as `build.sh` and `package.sh`: `local` switches to the chart in
`../../../ak-deployment/ak-k8s/chart`, which is how `app_test.py` and CI run it, so unreleased
chart changes are what gets tested.

The overlay creates the `ak-sandboxes` namespace with the PSA `restricted` label, a
default-deny egress NetworkPolicy over every sandbox pod, the worker's ServiceAccount + Role
(pods and `pods/exec` in `ak-sandboxes`, nothing else), and the `ak-sandbox-pod`
ServiceAccount that sandbox pods run as, deliberately bound to nothing.

## The walkthrough: bounded wait, promotion, recovery

Port-forward the REST API:

```bash
kubectl port-forward service/ak-agent-kernel-rest-gateway 8000:80 &
```

**1. A short execution completes inside the bounded wait** (`broker.wait_timeout: 8`): the
runner pod enqueues the request on `SANDBOX_REQUESTS`, the worker creates a pod in
`ak-sandboxes`, executes, sends the completion over `SANDBOX_COMPLETIONS` into Valkey, and
the runner's poll picks it up, all within one chat turn:

```bash
curl -s -X POST http://localhost:8000/api/v1/chat -H 'Content-Type: application/json' -d '{
  "prompt": "Run python in the sandbox to compute sum(range(10**6)) and reply with only the number.",
  "session_id": "s1", "agent": "coder"}'
```

Watch the sandbox pod appear (and stay, for session reuse) in the hardened namespace:

```bash
kubectl get pods -n ak-sandboxes
```

**2. A long execution promotes: the turn ends with a pending task.** The tool waits 8
seconds, then returns a pending task handle and the agent tells you so:

```bash
curl -s -X POST http://localhost:8000/api/v1/chat -H 'Content-Type: application/json' -d '{
  "prompt": "Run python in the sandbox: import time; time.sleep(30); print(\"DONE-4242\"). If the sandbox reports the execution as pending, reply with exactly PENDING and the task id.",
  "session_id": "s1", "agent": "coder"}'
```

Meanwhile the execution keeps running in the worker; its completion record lands in the
response store whenever it finishes, whether or not anyone is waiting.

**3. Recover the result on the next turn with `check_sandbox_task`.** Wait ~30 seconds,
then ask the same session:

```bash
curl -s -X POST http://localhost:8000/api/v1/chat -H 'Content-Type: application/json' -d '{
  "prompt": "Check that pending sandbox task now and reply with only the output it captured.",
  "session_id": "s1", "agent": "coder"}'
```

The reply is `DONE-4242`: `check_sandbox_task` returns the finished task's bounded output
(the wait-then-check recovery contract; no completion events, no re-invocation).

**4. See the hardening bite.** Egress is default-denied for sandbox pods, so a network
request from sandboxed code fails:

```bash
curl -s -X POST http://localhost:8000/api/v1/chat -H 'Content-Type: application/json' -d '{
  "prompt": "Run python in the sandbox that fetches https://example.com with a 5 second timeout and prints the status code. If it fails for any reason, reply with only the word OFFLINE.",
  "session_id": "s1", "agent": "coder"}'
```

And the namespace itself rejects non-compliant pods (`kubectl get ns ak-sandboxes
--show-labels` shows the PSA label); the provider's hardened securityContext defaults plus
the `security_context` block in config.nats.yaml are what let the sandbox pods pass it.

Cleanup:

```bash
helm uninstall ak
kubectl delete namespace ak-sandboxes   # chart-created; pods in it are gone with it
k3d cluster delete ak
```

## Production notes

- Swap `python:3.12-slim` for your security team's hardened image; keep it non-root and
  give it whatever interpreters your agents need, each declared in the provider's
  `language_runtimes` (default `python: [python, -c]`). The image is the operator's contract:
  `install_packages` runs only on a profile whose policy sets `package_install`, using the
  installer the provider's `package_installers` names (default `pip install`) inside that
  image, and OS packages belong in the image build. With this example's read-only root filesystem and
  non-root user, the default `pip install` can fail; use the installer prefix for that posture in the
  "Installer prefixes per posture" table of the sandbox guide.
- Set `auto_provision: false` and manage the four JetStream streams (chat + sandbox) as
  NACK CRs: `natsResources.enabled` in the chart renders all four (the sandbox pair is
  included whenever `sandboxWorker.enabled` is set).
- Size `sandbox.broker.queue.nats.ack_wait` above the sandbox provisioning time plus your largest
  effective timeout (`policy.timeout`, or `policy.package_install.timeout` for installs) plus the
  worker's 10-second backstop. Provisioning runs before the execution timer starts, and a Kubernetes
  pod can take up to `create_timeout` (120 seconds by default) to reach Running. If `ack_wait` is
  shorter, a still-running execution gets redelivered and runs twice (at-least-once semantics).
- When upgrading, roll the sandbox worker before the agent pods: the worker enforces the
  sandbox permissions the agent side sends.
- A custom `package_rules` class (a dotted path to your own `PackageSpecRule`) must be
  importable in **both** the runner image and the sandbox-worker image: the runner resolves
  it at agent construction and fails with `SandboxConfigError` when it is missing.
- With KEDA installed, `keda.enabled: true` also scales the sandbox worker on the
  `SANDBOX_REQUESTS` backlog.
