# #915: AWS ECS benchmark host (`ecs`, WebSocket), implementation spec

- **Issues:** #915
- **Follows:** `design.md`, approved
- **Readers:** the agent that implements it, then a maintainer spot-checking.

How [design.md](design.md) is built. There are five parts:

1. a one-line module change in `ak-deployment/ak-aws/containerized/` (`propagate_tags`);
2. the deployment folder `benchmark/app/deploy/aws/ecs/websocket/`;
3. four fetchers under `benchmark/ak_bench/fetchers/aws/`;
4. the `ecs` entry in `benchmark/ak_bench/hosts/aws.py`;
5. two small harness changes (`TIER_ORDER`, the `max_cooldown_s` default).

Everything else is #914's shared AWS code, used as it is: `AwsClients`, `LogsInsights`, `MetricData`,
`DelayedPeriods`, `SqsQueueDepthFetcher`, `CloudWatchLogsTraceFetcher` and `CostExplorerCostFetcher`. The Lambda spec
([914 spec.md](../914-lambda-ws-complete-host/spec.md)) is the pattern. Where this spec says "as on Lambda", the
Lambda folder's file is copied and only the named lines change.

Dev skills this follows: `ak-dev-bench-new-host`, `ak-dev-bench-new-fetcher`, `ak-dev-bench-architecture`.

## Design

### Layout of new and changed files

```
ak-deployment/ak-aws/containerized/
├── modules/agent-runner/main.tf           # aws_ecs_service.agent_runner: propagate_tags = "SERVICE"
└── modules/rest-service/main.tf           # module "ecs_service": propagate_tags = "SERVICE"
changelog.d/
├── 915.changed.md                         # the module change
└── 915.added.md                           # the ecs host
benchmark/
├── ak-bench.example.yaml                  # fetchers.aws.ecs_api; max_cooldown_s comment
├── README.md                              # ecs host, caller IAM, max_cooldown_s 1800
├── ak_bench/
│   ├── config.py                          # StepRunConfig.max_cooldown_s = 1800
│   ├── hosts/aws.py                       # HOSTS["ecs"]
│   ├── hosts/registry.py                  # docstring
│   ├── results/graphs/step_graphs.py      # TIER_ORDER starts with rest_service
│   └── fetchers/aws/
│       ├── scaling/ecs_api.py                     # NEW EcsApiScalingInfoFetcher
│       ├── scaling/ecs_scaling_activities.py      # NEW EcsScalingActivitiesScalingInfoFetcher (not bound)
│       ├── resources/ecs_container_insights.py    # NEW EcsContainerInsightsResourceFetcher
│       └── resources/cloudwatch_metric.py         # NEW CloudWatchMetricResourceFetcher (not bound)
├── app/
│   ├── pyproject.toml                     # rest_service extra
│   ├── README.md                          # the ECS entry files
│   └── deploy/
│       ├── README.md                      # folder tree: aws/ecs/websocket/
│       └── aws/
│           └── ecs/websocket/             # NEW
│               ├── README.md
│               ├── providers.tf  variables.tf  main.tf  outputs.tf  terraform.tfvars  .terraform.lock.hcl
│               ├── terraform_env.sh  deploy.sh  destroy.sh
│               ├── Dockerfile.rest_service  Dockerfile.agent_runner
│               └── rest_service.py  agent_runner.py
└── tests/
    ├── fetchers/aws/scaling/test_aws_scaling_ecs_api.py                    # NEW
    ├── fetchers/aws/scaling/test_aws_scaling_ecs_scaling_activities.py     # NEW
    ├── fetchers/aws/resources/test_aws_resources_ecs_container_insights.py # NEW
    ├── fetchers/aws/resources/test_aws_resources_cloudwatch_metric.py      # NEW
    ├── deploy/test_ecs_terraform_env.py                                    # NEW
    ├── hosts/test_aws_hosts.py            # ecs lists
    ├── results/test_plots.py              # rest_service first
    ├── test_config.py                     # 1800 default
    └── test_registries.py                 # ecs is a built-in
.agents/skills/ak-dev-bench-new-host/SKILL.md, .agents/skills/ak-dev-bench-new-fetcher/SKILL.md
docs/specs/786-benchmark-system/design.md  # R answers after the first run (D9)
```

The design names every file in this tree except `tests/deploy/test_ecs_terraform_env.py` (SD3).

### Module change (`ak-deployment/ak-aws/containerized/`)

- `modules/agent-runner/main.tf:368` (`resource "aws_ecs_service" "agent_runner"`): add
  `propagate_tags = "SERVICE"` after `launch_type`.
- `modules/rest-service/main.tf:330` (`module "ecs_service"`, `terraform-aws-modules/ecs` 6.10.0): add
  `propagate_tags = "SERVICE"` as its own commented paragraph after `security_group_ids` (module variable
  `propagate_tags`, `modules/service/variables.tf:250`); after `launch_type`, the comment line would make
  `terraform fmt` realign the six lines above it.
- Provider 6.70.0 changes `propagate_tags` in place (`UpdateService`), so an existing service isn't replaced; tasks
  started after the apply carry the tags.
- Both get the one-line comment `# copy the service's tags (and the provider's default_tags) onto each task, so its
  cost carries them`.
- `README.md` of the module: one line under the ECS services saying tasks carry their service's tags.
- `changelog.d/915.changed.md`: "Terraform (`ak-aws` containerized): both ECS services set `propagate_tags =
  "SERVICE"`, so their tasks carry the service's tags and tag-based cost reports include Fargate tasks. On the next
  `terraform apply` the REST service rolls its tasks; agent runner tasks get the tags as they are replaced." (The
  upstream service module defaults `force_new_deployment = true`; the agent runner's own `aws_ecs_service` doesn't.)

Nothing else in `ak-deployment/` changes.

### Deployment folder `benchmark/app/deploy/aws/ecs/websocket/`

#### Working files

All per-deployment files live under `W = $AK_BENCH_OUTPUT/ecs/`:

| Path | What | Written by | Removed by |
|---|---|---|---|
| `W/dist_rest_service/`, `W/dist_agent_runner/` | one image source folder per service: `Dockerfile` and `app/` (installed packages and the app files) | `deploy.sh` | `destroy.sh` on success |
| `W/terraform/` | `TF_DATA_DIR` | `terraform init` | `destroy.sh` on success |
| `W/terraform-output.json` | `terraform output -json deployment` before the task definition fields are added | `deploy.sh` | `deploy.sh`, once `deployment.json` is written |

- `TF_PLUGIN_CACHE_DIR` and the committed `.terraform.lock.hcl` work as on Lambda (914 spec, "Working files"). The lock
  file is made with `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64 -platform=darwin_amd64`
  (with the local module source, as on Lambda).

#### Inputs (`terraform_env.sh`)

Sourced by both scripts:

```bash
W="$AK_BENCH_OUTPUT/ecs"
export TF_DATA_DIR="$W/terraform"
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

export TF_VAR_deployment_id="$AK_BENCH_DEPLOYMENT_ID"
# Resource names: akb- + 12 hex chars of SHA-256 of the deployment id (16 chars; ALB / target group names allow 32)
PREFIX="$(python3 -c 'import hashlib, sys; print("akb-" + hashlib.sha256(sys.argv[1].encode()).hexdigest()[:12])' "$AK_BENCH_DEPLOYMENT_ID")"
export TF_VAR_prefix="$PREFIX"
REGION="$(sed -n 's/^region *= *"\(.*\)"/\1/p' terraform.tfvars)"
TF_VAR_dist_dir="$(python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1]))' "$W")"
export TF_VAR_dist_dir
if [ -n "${AK_BENCH_MOCK_AGENT_MAX_DELAY_S:-}" ]; then
	export TF_VAR_mock_min_delay_s="$AK_BENCH_MOCK_AGENT_MIN_DELAY_S"
	export TF_VAR_mock_max_delay_s="$AK_BENCH_MOCK_AGENT_MAX_DELAY_S"
fi

tf_init() {
	terraform init -input=false -backend-config="key=benchmarks/ecs-websocket/$AK_BENCH_DEPLOYMENT_ID/terraform.tfstate"
}
```

- No `TF_VAR_host_settings`: ECS reads no `host_settings.ecs` key (DD9). `AK_BENCH_HOST_SETTINGS` is ignored.
- `TF_VAR_vpc_id` / `TF_VAR_private_subnet_ids` are optional and come from the caller's shell, as on Lambda
  (`lambda/websocket/variables.tf:15-30`). There is no `TF_VAR_security_group_id` (SD5).
- `region` comes from the committed `terraform.tfvars` (`region = "us-east-2"`). `REGION` is the same value, for the
  AWS CLI calls.

**Where a bad input fails:**

- `10 × max delay ≥ 360 s`: the `mock_max_delay_s` validation, at plan time.
- The real agent without `OPENAI_API_KEY`: the `openai_api_key` validation, at plan time.
- An unknown `host_settings.ecs` key: ignored.

#### `deploy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`. Runs with the folder as its working directory.

1. `source ./terraform_env.sh`; `TARGET=(--python-platform x86_64-manylinux_2_34 --python-version 3.12)` (the
   images are `linux/amd64` with Python 3.12; the `ecr` module builds with `platform = "linux/amd64"`).
2. `BUILD_AK_LOCAL`, the `--build-ak-local` guard and `AK_REQUIREMENT`, as in `lambda/websocket/deploy.sh:55-65`.
   The guard's message: `the ecs websocket deployment needs --build-ak-local until an agentkernel release has
   execution.mode websocket and TRACE` (DD3: the pinned 0.10.2 refuses both).
3. `create_image_folder <entry>` for `rest_service`, then `agent_runner`. Each one runs from `benchmark/app/`
   (`pushd ../../../..`):
   - `rm -rf "$W/dist_<entry>"`; `mkdir -p "$W/dist_<entry>/app"`;
   - `uv export --extra <entry> --no-hashes --no-dev --no-emit-package agentkernel > "$W/requirements.txt"`, plus the
     `$AK_REQUIREMENT` line;
   - `uv pip install -r "$W/requirements.txt" --target="$W/dist_<entry>/app" "${TARGET[@]}"`. With
     `BUILD_AK_LOCAL=true`, add `--find-links ../../ak-py/dist --upgrade-package agentkernel --reinstall-package
     agentkernel`, then run the `diff -rq -x __pycache__ ../../ak-py/src/agentkernel "$W/dist_<entry>/app/agentkernel"`
     check. If it fails, print `agentkernel in dist_<entry> is not ak-py's working tree` and exit 1;
   - copy `identity.py config.yaml deploy/aws/ecs/websocket/<entry>.py` into `app/`. For `agent_runner`, also copy
     `agent.py mock_agent.py`;
   - `cp deploy/aws/ecs/websocket/Dockerfile.<entry> "$W/dist_<entry>/Dockerfile"`;
   - print `dist_<entry>: <MB> MB, before the base image`.

   Then `rm -f "$W/requirements.txt"`.
4. Secrets: `export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"`. With the real agent (no
   `AK_BENCH_MOCK_AGENT_MAX_DELAY_S`), `export TF_VAR_openai_api_key="${OPENAI_API_KEY:-}"`.
5. `tf_init`; `terraform apply -input=false -auto-approve`. Terraform builds both images and pushes them to ECR.
6. `terraform output -json deployment > "$W/terraform-output.json"`.
7. Task definition fields (DD7). For each tier in `rest_service runner`:
   - `SERVICE` and `CLUSTER` are read from `terraform-output.json` (`resources.<tier>.service` / `.cluster`) with
     `python3 -c`;
   - `aws ecs wait services-stable --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE"` (every 15 s, at most
     10 min): `terraform apply` returns before the tasks run, and a step started first would take 0 running tasks as
     its start count, so its cool-down would never settle;
   - `TD="$(aws ecs describe-services --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE" --query
     'services[0].taskDefinition' --output text)"`;
   - `aws ecs describe-task-definition --region "$REGION" --task-definition "$TD" --query 'taskDefinition'
     --output json > "$W/td_<tier>.json"`.
8. `python3 - "$W" > "$W/deployment.json" <<'EOF'` merges the files, then `mv "$W/deployment.json"
   "$AK_BENCH_OUTPUT/deployment.json"`, so a failed merge never leaves a partial `deployment.json`:
   - for each tier, `family` = `taskDefinition.family`;
   - for each tier, the log group = the `awslogs-group` option of the task definition's containers whose
     `logConfiguration.logDriver` is `awslogs`. Exactly one such container is required. Otherwise the script exits 1
     with `task definition <family> has <n> awslogs containers, expected 1`;
   - it sets `resources.<tier>.task_family = family` and `logs.<tier> = group`, and prints the JSON.

   Then `rm -f "$W/terraform-output.json" "$W"/td_*.json`.

The secrets are only ever in `TF_VAR_*` of the Terraform process.

#### `destroy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`.

1. `source ./terraform_env.sh`.
2. `export TF_VAR_auth_secret="${AK_BENCH_AUTH_SECRET:-destroy-placeholder}"`;
   `export TF_VAR_openai_api_key="${OPENAI_API_KEY:-destroy-placeholder}"`.
3. `mkdir -p "$W/dist_rest_service" "$W/dist_agent_runner"`. The `ecr` module hashes the source folder at plan time,
   so an empty folder is enough for a destroy.
4. `tf_init`; `terraform destroy -input=false -auto-approve`.
5. Container Insights log group (DD6), `G="/aws/ecs/containerinsights/$PREFIX/performance"`:

   ```bash
   # ECS creates this group itself and can recreate it from buffered metrics after the cluster is gone (design DD6)
   delete_insights_group() {
   	local out
   	out="$(aws logs delete-log-group --region "$REGION" --log-group-name "$G" 2>&1)" && return 0
   	grep -q ResourceNotFoundException <<<"$out" && return 0
   	echo "$out" >&2
   	exit 1
   }
   echo "waiting 180 s before deleting $G"; sleep 180; delete_insights_group
   echo "waiting 120 s for a late recreate of $G"; sleep 120; delete_insights_group
   ```

   The second call deletes the group only if it came back, and does nothing otherwise. The script waits 300 s in
   every case, even when the cluster never ran a task.
6. On success: `rm -rf "$W"/dist_* "$W/terraform"`.

Never reads `deployment.json`.

#### Terraform

`providers.tf`: a copy of `lambda/websocket/providers.tf`, with the key comment changed to `benchmarks/ecs-websocket/...`
and the pins commented `# same pins as ak-deployment/ak-aws/containerized/main.tf`.

`variables.tf`:

| Variable | Type, default | Notes |
|---|---|---|
| `deployment_id` | `string` | the tag value and `product_display_name` |
| `prefix` | `string` | from `terraform_env.sh`. Validation: `can(regex("^akb-[0-9a-f]{12}$", var.prefix))`, message `prefix must be akb- and 12 hex characters (terraform_env.sh)` |
| `region` | `string` | `terraform.tfvars` |
| `vpc_id`, `private_subnet_ids` | as on Lambda, default `null`, with the same "together or neither" validation | |
| `dist_dir` | `string` | relative to the folder |
| `mock_min_delay_s`, `mock_max_delay_s` | `string`, default `null` | validation on `mock_max_delay_s`: `var.mock_max_delay_s == null \|\| try(tonumber(var.mock_max_delay_s) * 10 < 360, false)`, message `batch_size 10 x mock_agent.max_delay must stay under the 360 s input visibility timeout (max_delay under 36 s).` |
| `auth_secret` | `string`, `sensitive` | |
| `openai_api_key` | `string`, `sensitive`, default `null` | the same validation as on Lambda (`lambda/websocket/variables.tf:83-86`) |

`main.tf`:

```hcl
data "aws_caller_identity" "current" {}

locals {
  # Every value set explicitly, so a change of AK's defaults doesn't change the benchmark silently (design DD9).
  # outputs.tf reads the same locals, so deployment.json and the deployed values can't drift.
  rest_service = { cpu = 256, memory = 512, desired_count = 1 }
  runner       = { cpu = 512, memory = 1024, desired_count = 1 }
  scaling      = { enabled = true, min_count = 1, max_count = 10, backlog_target = 10, scale_in_cooldown = 60, scale_out_cooldown = 30 }
  batch_size   = 10 # variables.tf checks the mock delay against this and the input visibility timeout
  visibility   = { input = 360, output = 300 }
  retention_s  = 300
  mock         = var.mock_max_delay_s != null
  env = merge(
    { AK_EXECUTION__QUEUES__TYPE = "sqs", AK_SECRET__PROVIDER__TYPE = "aws_ssm" },
    local.mock ? {
      AK_BENCH_MOCK_AGENT_MIN_DELAY_S = var.mock_min_delay_s
      AK_BENCH_MOCK_AGENT_MAX_DELAY_S = var.mock_max_delay_s
    } : {},
  )
}

module "ak" {
  # The repo's module, not the registry release: 0.10.2 has no websocket execution_mode and no propagate_tags (design DD3)
  source = "../../../../../../ak-deployment/ak-aws/containerized"

  providers = { aws = aws, docker = docker }

  region                       = var.region
  prefix                       = var.prefix
  container_type               = "ecs"
  vpc_id                       = var.vpc_id
  private_subnet_ids           = var.private_subnet_ids
  product_display_name         = "ak-bench ${var.deployment_id}"
  queue_mode                   = true
  execution_mode               = "websocket"
  ssm_enabled                  = true
  create_redis_cluster         = false
  create_valkey_cluster        = false
  create_dynamodb_memory_table = false
  enable_api_gateway_logs      = false
  environment_variables        = local.env

  rest_service = {
    cpu           = local.rest_service.cpu
    memory        = local.rest_service.memory
    desired_count = local.rest_service.desired_count
    package_path  = "${var.dist_dir}/dist_rest_service"
  }
  agent_runner = {
    cpu           = local.runner.cpu
    memory        = local.runner.memory
    desired_count = local.runner.desired_count
    package_path  = "${var.dist_dir}/dist_agent_runner"
  }
  scaling_config = local.scaling

  queue_config = {
    input_queue_visibility_timeout         = local.visibility.input
    output_queue_visibility_timeout        = local.visibility.output
    input_queue_message_retention_seconds  = local.retention_s
    output_queue_message_retention_seconds = local.retention_s
    batch_size                             = local.batch_size
    input_queue_create_dlq                 = false
    output_queue_create_dlq                = false
  }
}

# AK's SSM provider reads key K at /ak/<secret.prefix>/<k lowercased>; the module's ssm_enabled grants both services
# /ak/<prefix>/* and sets AK_SECRET__PREFIX = prefix
resource "aws_ssm_parameter" "auth_secret" {
  name  = "/ak/${var.prefix}/ak_bench_auth_secret"
  type  = "SecureString"
  value = var.auth_secret
}

resource "aws_ssm_parameter" "openai_api_key" {
  count = local.mock ? 0 : 1
  name  = "/ak/${var.prefix}/openai_api_key"
  type  = "SecureString"
  value = var.openai_api_key
}
```

- The local path is six levels up, as in `lambda/websocket/main.tf:61`. Moving to a registry release later is done by
  hand, out of this issue (DD3).
- The queues are FIFO (`modules/queues/main.tf:13,45`); there is no setting for it. `receive_wait_time_seconds`,
  `max_message_size` and the max receive counts keep the module's defaults. They don't change how the benchmark
  behaves, because there is no DLQ.
- `ws_chat_route` and `ws_routes` are left out (the default `chat`).
- The cluster's Container Insights is left at its default (`rest_service.tf:72-79`).

`outputs.tf`:

```hcl
locals {
  # The module leaves terraform-aws-modules/ecs's service autoscaling on for the rest service: its defaults
  # (modules/service/variables.tf, 6.10.0), 1 to 10 tasks on CPU and on memory
  rest_service_autoscaling = {
    metric               = "ECSServiceAverageCPUUtilization and ECSServiceAverageMemoryUtilization"
    target_pct           = 75
    scale_in_cooldown_s  = 300
    scale_out_cooldown_s = 60
  }
  autoscaling = {
    metric               = "BacklogPerTask"
    backlog_target       = local.scaling.backlog_target
    scale_in_cooldown_s  = local.scaling.scale_in_cooldown
    scale_out_cooldown_s = local.scaling.scale_out_cooldown
  }
}

# deploy.sh adds resources.<tier>.task_family and logs from the deployed task definitions (design DD7)
output "deployment" {
  value = {
    endpoint = "${module.ak.websocket_api_endpoint_url}/${module.ak.websocket_api_stage_name}"
    resources = {
      rest_service = { cluster = var.prefix, service = module.ak.rest_service_name }
      runner       = { cluster = var.prefix, service = module.ak.agent_runner_service_name }
    }
    queues = { input = { url = module.ak.input_queue_url }, output = { url = module.ak.output_queue_url } }
    logs   = {}
    settings = {
      region      = var.region
      name_prefix = var.prefix
      tiers = {
        rest_service = { cpu_units = local.rest_service.cpu, memory_mib = local.rest_service.memory,
                         min_workers = 1, max_workers = 10, autoscaling = local.rest_service_autoscaling }
        runner       = { cpu_units = local.runner.cpu, memory_mib = local.runner.memory,
                         min_workers = local.scaling.min_count, max_workers = local.scaling.max_count, autoscaling = local.autoscaling }
      }
      transport = { type = "sqs", fifo = true, batch_size = local.batch_size,
                    visibility_timeout_s = local.visibility, retention_s = local.retention_s }
      session_store    = { type = "in_memory" }
      connection_store = { type = "dynamodb" }
      resource_usage   = { container_insights = "enabled" }
      front_door       = { type = "api_gateway_websocket", path = "VPC Link → NLB → ALB → rest_service" }
      network          = { vpc_id = var.vpc_id, private_subnet_ids = var.private_subnet_ids }
    }
  }
}
```

- The cluster name is `var.prefix`, because the module names the cluster after its `prefix` (`rest_service.tf:76`) and
  has no output for it.
- `tiers` is an object literal, as on Lambda (914 spec, `outputs.tf`). A `for` would build a map, and the values of a
  map must share one type.

#### Images and entry files

`Dockerfile.rest_service`:

```dockerfile
# The rest service's image: deploy.sh copies this file into dist_rest_service next to app/ (the installed packages
# and the app files); the module builds it for linux/amd64 and pushes it to ECR
FROM python:3.12-slim
WORKDIR /app
COPY app/ /app/
EXPOSE 8000
CMD ["python", "rest_service.py"]
```

`Dockerfile.agent_runner`: the same, without `EXPOSE`, with `CMD ["python", "agent_runner.py"]`.

```python
# rest_service.py
from agentkernel.aws import AWSWebsocketAPI

if __name__ == "__main__":
    # $connect authentication, the chat route into the input queue, and the output queue consumer pushing replies
    AWSWebsocketAPI.run()
```

```python
# agent_runner.py
import agent  # noqa: F401  registers the benchmark agent (mock or real) before the runner starts

from agentkernel.pipeline import AgentRunner

if __name__ == "__main__":
    AgentRunner.run()
```

- `AWSWebsocketAPI.run()` (`ak-py/src/agentkernel/deployment/aws/containerized/core/api/websocket_api.py:549`) serves
  `/health` on port 8000 (`api/http.py:63`, `core/config.py:119`). These are the module's defaults for
  `health_check_endpoint` and `container_port`.
- `benchmark/app/pyproject.toml`: add `rest_service = ["agentkernel[aws,api]"]` under
  `[project.optional-dependencies]`, then run `uv lock` in `benchmark/app/`. `agent_runner` stays
  `agentkernel[aws,openai]`.

#### Folder `README.md`

The folder's README covers these points:

- **Prerequisites:** Terraform ≥ 1.11, `uv`, `python3`, the AWS CLI, a running Docker daemon (at deploy and destroy),
  `ecs:DescribeServices` / `ecs:DescribeTaskDefinition` (deploy) and `logs:DeleteLogGroup` (destroy),
  credentials for the module and the state bucket, and `OPENAI_API_KEY` for a real-agent run.
- **What the folder sets:** the sizes, the scaling and the queue settings (DD8 and DD9, with the 60 s scale-in
  cooldown and the reason for it), the `batch_size × max delay < 360` rule, the hashed `prefix` (DD5), and the
  optional `TF_VAR_vpc_id` / `TF_VAR_private_subnet_ids`.
- **Running a benchmark:** pass `--build-ak-local` (required for now, DD3); set `step_run.after_all_steps_wait_s` to
  at least 300 and keep `max_cooldown_s` at 1800.
  Run `after-all-steps` before `finish`.
- **Left after teardown:** nothing. `destroy.sh` deletes the Container Insights log group and takes about 5 minutes
  more for it.
- **Billed cost:** the Lambda README's paragraph, copied.

`benchmark/app/deploy/README.md`: the tree gets `ecs/websocket/` under `aws/`.

### Fetchers

All four are stateless and take `AwsClients` as their first argument. Each returns an empty result for an empty
`deployment.resources` before it reads `settings["region"]`, as the #914 fetchers do. A tier's ids come from
`deployment.resources[tier]`: `cluster`, `service`, `task_family`.

#### `EcsApiScalingInfoFetcher` (`scaling/ecs_api.py`)

```python
class EcsApiScalingInfoFetcher(ScalingInfoFetcher):
    """Desired and running task count of each tier's ECS service now, from DescribeServices (no history)."""

    name = "aws.ecs_api"
    count_types = frozenset({"desired", "running"})

    def __init__(self, clients: AwsClients, **kwargs): ...
    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> ScalingInfo: ...
```

`fetch`:

1. Group the tiers by `cluster`: `{cluster: {service: tier}}`.
2. For each cluster, make one `ecs.describe_services(cluster=cluster, services=sorted(services))` call. A deployment has
   two services, under the API's limit of 10 per call, so there is no splitting (shortcut: a cluster with more than 10
   services raises `ValueError` naming the cluster; split the call if a host ever has that many).
3. A requested service that is not in `services` with `status` `ACTIVE` raises
   `RuntimeError(f"aws.ecs_api: service {service} of tier {tier}: {reason}")`. The reason is its `failures` entry's
   (matched by the last part of the entry's `arn`), else `status DRAINING` / `status INACTIVE` (a deleted service is
   still answered for a while, with stale counts), else `not returned`.
4. For each service in the answer: `CountSample(end, tier, "desired", desiredCount)` and
   `CountSample(end, tier, "running", runningCount)`. The answer is matched to a tier by `serviceName`.

- `ts = end`: the harness passes the time of the read as `end` (`run/step_end_check.py:34`), as for `sqs`.
- `has_value` and `has_data_after` come from `ScalingInfoFetcher` (`fetchers/core/scaling.py:43-48`). `is_settled`
  overrides it (SD9): the base's check (every tier's latest running equals its start count) and every tier's latest
  `desired` equals its latest `running`:

  ```python
  def is_settled(self, now: ScalingInfo, start: ScalingInfo | None) -> bool:
      """Back at the start count, and each tier's desired equals its running: a late scale-out raises desired while running still holds."""
      desired = {s.tier: s.value for s in sorted(now.samples, key=lambda s: s.ts) if s.count_type == "desired"}
      return super().is_settled(now, start) and all(desired.get(tier) == value for tier, value in self._latest_running(now).items())
  ```

#### `EcsContainerInsightsResourceFetcher` (`resources/ecs_container_insights.py`)

```python
class EcsContainerInsightsResourceFetcher(ResourceUsageFetcher):
    """CPU and memory of every task per minute, from the Container Insights performance log events (Type = "Task")."""

    name = "aws.ecs_container_insights"
    metrics = frozenset({("cpu_pct", "value"), ("mem_pct", "value"), ("mem_mb", "value")})
    LOG_GROUP = "/aws/ecs/containerinsights/{cluster}/performance"
    PERIOD_S = 60
    # Timestamp is taken as the start of the minute the event covers; R5 checks it and sets 0 if it is the end
    TIMESTAMP_TO_END_S = 60
    # Events are written about once a minute; searching this long past the step's end finds the last minute's
    WRITE_DELAY_S = 300

    def __init__(self, clients: AwsClients, **kwargs):
        super().__init__(**kwargs)
        self.clients = clients
        self.period_s = self.PERIOD_S
```

`fetch`:

1. `families = {resources[tier]["task_family"]: tier}`; `groups` = the sorted, distinct
   `LOG_GROUP.format(cluster=...)` of the tiers.
2. The query (the families sorted):

   ```
   filter Type = "Task"
   | filter TaskDefinitionFamily in ["<family 1>", "<family 2>"]
   | fields TaskId, TaskDefinitionFamily, CpuUtilized, CpuReserved, MemoryUtilized, MemoryReserved, Timestamp
   ```

3. `LogsInsights(clients.get("logs", region)).query(groups, query, start, end + WRITE_DELAY_S)`, with no `align_s`.
   This is a query without `stats`, so a split cuts by second.
4. For each row: `tier = families.get(row["TaskDefinitionFamily"])`. If there is no tier, the row is skipped.
   `t = datetime.fromtimestamp(float(row["Timestamp"]) / 1000, UTC)` (`float`, as Logs Insights may write a big
   number in E notation). A row with `t` outside `[start, end)` is skipped: the step range is applied here, not in the query, because AWS doesn't say whether `Timestamp` is stored as a number
   or a string, and a Logs Insights comparison on a string field could match nothing. `ts = t +
   timedelta(seconds=TIMESTAMP_TO_END_S)`, `worker = row["TaskId"]`. The row gives these samples:
   - `cpu_pct = CpuUtilized / CpuReserved × 100`, only when `CpuReserved > 0`;
   - `mem_pct = MemoryUtilized / MemoryReserved × 100`, only when `MemoryReserved > 0`;
   - `mem_mb = MemoryUtilized × 1024² / 10⁶` (AWS gives MiB; `mem_mb` is MB = 10⁶ bytes on every host, as
     `aws.lambda_report_memory` writes it), with the class constant `MIB_TO_MB = 1024**2 / 10**6`.

   All three have `stat = "value"`. A row that lacks one of the seven fields raises `KeyError`. Every Task event has
   them, and R5 checks this.
5. Errors: a `ResourceNotFoundException` from `StartQuery` is not caught. It reaches `FetcherInvoker`, which logs it
   as an `ERROR` while the run carries on (D7). Container Insights being off gives no rows, so the result is empty.

#### `EcsScalingActivitiesScalingInfoFetcher` (`scaling/ecs_scaling_activities.py`), not bound

```python
class EcsScalingActivitiesScalingInfoFetcher(ScalingInfoFetcher):
    """One `desired` sample per Application Auto Scaling activity of each tier's service, at the activity's start."""

    name = "aws.ecs_scaling_activities"
    count_types = frozenset({"desired"})
    DESIRED = re.compile(r"Setting desired count to (\d+)\.")

    def __init__(self, clients: AwsClients, **kwargs): ...
```

`fetch`:

- For each tier, read every page of `application-autoscaling.describe_scaling_activities(ServiceNamespace="ecs",
  ResourceId=f"service/{cluster}/{service}", ScalableDimension="ecs:service:DesiredCount")`, following `NextToken`.
- Activities whose `StartTime` is in `[start, end)` are kept. `DESIRED.search(Description)` gives
  `CountSample(StartTime, tier, "desired", int(n))`.
- An activity with `StatusCode` `Failed` hit an error, so the count it names was not set: it adds no sample and adds
  `f"{where}: Failed: {StatusMessage!r}"` to `ScalingInfo.errors`. `Unfulfilled` and `InProgress` keep their sample:
  the count was set, ECS just hadn't reached it.
- An activity with no match adds no sample. It adds
  `f"{where}: no desired count in {Description!r}"` to `ScalingInfo.errors`, where
  `where = f"aws.ecs_scaling_activities: tier {tier}: activity {ActivityId} at {StartTime in UTC, isoformat}"` (boto
  gives `StartTime` in the machine's zone).
- Both tiers have a scalable target (the rest service through the upstream ECS service module's default autoscaling).
  A tier with no activity in the range gets an empty list from AWS, so it has no samples and no error.
- `has_value` is the base's (a `running` sample), so this fetcher always reads as having no value. It can't be in
  `cooldown_checks` (`fetcher_schedule.py:59`).

#### `CloudWatchMetricResourceFetcher` (`resources/cloudwatch_metric.py`), not bound

```python
class CloudWatchMetricResourceFetcher(ResourceUsageFetcher):
    """min / avg / max per period of CloudWatch metrics per tier; worker = None (the metric is per service)."""

    STATS = {"Minimum": "min", "Average": "avg", "Maximum": "max"}

    def __init__(
        self,
        clients: AwsClients,
        name: str,
        namespace: str,
        metrics: dict[str, str],      # CloudWatch metric name -> the resource-usage metric (cpu_pct / mem_pct)
        dimensions: dict[str, str],   # CloudWatch dimension name -> the key of deployment.resources[tier] holding its value
        period_s: int = 60,
        metric_delay_s: float = 120,
        **kwargs,
    ):
        ...
        super().__init__(**kwargs)
        self.name = name
        self.period_s = period_s  # each sample describes the period before its ts
        self.metrics = frozenset((m, s) for m in metrics.values() for s in self.STATS.values())

    @staticmethod
    def _now() -> datetime: ...
```

`fetch`:

1. `read_start, known_until = DelayedPeriods(period_s, metric_delay_s).window(start, end, self._now())`.
2. One `MetricQuery` per (tier, metric, statistic), with
   `id = f"m{tier_index}_{metric_index}_{stat_index}"`, `dimensions = {dim: resources[tier][key] for dim, key in
   dimensions.items()}`. All the queries go in one `MetricData.get(queries, read_start, known_until, period_s)`.
3. For each datapoint `(t, v)`: `ResourceSample(t + period_s, tier, None, metrics[metric], STATS[stat], v)`.
   A missing minute gives no sample, and minutes after `known_until` are not read.

The ECS setup, written in the comment in `hosts/aws.py`:

```python
CloudWatchMetricResourceFetcher(
    clients, "aws.ecs_service_metrics", "AWS/ECS",
    {"CPUUtilization": "cpu_pct", "MemoryUtilization": "mem_pct"},
    {"ClusterName": "cluster", "ServiceName": "service"},
)
```

### `ecs` host (`hosts/aws.py`)

New lines, added next to the existing objects:

```python
ecs_api = EcsApiScalingInfoFetcher(clients)
container_insights = EcsContainerInsightsResourceFetcher(clients)
# Written, not bound (one fetcher per family): EcsScalingActivitiesScalingInfoFetcher(clients) can replace `ecs_api`
# in after_all_steps (it reads history; cooldown_checks then keeps only sqs, since it gives no running count), and CloudWatchMetricResourceFetcher(clients,
# "aws.ecs_service_metrics", "AWS/ECS", {"CPUUtilization": "cpu_pct", "MemoryUtilization": "mem_pct"},
# {"ClusterName": "cluster", "ServiceName": "service"}) can replace `container_insights` in after_all_steps.

HOSTS: dict[str, Host] = {
    "lambda": ...,  # unchanged
    "ecs": Host(
        platform="aws",
        fetchers=FetcherSchedule(
            during_step=[ecs_api, sqs],
            cooldown_checks=[sqs, ecs_api],  # requests -> queues -> workers
            after_step=[],
            after_all_steps=[traces, container_insights],  # read per step, at the end
            after_teardown=[cost],
        ),
    ),
}
```

- `sqs`, `traces` and `cost` are the same objects the `lambda` host uses. `FetcherSchedule.validate()` checks one host
  at a time, so sharing them is fine.
- `ecs_api` takes `fetchers.aws.ecs_api.poll_interval_s`, or `fetchers.default` (`config.py:71-75`).
- `registry.py`: the docstring `"""Built-in hosts by name. ecs comes with #915."""` becomes
  `"""Built-in hosts by name."""`. `_BUILTINS` stays `{**aws.HOSTS}`.
- `benchmark/README.md:8` loses the `ecs comes with #915` note.

### Consumer changes

- `results/graphs/step_graphs.py:19`: `TIER_ORDER = ["rest_service", "request_handler", "runner", "response_handler"]`.
  The comment stays.
- `config.py:26`: `max_cooldown_s: float = 1800`.
- Docs follow the change:
  - `benchmark/README.md`: `:59` reads "(1800 s)", and the table row `:168` reads `1800`;
  - `ak-bench.example.yaml:9` reads `# default 1800 (30 min)`.
- `ak-bench.example.yaml`: under `fetchers:`, add

  ```yaml
  aws.ecs_api:
    poll_interval_s: 1           # one DescribeServices call per read, far under ECS's 20 per second
  ```

  Under `host_settings:`, add `ecs: {}` with the comment `# no ecs keys of its own; max_cooldown_s can be set here, as for lambda`.
- `benchmark/README.md` also gets:
  - the `ecs` host;
  - the caller IAM additions `ecs:DescribeServices`, `ecs:DescribeTaskDefinition` (`deploy.sh`) and
    `application-autoscaling:DescribeScalingActivities`;
  - the line "ECS scale-in takes about 15–25 min";
  - `after_all_steps_wait_s ≥ 300` for ECS.
- `benchmark/app/README.md`: the ECS entry files and the `rest_service` extra.
- Dev skills:
  - `ak-dev-bench-new-host`: `ecs` is named as the second reference host, with its folder path;
  - `ak-dev-bench-new-fetcher`: `CloudWatchMetricResourceFetcher` sits beside `CloudWatchMetricScalingInfoFetcher` as
    the generic metric fetcher (`:22-23`, `:154`).
- `docs/specs/786-benchmark-system/design.md`: the R1, R5, R6, R7 and R9 answers, after the first run (D9).
- No changelog fragment for the `max_cooldown_s` default: `ak-bench` is not released yet (`changelog.d/912.added.md`
  is pending), so no user has the old default.
- `changelog.d/915.added.md`: "ak-bench: the `ecs` host benchmarks AK on ECS Fargate with SQS queue mode over
  WebSocket. It records worker counts from the ECS API and per-task CPU / memory from Container Insights."
- **Unchanged:** the rest of `run/`, `results/`, `fetchers/core/`, `load/`, every #914 fetcher, `ak-py/`, the
  `lambda` host's lists.

### Config changes

- **`AKConfig`:** none. The folder sets two existing keys through `AK_*` environment variables on both services:
  `AK_EXECUTION__QUEUES__TYPE=sqs` and `AK_SECRET__PROVIDER__TYPE=aws_ssm`. The module injects the queue URLs,
  `AK_EXECUTION__QUEUES__BATCH_SIZE`, `AK_EXECUTION__MODE`, `AK_SECRET__PREFIX` and the connection table name
  (`modules/rest-service/main.tf:29-60`). `app/config.yaml` is unchanged.
- **`ak-bench.yaml`:**
  - `step_run.max_cooldown_s` defaults to 1800, down from 2700. A file that sets it keeps its value;
  - `fetchers.aws.ecs_api` is a new accepted name, because it is now a fetcher name (`config.py:77-80`);
  - `host_settings.ecs` keys go to `deploy.sh` and are ignored there.
- **`benchmark/app/pyproject.toml`:** a new `rest_service` extra. The `agentkernel` pin stays 0.10.2 (DD3).

### Behavioural changes

1. **`HostRegistry.names()` returns `["lambda", "ecs"]`.** With no `--host` and no `hosts` in the config, `ak-bench
   run` deploys both. This is intended: ECS is the second built-in host. Like Lambda, it needs `--build-ak-local`
   for now (DD3).
2. **`step_run.max_cooldown_s` defaults to 1800 s instead of 2700 s,** for every host. This is intended and was
   decided 2026-12-13. On Lambda, the cool-down already ends when the queues are empty.
3. **Tier panels draw `rest_service` first.** No other deployment has that tier, so nothing else moves.
4. **The containerized module's ECS tasks carry their service's tags** for every module user. This is intended (DD4).
   Tags are free, and AWS applies them only to tasks started after the change.
5. **`destroy.sh` of the ECS folder takes about 5 minutes longer** than `terraform destroy` alone (DD6).

**Non-changes:**

- the `deployment.json`, `state.json` and CSV layouts;
- the script contract;
- the `BaseFetcher` and family signatures;
- every #914 fetcher;
- the `lambda` host's lists;
- `ak-py/`;
- every `ak-deployment/` file except the two `propagate_tags` lines.

## Implementation decisions

- **SD1: The deployment id is hashed in `terraform_env.sh` and passed as `TF_VAR_prefix`.**
  - Chosen: one Python line in `terraform_env.sh`. `destroy.sh` needs the same prefix for the Container Insights
    group name after the state is gone.
  - Rejected: `sha256()` in Terraform plus a second copy in bash. The two could drift, and `sha256sum` isn't on macOS.
- **SD2: `deployment.json` is the Terraform output plus the task definition fields, merged by `python3`.**
  - Chosen: `terraform output` writes everything Terraform knows. `deploy.sh` adds `task_family` and `logs`
    from `describe-task-definition` (DD7).
  - Rejected: reading the task definitions in Terraform (an `aws_ecs_service` data source for the task definition
    ARN, then `aws_ecs_task_definition`). It adds two data sources per tier to `main.tf`, and `describe-task-definition`
    returns the full container definitions, where the log group is, in one call.
  - Why the check: the module's container keys `log_configuration` / `health_check` are snake_case, and the
    `terraform-aws-modules/ecs` 6.10.0 container definitions read camelCase keys (`modules/service/variables.tf:517,548`).
    So the rest service logs to the module default `/aws/ecs/<prefix>-service/<prefix>-app`, not `/ecs/<prefix>`. Only
    the deployed task definition gives the true group.
- **SD3: A cloud-free test checks the prefix of `terraform_env.sh`.**
  - Chosen: `tests/deploy/test_ecs_terraform_env.py` sources the file with `bash` in a temporary folder and asserts
    `TF_VAR_prefix`. The prefix feeds every resource name and the destroy-time group name, so a wrong prefix leaks
    resources.
  - Rejected: no test, as for the Lambda scripts. The Lambda folder has no derived value.
- **SD4: `aws.ecs_api` stamps samples with `end`, not `datetime.now()`.**
  - Chosen: `end`. The harness passes the time of the read there, as `sqs` uses it, and tests need no clock patch.
- **SD5: The folder takes no `TF_VAR_security_group_id`.**
  - Chosen: only `vpc_id` / `private_subnet_ids` can be overridden. The module has three security group inputs (ALB,
    rest service, runner), and an existing VPC is enough to stay under the VPC quota.
  - Rejected: three security group variables (no run needs them).
- **SD6: Container Insights rows are picked by their `Timestamp` field, and the search runs to `end + 300 s`.**
  - Chosen: `Timestamp` in `[start, end)`, checked in Python, puts each minute in exactly one step. Searching `@timestamp` 5 minutes past
    the end finds events written after their minute.
  - Rejected: searching to `now`, as `aws.lambda_insights` does. Container Insights writes within about a minute, and
    reading to `now` would scan every later step's events for each early step.
- **SD7: The image source is `dist_<entry>/app/` plus a `Dockerfile`, like the `openai-websocket-scalable` example's
  `data/`.**
  - Chosen: the build context holds only the app and the Dockerfile.
- **SD8: `CloudWatchMetricResourceFetcher` takes the dimension → resource-key map, not the dimension values.**
  - Chosen: the values (cluster, service) are known only from `deployment.json`, and a host is built at import time.

- **SD9: `aws.ecs_api` overrides `is_settled` to also require desired == running per tier.**
  - Chosen: the runner scales on `BacklogPerTask`, published once a minute (`modules/agent-runner/main.tf:566`), and
    the target-tracking alarm reads several late CloudWatch minutes. So it can raise desired 1-3 min after the queues
    are empty, and while Fargate starts the tasks (about 30-60 s) running still equals the start count. The override
    keeps the cool-down going until the late tasks start and scale back in. The same `DescribeServices` call gives
    `desiredCount`, so it costs nothing.
  - Rejected: the base check alone (the step could end early and the late tasks run into the next step). Changing
    `ScalingInfoFetcher.is_settled` for every fetcher (Lambda fetchers give no `desired`).

## Error handling

| Failure | Where it surfaces |
|---|---|
| Delay rule broken, or `OPENAI_API_KEY` missing for a real-agent run | `terraform apply` fails at plan with the validation message, and nothing is created |
| `--build-ak-local` not given | `deploy.sh` exits 1 with the guard's message before anything is built or created (DD3) |
| Packaging fails, or there is no Docker daemon | `deploy.sh` exits non-zero; `destroy.sh` destroys what the state holds |
| A task definition with zero or two `awslogs` containers | `deploy.sh` exits 1 naming the family; the harness runs `destroy.sh` |
| `describe-services` / `describe-task-definition` refused (IAM) | `deploy.sh` exits non-zero (`set -e`); the harness runs `destroy.sh` |
| `aws logs delete-log-group` fails other than "not found" | `destroy.sh` exits 1 after `terraform destroy` succeeded; the harness logs "resources may be left running"; the log is deleted by hand |
| A service missing from `DescribeServices`, or not `ACTIVE` there | `RuntimeError` naming the tier → `FetcherInvoker` logs it; the cool-down check counts it as not settled |
| Container Insights log group missing | `ResourceNotFoundException` → `ERROR` in the run log, the columns stay empty, and the run carries on (D7) |
| Container Insights off | no rows → empty columns, and the read's progress line shows 0 samples |
| An unparseable scaling activity description, or a `Failed` activity | no sample, one entry in `ScalingInfo.errors`, which the harness logs as an error |
| A `GetMetricData` `Forbidden` / `InternalError` | `RuntimeError` from `MetricData` (#914) |
| `aws.ecs_api`'s starting read fails (before the load) | the harness keeps no starting value, so the check isn't met and the step ends at `max_cooldown_s` with `cooldown_max_reached = true` (`run/step_end_check.py:31-37`, unchanged). R9 looks for it |
| ECS API throttling | a `ClientError` is raised and logged. The cool-down poll counts the failed read as not settled and polls again (R9 checks for it) |

**Concurrency:** the `during_step` poll of `aws.ecs_api` and the cool-down's read can run at the same time. Every
fetcher keeps per-call state in locals, and `AwsClients.get` holds a lock.

**Per-operation cost:**

- `aws.ecs_api`: one `DescribeServices` call per read, every `poll_interval_s` during the load and each 10 s
  cool-down poll. It is free.
- `aws.ecs_container_insights`: one Logs Insights query per step at after-all-steps. It scans the performance group
  over the step plus 5 minutes, and is billed per GB scanned.
- `destroy.sh`: 300 s of waiting.

## Testing

All tests are cloud-free. Run them with `cd benchmark && uv run pytest -q`, and lint with
`uv run ruff check . && uv run ruff format --check .`. They use #914's `offline_client` / `FakeClients`
(`tests/mocks/aws.py`) and `botocore.stub.Stubber`. Logs Insights responses are stubbed as `Complete` on the first
`get_query_results`, as in the Lambda Insights tests, so no poll waits.

| File | Asserts |
|---|---|
| `tests/fetchers/aws/scaling/test_aws_scaling_ecs_api.py` | both tiers in one `describe_services` call (`expected_params`: one cluster, both services sorted); `desired` / `running` samples per tier at `end`; `count_types`; a `failures` entry raises naming the service and tier; a `DRAINING` or `INACTIVE` service raises naming its status; a service not returned raises; two clusters → two calls; 11 services in one cluster → `ValueError`; empty `resources` → no call; `is_settled` true once every tier's latest running equals its start count and its desired, false (for `rest_service` and for `runner`) while one differs from its start count, while desired is above running (late scale-out: running at the start count too early) and while desired is below running (scaling in); `fetch_and_store` writes `scaling-samples.aws.ecs_api.csv` |
| `tests/fetchers/aws/resources/test_aws_resources_ecs_container_insights.py` | the query string and the log group from the cluster (`expected_params`); a row with `Timestamp` before `start` or at `end` skipped; the search ends at `end + 300 s`; `cpu_pct` = 128 / 256 × 100 = 50, `mem_pct` maths; `mem_mb` = 500 MiB → 524.288 MB; tier from `TaskDefinitionFamily`; a row of another family skipped; `worker` = `TaskId`; `ts` = `Timestamp` + 60 s; `CpuReserved` 0 → no `cpu_pct` sample; no rows → empty `ResourceUsage`; `ResourceNotFoundException` raises; `period_s == 60`; `fetch_and_store` writes `resource-usage.aws.ecs_container_insights.csv` |
| `tests/fetchers/aws/scaling/test_aws_scaling_ecs_scaling_activities.py` | "Setting desired count to 3." → one `desired` sample of 3 at `StartTime`; two pages read through `NextToken`; an activity before `start` or at `end` left out; an unparseable description → no sample and one error naming the activity; a `Failed` activity → no sample and one error, an `Unfulfilled` one keeps its sample; the error time is in UTC; both tiers' activities read (the rest service's too); a tier with no activity → no samples, no errors; `count_types == {"desired"}`; `ResourceId` = `service/<cluster>/<service>` |
| `tests/fetchers/aws/resources/test_aws_resources_cloudwatch_metric.py` | with the ECS setup: one `get_metric_data` call with 2 tiers × 2 metrics × 3 statistics; `Minimum` / `Average` / `Maximum` → `min` / `avg` / `max`; `CPUUtilization` → `cpu_pct`; `ts` = period start + 60 s; `worker` is `None`; minutes newer than `metric_delay_s` not requested (`EndTime` = `known_until`, clock patched with `_now`); a missing minute → no sample; `name == "aws.ecs_service_metrics"`; `metrics` holds the six pairs |
| `tests/deploy/test_ecs_terraform_env.py` | sourcing `terraform_env.sh` (with `AK_BENCH_OUTPUT` = `tmp_path`, `AK_BENCH_DEPLOYMENT_ID = "20261127T101500Z-ecs-websocket"`, `HOME` and `TF_PLUGIN_CACHE_DIR` under `tmp_path`, run with `cwd` = the folder) prints `TF_VAR_prefix` = `"akb-" + sha256(id)[:12]`, 16 characters, matching `^akb-[0-9a-f]{12}$`; two ids → two prefixes; `TF_DATA_DIR` under `$AK_BENCH_OUTPUT/ecs/` |

Changed tests:

- `tests/hosts/test_aws_hosts.py`:
  - add `ECS_LISTS` (`during_step: ["aws.ecs_api", "sqs"]`, `cooldown_checks: ["sqs", "aws.ecs_api"]`,
    `after_step: []`, `after_all_steps: ["aws.cloudwatch_logs", "aws.ecs_container_insights"]`,
    `after_teardown: ["aws.cost_explorer"]`);
  - `test_ecs_host_passes_validate`;
  - `test_ecs_lists_match_the_design`, which also checks `settle_window_s == 60` on the cool-down `sqs`;
  - `test_no_two_fetcher_objects_share_a_name` is parametrized over `lambda` and `ecs`;
  - the import test also does `HostRegistry.get('ecs')`.
- `tests/test_registries.py`:
  - `test_unknown_host_lists_builtins`: looks up `'gke'` and expects `built-ins: lambda, ecs, mock`;
  - `test_unknown_host_with_no_builtins`: looks up `'gke'`;
  - `test_get_returns_the_host`: `names() == ["lambda", "ecs", "mock"]`.
- `tests/test_config.py`: `test_example_fetcher_keys_fit_the_lambda_host` becomes
  `test_example_fetcher_keys_fit_the_builtin_hosts`, checking the example's `fetchers` keys against every built-in
  host's fetchers, as `deploy` does (`run/commands.py:110`), since the example now names `aws.ecs_api`.
- `tests/test_config.py:136-137`: `ecs` sets no `max_cooldown_s` there (`:133`), so `max_cooldown_for("ecs")` and
  `max_cooldown_for("unknown")` both expect `1800`.
- `tests/results/test_plots.py:196-200`: add `rest_service` to the tiered deployment. The expected order becomes
  `["rest_service", "request_handler", "runner", "response_handler", "api"]`.

**Not tested in CI:** `deploy.sh`, `destroy.sh` and the Terraform (they need the cloud). Before the first real run,
these are checked by hand:

- `terraform validate`;
- `bash -n deploy.sh destroy.sh`;
- the two entry files imported from a built image folder.

The first real run (D9) covers the rest.

## Done map

| Done item | Proved by |
|---|---|
| D1 | by hand: `ak-bench deploy --host ecs --mode websocket --build-ak-local` writes `deployment.json` with `endpoint`, both tiers' `cluster` / `service` / `task_family`, both queues, both `logs`, `settings`; `run-metadata.json` holds `tiers` / `transport`; `ak-bench finish` ends with `destroy.sh` exit 0 |
| D2 | by hand after deploy: `aws resourcegroupstaggingapi get-resources --tag-filters Key=ak-bench-run-id,Values=<id>` lists the services, queues, ALB / NLB, VPC Link and ECR repositories; `aws ecs describe-tasks --include TAGS` shows the tag on a running task of each service |
| D3 | by hand: `aws ecs describe-task-definition` of both families has no `AK_BENCH_AUTH_SECRET` in `environment`; `aws ssm get-parameter --name /ak/<prefix>/ak_bench_auth_secret` exists; a step's requests complete (`per-request.csv` has no auth errors) |
| D4 | `outputs.tf` `settings.tiers.runner.autoscaling` and `min_workers = 1`, recorded in `run-metadata.json`; by hand: `aws application-autoscaling describe-scalable-targets --service-namespace ecs` lists the runner with min 1 / max 10 |
| D5 | by hand: `step` steady and burst, `after-all-steps`, `plot`; per step the CSVs `queue-depth.sqs.csv`, `stage-timestamps.aws.cloudwatch_logs.csv`, `scaling-samples.aws.ecs_api.csv` (desired and running per tier), `resource-usage.aws.ecs_container_insights.csv` exist and are non-empty; the cloud-free tests of each fetcher |
| D6 | `test_ecs_lists_match_the_design` (`cooldown_checks == ["sqs", "aws.ecs_api"]`, `settle_window_s == 60`); `test_aws_scaling_ecs_api.py` `is_settled` cases (start count, and desired equals running); by hand: the run log's cool-down lines name both checks |
| D7 | `test_aws_resources_ecs_container_insights.py` (no rows → empty; `ResourceNotFoundException` raises); `tests/run/test_step_runner.py:122` (a raising fetcher is logged as `fetcher <name> in <list> failed` and the step goes on) |
| D8 | the five new test files and the changed `test_aws_hosts.py` / `test_registries.py` |
| D9 | the first real run; the R1, R5, R6, R7 and R9 answers written in #786 `design.md`, "Check on the first runs" |
| D10 | by hand: `ak-bench post-run` about a day after `finish` writes `cost.aws.cost_explorer.csv`, with an `Amazon Elastic Container Service` row |
| Standard items | `uv run pytest -q` and `make lint-check-all` pass; the docs, dev skills and changelog fragments above; the example (`ak-bench.example.yaml`); migration note: none (`ak-bench` is unreleased, so the `max_cooldown_s` default change needs none). No bundled skill covers ak-bench, so none changes |
