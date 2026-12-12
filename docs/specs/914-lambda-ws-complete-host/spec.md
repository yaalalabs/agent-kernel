# #914: AWS Lambda benchmark host (`lambda`, WebSocket complete) — Implementation Spec

How the approved [design.md](design.md) is built: the deployment folder
`benchmark/app/deploy/aws/lambda/async-complete/`, the shared AWS code under `benchmark/ak_bench/fetchers/aws/`, the
`lambda` host bundle in `benchmark/ak_bench/hosts/aws.py` (with the billed cost from Cost Explorer in its
`after_teardown` list), progress logging, and the harness and ak-py changes the first runs needed (design: "Harness
and ak-py changes made here"). The other shared harness changes found while building it moved to #912
(design: "Harness changes moved to #912"). The design is the requirements source; this document says how each requirement is met. Everything plugs in
through the existing seams: the deployment folder script contract (`benchmark/app/deploy/README.md`), the five
`BaseFetcher` families (`benchmark/ak_bench/fetchers/core/`) and `HostRegistry`
(`benchmark/ak_bench/hosts/registry.py:10`). No `ak-deployment/` file changes; in `ak-py/` only the
`RESPONSE_DELIVERED` trace moves after the WebSocket send (and its tests).

Dev skills this follows: `ak-dev-bench-new-host`, `ak-dev-bench-new-fetcher`, `ak-dev-bench-architecture`.
File layout follows `Scratches/25.Benchmarking-Design/implementation/code-layout.md` ("aws/").

## Design

### Layout of new and changed files

```
benchmark/
├── pyproject.toml                         # + boto3 dependency
├── ak-bench.example.yaml                  # - fetchers.aws.ecs_api
├── README.md                              # lambda host, caller IAM (incl. ce:GetCostAndUsage), cost tag
├── ak_bench/
│   ├── cli.py                             # console handler for the ak_bench logger (progress logging)
│   ├── run/                               # progress lines: commands.py, step_runner.py, step_end_check.py,
│   │                                      # state.py, fetcher_invoker.py
│   ├── hosts/
│   │   ├── aws.py                         # NEW: HOSTS = {"lambda": ...}
│   │   └── registry.py                    # _BUILTINS = {**aws.HOSTS}
│   ├── load/generator.py                  # summary() / sent_count() for the progress lines
│   ├── load/schedule.py                   # steady: a gap before the first send too; plans(clients)
│   ├── results/graphs/step_graphs.py      # TIER_ORDER; holds_value series drawn as steps
│   └── fetchers/
│       ├── core/base.py, core/scaling.py  # BaseFetcher.errors() / holds_value, ScalingInfo.errors
│       ├── common/open_spans.py           # OpenSpans: a count of open (start, end) spans, any platform (2026-12-09)
│       └── aws/                           # NEW (each folder has an empty __init__.py)
│       ├── common/
│       │   ├── session.py                 # AwsClients
│       │   ├── cloudwatch_logs.py         # LogsInsights, LogsInsightsLimitError
│       │   ├── cloudwatch_metrics.py      # MetricData
│       │   └── periods.py                 # DelayedPeriods
│       ├── queue_depth/sqs.py             # SqsQueueDepthFetcher
│       ├── trace/cloudwatch_logs.py       # CloudWatchLogsTraceFetcher
│       ├── scaling/
│       │   ├── cloudwatch_metric.py       # CloudWatchMetricScalingInfoFetcher (not bound since 2026-12-09)
│       │   ├── lambda_invocations.py      # LambdaInvocationsScalingInfoFetcher (START / END / REPORT / INIT_REPORT lines, bound 2026-12-09)
│       │   └── lambda_log_streams.py      # LambdaLogStreamsScalingInfoFetcher (not bound)
│       ├── cost/cost_explorer.py          # CostExplorerCostFetcher
│       └── resources/
│           ├── memory_bins.py             # MemoryBinsResourceFetcher (shared base of the two below)
│           ├── lambda_report_memory.py    # LambdaReportMemoryResourceFetcher (not bound)
│           └── lambda_insights.py         # LambdaInsightsResourceFetcher
├── app/
│   ├── README.md                          # mock delays reach every component that imports agent
│   └── deploy/
│       ├── README.md                      # lambda folder named; mock delay wording
│       └── aws/lambda/
│           ├── modules/lambda_insights/   # NEW, shared by every Lambda folder
│           │   └── main.tf                # region -> Lambda Insights layer ARN; output layer_arn
│           └── async-complete/            # NEW
│               ├── README.md
│               ├── providers.tf  variables.tf  main.tf  outputs.tf  .terraform.lock.hcl
│               ├── deploy.sh  destroy.sh  Dockerfile    # Dockerfile: the agent runner's image
│               ├── terraform_env.sh           # TF_VAR_* from the AK_BENCH_* inputs, sourced by both scripts
│               └── request_handler.py  agent_runner.py  response_handler.py  ws_connection_handler.py
└── tests/
    ├── fetchers/aws/...                   # one test file per fetcher / helper (see Testing),
    │                                      # incl. cost/test_aws_cost_cost_explorer.py
    ├── hosts/test_aws_hosts.py            # NEW
    ├── load/test_load_generator.py        # summary() counts
    ├── run/                               # progress lines (test_step_runner, test_step_end_check, test_commands)
    ├── test_config.py                     # one console handler however often the CLI runs
    └── test_registries.py                 # lambda is now a built-in
ak-py/
├── src/agentkernel/pipeline/response_handler.py                   # RESPONSE_DELIVERED after the WebSocket send
├── src/agentkernel/deployment/aws/serverless/akresponsehandler.py # the same on Lambda
└── tests/test_serverless_trace_stages.py, tests/test_pipeline_response_handler.py  # the order against the send
```

`terraform_env.sh` and `../modules/lambda_insights/main.tf` are the files the design's file list doesn't name: the first keeps the
Terraform inputs of `deploy.sh` and `destroy.sh` the same, the second holds the layer map once for every Lambda
deployment folder (decided 2026-12-01). No pre-Terraform check
script (decided 2026-11-29): a bad input fails in Terraform or AWS, and `destroy.sh` cleans up.

### Deployment folder `benchmark/app/deploy/aws/lambda/async-complete/`

#### Working files

All per-deployment files live under `W = $AK_BENCH_OUTPUT/lambda/` (`AK_BENCH_OUTPUT` is the deployment's results
directory, `results/<run-id>/aws/lambda/async/complete/`, `benchmark/ak_bench/run/commands.py:115,144`):

| Path | What | Written by | Removed by |
|---|---|---|---|
| `W/dist_<entry>/`, `W/dist_<entry>.zip` | one package per function: the folder `dist_agent_runner/` (built into the image), `dist_<entry>.zip` for `request_handler`, `response_handler`, `ws_connection_handler` | `deploy.sh` | `destroy.sh` on success |
| `W/terraform/` | `TF_DATA_DIR` (backend config, modules) | `terraform init` | `destroy.sh` on success |

- `TF_PLUGIN_CACHE_DIR` defaults to `$HOME/.terraform.d/plugin-cache` when the caller hasn't set it; both scripts
  `mkdir -p` it.
- `.terraform.lock.hcl` is **committed in the folder** (generated once with `terraform providers lock -platform=linux_amd64
  -platform=darwin_arm64 -platform=darwin_amd64`). Terraform writes the lock file next to the configuration, not into
  `TF_DATA_DIR`; with it committed and matching, `init` only reads it, so two deployments running `init` at once don't
  both write the same file in the folder.

#### Inputs (`terraform_env.sh`)

Sourced by both scripts. The harness passes `destroy.sh` the same `AK_BENCH_*` values `deploy.sh` got
(`state.json`), so Terraform gets the same inputs on both:

| Terraform variable | From |
|---|---|
| `deployment_id` | `TF_VAR_deployment_id` = `AK_BENCH_DEPLOYMENT_ID` |
| `dist_dir` | `TF_VAR_dist_dir` = `$W` (`package_path` is `<dist_dir>/dist_<entry>.zip`, or the folder `<dist_dir>/dist_agent_runner` for the image) |
| `host_settings` (string) | `TF_VAR_host_settings` = `AK_BENCH_HOST_SETTINGS` (JSON; Terraform reads `lambda_insights`, default `true`) |
| `mock_min_delay_s` / `mock_max_delay_s` (strings, default `null`) | `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S`, exported only when set |
| `region` | the folder's committed `terraform.tfvars` (`us-east-2`), loaded by Terraform on deploy and destroy alike |
| `auth_secret`, `openai_api_key` | `TF_VAR_*`, set by each script (destroy: placeholders) |

It also sets `TF_DATA_DIR` / `TF_PLUGIN_CACHE_DIR` and defines `tf_init` (the `terraform init` with the per-deployment
state key).

**Where a bad input fails** (no pre-Terraform check script, decided 2026-11-29):

- `batch_size × max delay ≥ 60 s`: `mock_max_delay_s` validation, at plan;
- real agent without `OPENAI_API_KEY`: `openai_api_key` validation, at plan;
- Lambda Insights on in a region not in the `lambda_insights` module's map: `deploy.sh`, before Terraform (it needs the
  ARN to put the layer in the runner's image), naming the region and `host_settings.lambda.lambda_insights: false`; the
  module's `layer_arn` precondition still refuses it at plan;
- a deployment id too long for the IAM role names (over 45 characters, only with a long `--run-id`): AWS refuses the
  name; `destroy.sh` removes what was created;
- an unknown `host_settings.lambda` key: ignored (a typo is the caller's mistake).

The ARN map (`modules/lambda_insights/main.tf`) is copied from AWS's x86-64 table
(<https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Lambda-Insights-extension-versionsx86-64.html>) for
version 1.0.776.0 on 2026-11-29; the version and the date are in a comment above the map.

#### `deploy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`. Runs with the folder as working directory (`run/deployment_folder.py:64`).

Same shape as the examples' `deploy.sh` (`examples/aws-serverless/openai/deploy/deploy.sh`): one
`create_deployment_package` per function, each building a `dist_*` package, then `terraform init` and `terraform apply`.

1. `source ./terraform_env.sh`; `LAMBDA_TARGET=(--python-platform x86_64-manylinux_2_34 --python-version 3.12)`, so
   uv picks wheels for the Lambda runtime, not the machine running the script (no `--only-binary`, like the
   serverless examples, decided 2026-11-29).
2. With Lambda Insights on: the layer ARN for the region from `../modules/lambda_insights/main.tf` (none → exit
   naming the region and the setting), `aws lambda get-layer-version-by-arn` for its download URL, and the layer zip
   to `$W/insights_layer.zip`: the image gets the same pinned version the zips get as a layer.
3. `create_deployment_package <entry> [image]` for `request_handler`, `agent_runner` (`image`), `response_handler`,
   `ws_connection_handler`; each, from `benchmark/app/` (`pushd ../../../..`):
   - `rm -rf` and `mkdir -p "$W/dist_<entry>"`;
   - `uv export --extra <entry> --no-hashes --no-dev --no-emit-package agentkernel > "$W/requirements.txt"`, plus
     the `agentkernel==<version>` line: the app's pin, or with `AK_BENCH_BUILD_AK_LOCAL=true` the version of the
     wheel just built from `ak-py/` (`uv build`);
   - `uv pip install -r "$W/requirements.txt" --target="$W/dist_<entry>" "${LAMBDA_TARGET[@]}"` (with the local
     build also `--find-links ../../ak-py/dist` and a reinstall of `agentkernel`, then a `diff -rq` against
     `ak-py/src/agentkernel` so nothing but the working tree is deployed);
   - copy `identity.py config.yaml` and `deploy/aws/lambda/async-complete/<entry>.py` into the dist, and
     `agent.py mock_agent.py` for `agent_runner` only;
   - `image`: copy the `Dockerfile` in and unzip the layer into `insights_layer/` (left empty when Lambda Insights is
     off); print the folder's size. Else: zip it to `$W/dist_<entry>.zip` and print the zipped and unzipped size.
   Then `rm -f "$W/requirements.txt" "$W/insights_layer.zip"`.
4. `export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET" TF_VAR_openai_api_key="${OPENAI_API_KEY:-}"` (stored only
   for the real agent).
5. `tf_init`; `terraform apply -input=false -auto-approve` (the module builds the runner's image for `linux/amd64`
   and pushes it to the deployment's ECR repository).
6. `terraform output -json deployment > "$AK_BENCH_OUTPUT/deployment.json"`.

The `Dockerfile` (two stages, `public.ecr.aws/lambda/python:3.12`): the first moves `insights_layer/` out of the
package, the second copies it to `/opt` (where a layer would land) and the package to `${LAMBDA_TASK_ROOT}`;
`CMD ["agent_runner.handler"]`.

The secrets are only ever in `TF_VAR_*` of the Terraform process, never in a file the folder writes.

#### `destroy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`.

1. `source ./terraform_env.sh` (the same data dir and `TF_VAR_*` inputs as deploy).
2. (No early exit: a deploy that stopped before Terraform left an empty state, whose destroy is a no-op.)
3. `TF_VAR_auth_secret="${AK_BENCH_AUTH_SECRET:-destroy-placeholder}"` (empty after a finished teardown,
   `run/commands.py:75`); `TF_VAR_openai_api_key="${OPENAI_API_KEY:-destroy-placeholder}"` (only read with
   the real agent). Destroy never writes either value anywhere.
4. Each missing `W/dist_<entry>.zip` → an empty placeholder, and `W/dist_agent_runner/` is created (the module
   hashes the package at plan time; destroy needs it to exist only).
5. `tf_init` (same key), then `terraform destroy -input=false -auto-approve`. An empty state (deploy stopped before apply) is a no-op.
6. On success: `rm -rf "$W"/dist_* "$W/terraform"`.

Never reads `deployment.json`.

#### Terraform

`providers.tf`:

```hcl
terraform {
  required_version = ">= 1.11.0"                                    # use_lockfile is GA from 1.11
  required_providers {
    aws    = { source = "hashicorp/aws", version = "6.70.0" }        # same pin as the module, main.tf:2-13
    docker = { source = "kreuzwerker/docker", version = "3.6.2" }
  }
  backend "s3" {                                                     # same as examples/aws-serverless/openai/deploy/backend.tf
    bucket       = "agent-kernel-terraform-state-bucket-dev"
    region       = "ap-southeast-2"
    use_lockfile = true
    encrypt      = true
    # key from `terraform init -backend-config=key=...`
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { "ak-bench-run-id" = var.deployment_id } }
}

data "aws_ecr_authorization_token" "token" {}

provider "docker" {                 # builds the agent runner's image and pushes it to ECR, like e2e/app/deploy/providers.tf
  registry_auth {
    address  = format("%v.dkr.ecr.%v.amazonaws.com", data.aws_caller_identity.current.account_id, var.region)
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}
```

`variables.tf`: `deployment_id`, `region` (`terraform.tfvars`), `dist_dir`, `host_settings` (strings); `mock_min_delay_s` /
`mock_max_delay_s` (strings, default `null`; `mock_max_delay_s` has the `× 10 < 60` validation); `auth_secret`
(`sensitive`); `openai_api_key` (`sensitive`, default `null`, with a validation that it is non-empty when
`mock_max_delay_s` is null).

`main.tf`:

```hcl
data "aws_caller_identity" "current" {}

locals {
  # Every value set explicitly, so a change of AK's defaults doesn't change the benchmark (design: Functions).
  # image = true: package_type "Image", package_path the folder dist_<entry>, no layers (the image has the layer in /opt)
  tiers = {
    request_handler  = { name = "req",    entry = "request_handler",  timeout = 45, memory = 128, image = false }
    runner           = { name = "runner", entry = "agent_runner",     timeout = 60, memory = 512, image = true }
    response_handler = { name = "resp",   entry = "response_handler", timeout = 45, memory = 256, image = false }
  }
  wsconn        = { name = "wsconn", entry = "ws_connection_handler", timeout = 30, memory = 256 }
  batch_size    = 10
  visibility    = { input = 360, output = 300 }
  retention_s   = 300
  mock            = var.mock_max_delay_s != null
  lambda_insights = try(jsondecode(var.host_settings).lambda_insights, true)
  insights_layer  = module.insights.layer_arn   # module "insights" { source = "../modules/lambda_insights", region, enabled = local.lambda_insights }
  layers          = local.insights_layer == null ? [] : [local.insights_layer]
  env = merge(
    { AK_EXECUTION__QUEUES__TYPE = "sqs", AK_SECRET__PROVIDER__TYPE = "aws_ssm" },
    local.mock ? {
      AK_BENCH_MOCK_AGENT_MIN_DELAY_S = var.mock_min_delay_s
      AK_BENCH_MOCK_AGENT_MAX_DELAY_S = var.mock_max_delay_s
    } : {},
  )
}

module "ak" {
  source  = "yaalalabs/ak-serverless/aws"
  version = "0.10.2"

  region         = var.region
  prefix         = var.deployment_id
  queue_mode     = true
  execution_mode = "async"
  message_type   = "complete"
  ssm_enabled    = true
  create_redis_cluster         = false
  create_valkey_cluster        = false
  create_dynamodb_memory_table = false
  enable_api_gateway_logs      = false

  request_handler  = { function_name = "req",    handler_path = "request_handler.handler",  timeout = 45, memory_size = 128,
                       package_path = "${var.dist_dir}/dist_request_handler.zip", package_type = "LocalZip", layers = local.layers, environment_variables = local.env }
  agent_runner     = { function_name = "runner", handler_path = "agent_runner.handler",     timeout = 60, memory_size = 512,
                       package_path = "${var.dist_dir}/dist_agent_runner", package_type = "Image", layers = [], ... }
  response_handler = { function_name = "resp",   handler_path = "response_handler.handler", timeout = 45, memory_size = 256, ... }
  ws_connection_handler = { function_name = "wsconn", handler_path = "ws_connection_handler.handler", timeout = 30, memory_size = 256,
                            package_path = "${var.dist_dir}/dist_ws_connection_handler.zip", layers = local.layers,
                            environment_variables = merge(local.env, { AK_SECRET__PREFIX = var.deployment_id }) }

  queue_config = {
    input_queue_visibility_timeout         = 360
    output_queue_visibility_timeout        = 300
    input_queue_message_retention_seconds  = 300
    output_queue_message_retention_seconds = 300
    batch_size                             = 10
    maximum_batching_window_in_seconds     = 0
    fifo_queue                             = true     # AK default, set explicitly
    input_queue_create_dlq                 = false    # AK default, set explicitly
    output_queue_create_dlq                = false
  }
}
```

(The sketch abbreviates repeated attributes with `...`; the file sets every attribute on every function, and the
numbers come from `local.tiers` / `local.wsconn`, not literals, so `deployment.json` and the deployed values can't
drift.)

The secrets and the connection handler's read grant, in `main.tf`:

```hcl
resource "aws_ssm_parameter" "auth_secret" {
  name  = "/ak/${var.deployment_id}/ak_bench_auth_secret"   # aws_ssm.py:75 lowercases the key AK_BENCH_AUTH_SECRET
  type  = "SecureString"
  value = var.auth_secret
}

resource "aws_ssm_parameter" "openai_api_key" {
  count = local.mock ? 0 : 1
  name  = "/ak/${var.deployment_id}/openai_api_key"
  type  = "SecureString"
  value = var.openai_api_key
}

resource "aws_iam_role_policy" "wsconn_ssm" {
  name = "${var.deployment_id}-wsconn-ssm"
  role = module.ak.ws_connection_handler_lambda_role_name
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Sid = "ReadAKSecrets", Effect = "Allow", Action = ["ssm:GetParameter"],
    Resource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/ak/${var.deployment_id}/*"
  }] })
}
```

The grant copies the module's own SSM statement (`modules/agent-runner/main.tf:251-254`), so the connection handler
reads exactly what the other three read; SecureStrings use the default `aws/ssm` key, as the module's grant assumes.

`outputs.tf` holds one output, the whole `deployment.json`:

```hcl
locals {
  tier_settings        = { for tier, t in local.tiers : tier => { worker_size_mb = t.memory, timeout_s = t.timeout, min_workers = 0, max_workers = null } }
  event_source_mapping = { event_source_mapping = { mode = "default", max_concurrency = null } }
}

output "deployment" {
  value = {
    endpoint  = "${module.ak.websocket_api_endpoint_url}/${module.ak.websocket_api_stage_name}"
    resources = {
      request_handler  = { function = module.ak.request_handler_lambda_function_name }
      runner           = { function = module.ak.agent_runner_lambda_function_name }
      response_handler = { function = module.ak.response_handler_lambda_function_name }
    }
    queues = { input = { url = module.ak.input_queue_url }, output = { url = module.ak.output_queue_url } }
    logs = {
      request_handler  = "/aws/lambda/${module.ak.request_handler_lambda_function_name}"
      runner           = "/aws/lambda/${module.ak.agent_runner_lambda_function_name}"
      response_handler = "/aws/lambda/${module.ak.response_handler_lambda_function_name}"
    }
    settings = {
      region = var.region
      tiers = {   # an object literal: a `for` would build a map, whose values must share one type
        request_handler  = local.tier_settings.request_handler
        runner           = merge(local.tier_settings.runner, local.event_source_mapping)
        response_handler = merge(local.tier_settings.response_handler, local.event_source_mapping)
      }
      transport = { type = "sqs", fifo = true, batch_size = 10, batching_window_s = 0,
                    visibility_timeout_s = { input = 360, output = 300 }, retention_s = 300 }
      session_store  = { type = "in_memory" }
      resource_usage = { lambda_insights = local.insights_layer != null, lambda_insights_layer = local.insights_layer }
      front_door     = { type = "api_gateway_websocket" }
      network        = { vpc_id = var.vpc_id, private_subnet_ids = var.private_subnet_ids, security_group_id = var.security_group_id }
    }
  }
}
```

- `logs` values are the log groups the module creates per function: `terraform-aws-modules/lambda` with
  `use_existing_cloudwatch_log_group = false` (`modules/agent-runner/main.tf:320`, same in the other modules) creates
  `/aws/lambda/<function name>`, removed by `terraform destroy`.
- Log format: no setting needed for `aws.cloudwatch_logs`. AK's trace lines come from the `ak` logger, which doesn't
  propagate to the root logger and writes through its own stderr `StreamHandler`. Lambda wraps only the root logger's
  records in JSON and captures other output as plain text in both formats
  ([Lambda Python logging](https://docs.aws.amazon.com/lambda/latest/dg/python-logging.html)), so `@message` is the
  line as AK wrote it. AWS documents this for `print()`; the acceptance run's trace columns confirm it for the handler.
- The output carries no secret, so `terraform output -json deployment` prints it without `-raw` tricks or a
  sensitivity override.

#### Entry files

Four files, each importing its handler from `agentkernel.aws`. Only `agent_runner.py` does `import agent` first, so
the agent is registered before AK's entry point loads; the other three never run the agent:

```python
# agent_runner.py
import agent  # noqa: F401  registers the benchmark agent (mock or real) before AK's handler runs
from agentkernel.aws import ServerlessAgentRunner

handler = ServerlessAgentRunner.handle
```

| File | Handler |
|---|---|
| `request_handler.py` | `Lambda.handler` |
| `agent_runner.py` | `ServerlessAgentRunner.handle` |
| `response_handler.py` | `ResponseHandler.handle` |
| `ws_connection_handler.py` | `WebsocketConnectionHandler.handler` |

All four are exported by `agentkernel.aws` (as in `examples/aws-serverless/websocket-openai/lambda_ws_connection_handler.py`).

#### Folder `README.md`

Prerequisites: Terraform ≥ 1.11, `uv`, `zip`, `unzip`, `curl`, `python3`, the AWS CLI, a running Docker daemon (the
runner's image, at deploy and destroy); AWS credentials with rights to deploy the module and to read/write the
state bucket `agent-kernel-terraform-state-bucket-dev` (ap-southeast-2); the region in `terraform.tfvars`;
`OPENAI_API_KEY` in the shell for a real-agent run. What the folder sets (the AK env vars, function sizes, queue
settings), the `host_settings.lambda.lambda_insights` key, the `batch_size × max delay` rule, how to run a benchmark
(each stage by hand, the teardown check by the `ak-bench-run-id` tag, and `ak-bench run`), and what's **left after teardown**: the account-wide `/aws/lambda-insights` log group (created by the
extension, shared, untagged).

Billed cost (added with `aws.cost_explorer`):

- Prerequisites: `ak-bench-run-id` activated once as a cost allocation tag in the billing / management account
  (Billing console → Cost allocation tags; without it Cost Explorer's tag filter returns nothing, and costs show only
  from activation on); `ce:GetCostAndUsage` for the harness caller.
- "Running a benchmark": the by-hand commands in #912's stage order (`step`s → `after-all-steps`, which reads
  every step's cloud data → `plot` → `finish`, `destroy.sh` only → `post-run`); the `post-run` line is
  `# about a day after finish: billed cost (cost.<fetcher>.csv + its graph only)`; a sentence says it can be run again (a later
  run picks up late charges), that the cost covers the whole deployment, never one step, and that post-run draws only
  the cost-by-service graph. A paragraph says when the cloud data is read (only SQS during a step; the other three fetchers per step in
  `after-all-steps`, after `after_all_steps_wait_s`), that `plot` warns until then, and that `after-all-steps` must run
  before `finish`, since `terraform destroy` deletes the functions' log groups. The `run` paragraph says it waits
  `after_all_steps_wait_s` once after the last step and that a
  failed step, after-all-steps or plot leaves the deployment up and prints the `finish` command.
- No `cost.<fetcher>.csv` after `post-run`: check the tag activation, wait for Cost Explorer (up to a day or more), and run
  `post-run` again.
- "Left after teardown": the `/aws/lambda-insights` log group's charges aren't in `cost.<fetcher>.csv` (untagged, shared).

`benchmark/README.md` (with the caller IAM list the design adds there): `ce:GetCostAndUsage` and the cost allocation
tag prerequisite.

### Slot maths (`TimeGrid`, from #912)

`TimeGrid` (`ak_bench/time_grid.py`, with `EPOCH`) and the `load` label of the window holding the first send are in
#912 (#912 spec, Per-time-window CSV). `DelayedPeriods` and `LogsInsights._split_points` use `TimeGrid(EPOCH, ...)`
for their period grids, so a time on a slot edge is never put in the slot before it.

### Shared AWS code (`fetchers/aws/common/`)

Four helpers, none a contract. All take explicit parameters; none reads `ak-bench.yaml`.

#### `AwsClients` (`common/session.py`)

```python
class AwsClients:
    """boto3 clients per (service, region), made on first use; credentials from the default chain."""

    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], BaseClient] = {}
        self._lock = threading.Lock()

    def get(self, service: str, region: str) -> BaseClient:
        with self._lock:                                   # boto3 clients are thread-safe, sessions are not
            key = (service, region)
            if key not in self._clients:
                self._clients[key] = boto3.session.Session().client(service, region_name=region)
            return self._clients[key]
```

One instance, built in `hosts/aws.py` and passed to every AWS fetcher. No client at construction, so importing
`hosts/aws.py` needs no region or credentials. Every fetcher reads the region as `deployment.settings["region"]`.

#### `LogsInsights` (`common/cloudwatch_logs.py`)

```python
class LogsInsightsLimitError(RuntimeError):
    """A range that can't be split further still hits the row limit."""

class LogsInsights:
    ROW_LIMIT = 10_000

    def __init__(self, client, poll_s: float = 1.0): ...
    def query(self, log_groups: list[str], query: str, start: datetime, end: datetime, align_s: int | None = None) -> list[dict[str, str]]: ...
```

- **One run** (`_run(start, end)`): `StartQuery(logGroupNames=log_groups, startTime=floor(start), endTime=ceil(end),
  queryString=f"filter toMillis(@timestamp) >= {ms(start)} and toMillis(@timestamp) < {ms(end)} | {query}",
  limit=ROW_LIMIT, queryLanguage="CWLI")`, then `GetQueryResults(queryId, maxItems=ROW_LIMIT)` every `poll_s` while
  `status` is `Scheduled` or `Running`. Once `Complete`, further pages are read with `nextToken` until a response has
  none, the page is empty (a token handed back at the end must not loop forever) or `ROW_LIMIT` rows are in (the range
  is split anyway); `recordsMatched` comes from the first complete response. `toMillis(@timestamp)` is AWS's documented form for
  comparing to epoch ms; `limit` makes a cut-off result exactly `ROW_LIMIT` rows; `maxItems` is only an upper bound per
  page, so the paging loop, not the page size, makes the row count complete; `CWLI` because the limit and paging apply
  to Logs Insights QL only.
  `Failed`, `Cancelled`, `Timeout` (and `Unknown`) raise `RuntimeError` naming the status and query id. Each row (`[{field, value}, ...]`) becomes `{field: value}`; `@ptr` is dropped.
- **Split:** a run that returns `ROW_LIMIT` rows or more is cut off. It is replaced by `n = max(2,
  ceil(statistics.recordsMatched / ROW_LIMIT))` sub-ranges; each sub-range is `query`-ed the same way (so it splits
  again if still at the limit). Results are concatenated in time order.
- **Split points:** `n − 1` equal-width points inside `(start, end)`, each floored to a multiple of `step` (epoch
  seconds, `TimeGrid(EPOCH, step)`), where `step = align_s or 1`, then clamped to the first / last multiple strictly inside `(start, end)` (a
  point that floors to `start` or before would otherwise be lost although a boundary lies inside); duplicates dropped.
  No multiple strictly inside (the range holds no `step` boundary) → `LogsInsightsLimitError` naming the log groups
  and range.
- **Half-open:** neighbouring sub-ranges share a boundary `b`; the first filters `@timestamp < b`, the next `>= b`, so
  no event is read twice although both `StartQuery` ranges include second `b`.
- `align_s` is the `bin()` size: a split on a bin boundary keeps each bin in one sub-query (Logs Insights bins of
  `Ns` start at multiples of N seconds since the epoch: checked on the first run with the `@timestamp` filter).
- `ms(t)` = `int(t.timestamp() * 1000)`.
- `LogsInsights.parse_time(value)` (static): a timestamp field of a result row (`@timestamp`, a `bin()` value),
  `"YYYY-MM-DD HH:MM:SS.mmm"` UTC → `datetime`; used by the three `bin()` fetchers.
- **`bin()` unit:** Logs Insights caps a `bin()` value at 60 for `s` and `m` (and 24 for `h`): `bin(300s)` runs as
  60 s ([functions](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax-operations-functions.html),
  checked 2026-11-29). So every `bin()` fetcher writes its bin in minutes (`bin(<s / 60>m)`) and refuses a size that
  isn't whole minutes from 60 to 3600 s; `bin(<N>s)` would silently give 1-minute bins for any N over 60.
- **Errors:** SDK errors propagate. The caller decides what (if anything) to catch.

#### `MetricData` (`common/cloudwatch_metrics.py`)

```python
@dataclass(frozen=True)
class MetricQuery:
    id: str                    # GetMetricData Id: [a-z][a-zA-Z0-9_]*
    namespace: str
    metric: str
    dimensions: dict[str, str]
    stat: str

class MetricData:
    def __init__(self, client): ...
    def get(self, queries: list[MetricQuery], start: datetime, end: datetime, period_s: int) -> dict[str, dict[datetime, float]]: ...
```

One `GetMetricData` call for all queries (≤ 500 per call, so a host's few tiers fit), following `NextToken`; keys
of the inner dict are the datapoint timestamps (period **start**, UTC). A query with no datapoints maps to `{}`.
`EndTime` is exclusive (botocore docs), so the read is `[start, end)`. A result with `StatusCode` `Forbidden` or
`InternalError` raises `RuntimeError` (it would otherwise read as missing datapoints, which the scaling fetcher turns
into zeros); `PartialData` just means another page follows.

#### `DelayedPeriods` (`common/periods.py`)

The window rules both delayed scaling fetchers share (design: "same missing-period and short-read rules"):

```python
class DelayedPeriods:
    def __init__(self, period_s: int, delay_s: float): ...
    def window(self, start: datetime, end: datetime, now: datetime) -> tuple[datetime, datetime]:
        """(read_start, known_until): known_until = floor(min(end, now - delay_s)); read_start = min(floor(start), known_until - period_s)."""
    def starts(self, read_start: datetime, known_until: datetime) -> list[datetime]:
        """Every period start in [read_start, known_until)."""
```

`floor` is to a multiple of `period_s` since the epoch (CloudWatch's and `bin()`'s period grid): both methods use
`TimeGrid(EPOCH, period_s)`. Because `read_start`
is always at least one period before `known_until`, every read returns at least one period per tier.

### Fetchers

All are stateless (constructor parameters only; no per-call state on `self`) and get `AwsClients` as their first
constructor argument. Every fetcher returns an empty result for an empty `deployment.resources` / `queues` / `logs`
**before** reading `settings["region"]` (`after-all-steps` or `post-run` on a deployment whose `deploy.sh` never finished passes `Deployment("", {}, {}, {}, {})`,
`run/commands.py:54`).

#### `SqsQueueDepthFetcher` (`queue_depth/sqs.py`, `name = "sqs"`)

```python
class SqsQueueDepthFetcher(QueueDepthFetcher):
    name = "sqs"
    def __init__(self, clients: AwsClients, **kwargs): ...   # poll_interval_s / settle_window_s through BaseFetcher
    def fetch(self, run, deployment, start, end) -> QueueInfo:
        # per (queue, ids) in deployment.queues.items():
        #   GetQueueAttributes(QueueUrl=ids["url"], AttributeNames=[ApproximateNumberOfMessages,
        #                      ApproximateNumberOfMessagesDelayed, ApproximateNumberOfMessagesNotVisible])
        #   -> QueueDepth(ts=end, queue=queue, waiting=int(Messages) + int(MessagesDelayed), in_flight=int(MessagesNotVisible))
```

`is_settled()` / `has_value()` come from `QueueDepthFetcher` (`fetchers/core/queue_depth.py:30-35`).

#### `CloudWatchLogsTraceFetcher` (`trace/cloudwatch_logs.py`, `name = "aws.cloudwatch_logs"`)

- One `LogsInsights.query(sorted(set(deployment.logs.values())), 'fields @message | filter @message like "- TRACE - ["',
  start, end)` (no `align_s`: a non-`stats` query, so `recordsMatched` is exact and splits are by second).
- Each `@message` → `TraceLine.parse` (`ak-py/src/agentkernel/core/logger.py:49`); `None` skipped. Stage time =
  `line.timestamp` (the line's own, from the app's clock), not `@timestamp`.
- `TraceInfo.stages[request_id][stage]` keeps the **earliest** timestamp when a stage appears twice (redelivered
  message).

The name isn't stored in `stage-timestamps.<fetcher>.csv` (no fetcher column, `fetchers/core/trace.py:20`); it exists for
`FetcherSchedule.validate` and the run log.

#### `CloudWatchMetricScalingInfoFetcher` (`scaling/cloudwatch_metric.py`)

```python
class CloudWatchMetricScalingInfoFetcher(ScalingInfoFetcher):
    count_types = frozenset({"running"})

    def __init__(self, clients, namespace: str, metric: str, dimension: str, period_s: int = 60, metric_delay_s: float = 120, **kwargs):
        super().__init__(**kwargs)
        self.name = f"aws.cloudwatch_metric.{metric}"
        ...

    @staticmethod
    def _now() -> datetime:          # patched in tests, like run/commands.py:61
        return datetime.now(UTC)
```

`fetch`:

1. `read_start, known_until = DelayedPeriods(period_s, metric_delay_s).window(start, end, self._now())`.
2. One `MetricData.get` with one `MetricQuery(id=f"m{i}", namespace, metric, {dimension: res["function"]},
   "Maximum")` per `(i, (tier, res))` of `deployment.resources`, over `[read_start, known_until)`.
3. For each tier and each period start `p` in `starts(read_start, known_until)`:
   `CountSample(ts=p + period_s, tier, "running", int(values.get(p, 0)))`.

So: missing minute → 0 once older than `metric_delay_s`; newer minutes not returned; a short read (step-end check,
starting counts) is moved back to the latest known period; an idle lookback gives zeros. No spans. A datapoint
whose timestamp isn't a period start of the grid raises `RuntimeError` (AWS doesn't document that timestamps are
period starts; one elsewhere would match no period and read as 0).

`metric_delay_s` starts at **120 s** (design; replaced after R2). The resource id key is `"function"`, as written by
the deployment folder.

**"Nothing old enough → no samples" (design test list):** because `read_start` is always moved back at least one
period, a non-empty `resources` always gets a value; the only empty result is an empty `resources`. The test for that
row asserts the empty-deployment case. A failed read raises (no fallback value).

#### `LambdaLogStreamsScalingInfoFetcher` (`scaling/lambda_log_streams.py`, `name = "aws.lambda_log_streams"`)

- Constructor: `clients, period_s: int = 60, log_delay_s: float = 120, **kwargs`; a `period_s` that isn't whole
  minutes from 60 to 3600 raises `ValueError` at construction (the bin is written in minutes, see "`bin()` unit").
- Window as above with `DelayedPeriods(period_s, log_delay_s)`.
- Per tier: `LogsInsights.query([deployment.logs[tier]], f'filter @type = "REPORT" | stats count(*) as n by @logStream,
  bin({period_s // 60}m) as period', read_start, known_until, align_s=period_s)`; rows per `period` value (read with
  `LogsInsights.parse_time`) = the running count.
- One `CountSample(period_end, tier, "running", count)` per period start (0 when no row). No spans.
- A `period` value that isn't a period start of the `DelayedPeriods` grid raises `RuntimeError`: `bin()` alignment
  isn't documented, and an off-grid bin would otherwise read as 0 running without any error.
- `count_types = {"running"}`. Not in any list of the `lambda` host.

#### Memory fetchers (`resources/`)

Shared shape, in the base class `MemoryBinsResourceFetcher` (`resources/memory_bins.py`): `metrics = frozenset({("mem_mb", "max"), ("mem_mb", "avg"), ("mem_pct", "max"), ("mem_pct", "avg")})`;
constructor `clients, bin_s: int = 60, **kwargs` (`bin_s` whole minutes from 60 to 3600, else `ValueError`, as for
`aws.lambda_log_streams`); queries reduce per log stream × bin as `period` (`aws.lambda_report_memory`:
`bin(<bin_s / 60>m)` with `align_s=bin_s`; `aws.lambda_insights`: see below); each row
gives four `ResourceSample`s with `ts = bin start + bin_s`. `bin` values come back as `"YYYY-MM-DD HH:MM:SS.mmm"` UTC
and are parsed with `LogsInsights.parse_time`.
No CPU metrics are declared, so the Lambda CPU columns stay empty.

**`LambdaReportMemoryResourceFetcher`** (`aws.lambda_report_memory`): per tier in `deployment.resources`, on
`deployment.logs[tier]`:

```
filter @type = "REPORT"
| stats max(@maxMemoryUsed) as used_max, avg(@maxMemoryUsed) as used_avg, max(@memorySize) as size
  by @logStream, bin(<bin_s / 60>m) as period
```

`mem_mb` = value ÷ 10⁶ (`max` from `used_max`, `avg` from `used_avg`; Logs Insights stores the REPORT line's
`128 MB` as `128000000`, so ÷ 1024² would read 122); `mem_pct` = value ÷ `size` × 100 for each;
`worker` = `@logStream`.

**`LambdaInsightsResourceFetcher`** (`aws.lambda_insights`): constructor adds `per_log_stream: bool = True`. One query
on `/aws/lambda-insights` for all tiers, picked and binned by the invocation start `_aws.Timestamp` (ms), not
`@timestamp`: the extension writes an invocation's event when its environment is next invoked or shut down (minutes
later), so `@timestamp` is the write time:

```
filter `_aws.Timestamp` >= <start ms> and `_aws.Timestamp` < <end ms>
| filter function_name in ["<fn1>", "<fn2>", "<fn3>"]
| fields floor(`_aws.Timestamp` / <bin_s × 1000>) * <bin_s × 1000> as period
| stats max(used_memory_max) as used_max, avg(used_memory_max) as used_avg,
        max(memory_utilization) as pct_max, avg(memory_utilization) as pct_avg
  by function_name, @logStream, period         -- "@logStream, " left out when per_log_stream is false
```

- `LogsInsights.query` over `@timestamp` from `start` to `max(end, now)`, so the events written after the step are in
  the range; no `align_s`. `period` is epoch ms.
- shortcut (commented in the code): a range split at the row limit cuts by `@timestamp`, so one bin could come back as
  two partial rows; only at 10,000 (stream, bin) rows per fetch, to change if a run gets near that.

- Function names from `deployment.resources[tier]["function"]`; `function_name` → tier through the same map; a row for
  an unknown function is skipped.
- `used_*` → `mem_mb`, `pct_*` → `mem_pct`, as given; `worker` = `@logStream`, or `None` when `per_log_stream` is
  false.
- `ResourceNotFoundException` from `StartQuery` (the log group doesn't exist yet) → empty `ResourceUsage`. The only
  error caught, and only that code: matched on `ClientError.response["Error"]["Code"]`.
- Events without `function_name`, or the layer off, simply match nothing → empty result.

#### `CostExplorerCostFetcher` (`cost/cost_explorer.py`, `name = "aws.cost_explorer"`)

```python
class CostExplorerCostFetcher(CostFetcher):
    """Billed cost of one deployment per UTC day x service, from Cost Explorer, by the ak-bench-run-id tag."""

    name = "aws.cost_explorer"
    TAG = "ak-bench-run-id"
    METRIC = "UnblendedCost"
    REGION = "us-east-1"                # Cost Explorer's one endpoint
    EXCLUDED_USAGE = "DataScanned-Bytes"  # Logs Insights query charge: the benchmark measuring, not AK running

    def __init__(self, clients: AwsClients, **kwargs): ...   # no client made here
    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> CostInfo: ...
```

- **The exception to the empty-deployment rule above:** it reads nothing from `deployment` (neither `resources` nor
  `settings["region"]`), only `run.deployment_id`, so an empty `Deployment("", {}, {}, {}, {})` still gets the bill.
  The client is `clients.get("ce", REGION)`.
- **Request** (`get_cost_and_usage`), one per page:
  - `TimePeriod`: `Start` = `start.astimezone(UTC).date()`, `End` = `end.astimezone(UTC).date() + 1 day`, as
    `YYYY-MM-DD` (Cost Explorer's `End` is exclusive, so the teardown day is included). `start` / `end` are the
    deploy start and teardown time `post-run` passes (`run/commands.py:325`).
  - `Granularity="DAILY"`, `Metrics=["UnblendedCost"]`.
  - `Filter={"Tags": {"Key": "ak-bench-run-id", "Values": [run.deployment_id], "MatchOptions": ["EQUALS"]}}`.
  - `GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}]`: grouped by
    service, and by usage type only so the Logs Insights charge can be dropped (Cost Explorer's `Not` dimension
    filter matches exact values only, and the usage type carries a region prefix the fetcher doesn't know, e.g.
    `USE2-DataScanned-Bytes`; `us-east-1` has none).
  - `NextPageToken` from the previous page while the response has one; every page is read.
- **Mapping:** for each `ResultsByTime[]` entry and each of its `Groups[]` (`Keys = [service, usage_type]`): skip a
  group whose usage type ends with `DataScanned-Bytes`; else add `float(Metrics["UnblendedCost"]["Amount"])` to
  (day, service). One `CostItem(period_start, period_end, service, usd, "UnblendedCost")` per (day, service), with
  `period_start` / `period_end` = the entry's `TimePeriod.Start` / `End` as UTC midnight datetimes. Days with no
  groups give no rows; zero amounts are kept as 0. Pages may repeat a day (Cost Explorer pages by group), so the sum
  is over every page before the rows are made.
- **Rows on re-run:** `post-run` reads with `replace=True`, so once the new read succeeded the fetcher's old
  `cost.<fetcher>.csv` is deleted and the new rows written: a second `post-run` replaces each day × service with the newer amount.
- **Errors:** every `ClientError` (missing `ce:GetCostAndUsage`, `DataUnavailableException`, throttling) raises;
  nothing is caught. A wrong amount type raises `ValueError`. `cost.<fetcher>.csv` is then not written.
- Stateless: per-call state (the page token, the sums) in locals.

### `lambda` host (`hosts/aws.py`)

```python
clients = AwsClients()
sqs = SqsQueueDepthFetcher(clients, settle_window_s=60)
traces = CloudWatchLogsTraceFetcher(clients)
invocations = LambdaInvocationsScalingInfoFetcher(clients)
lambda_insights = LambdaInsightsResourceFetcher(clients)
cost = CostExplorerCostFetcher(clients)
# Written, not bound (one fetcher per family): LambdaLogStreamsScalingInfoFetcher(clients) or
# CloudWatchMetricScalingInfoFetcher(clients, "AWS/Lambda", "ConcurrentExecutions", "FunctionName") can replace
# `invocations`, and LambdaReportMemoryResourceFetcher(clients) can replace `lambda_insights`, in after_all_steps.

HOSTS: dict[str, Host] = {
    "lambda": Host(
        platform="aws",
        fetchers=FetcherSchedule(
            during_step=[sqs],
            cooldown_checks=[sqs],      # no worker check: empty queues mean nothing is running
            after_step=[],
            after_all_steps=[traces, invocations, lambda_insights],  # read per step, at the end
            after_teardown=[cost],      # run by `ak-bench post-run`, about a day after finish
        ),
    ),
}
```

- No `poll_interval_s` passed: `sqs` takes `fetchers.sqs.poll_interval_s` or `fetchers.default` from `ak-bench.yaml`.
- `registry.py`: `from ak_bench.hosts import aws`; `_BUILTINS: ClassVar[dict[str, Host]] = {**aws.HOSTS}`; the
  docstring drops "ecs / lambda are added by the AWS issues" for "ecs comes with #915".
- Import order is safe: `hosts/aws.py` → `fetchers/...` → `fetchers/core/base.py` → `hosts/host.py`, which
  imports no registry (`hosts/host.py:6-7`).

### Consumer changes

- **Progress logging** (design: Progress logging):
  - `cli.py`: one `StreamHandler` on the `ak_bench` logger (stderr, `INFO`), added once however often `run()` is
    called; only `ak_bench`, so websockets / boto `INFO` lines stay off the console.
  - `run/commands.py`: `INFO` lines around `deploy.sh` / `destroy.sh`, the step, the CSVs, the graphs, `finish`,
    `post-run` (its fetcher names) and `run`'s deployments and steps; a step that raises is logged as `ERROR`, then
    re-raised. #912's `after-all-steps` logs its own fetcher count, plus one line per step it reads
    (`step steady/1: 3 fetchers`); the after-step wait line is logged only when that stage runs (not on Lambda).
  - `run/step_runner.py`: a line per stage; during the load, the time elapsed and requests sent every
    `PROGRESS_INTERVAL_S = 10`; each cool-down poll with `LoadGenerator.summary()` and `StepEndCheck.status`.
  - `run/step_end_check.py`: `status`, what the last poll saw per check; `run/state.py`: lock taken / released;
    `run/fetcher_invoker.py`: each stored fetcher read with its time.
  - `load/generator.py`: `summary()` (sent, ok / error / timeout, awaiting a reply) and `sent_count()`.
- **Also changed here** (design: "Harness and ak-py changes made here"): `load/schedule.py` (steady schedule),
  `fetchers/core/base.py` and `core/scaling.py` (`errors()`, `holds_value`), `fetchers/common/open_spans.py`,
  `results/graphs/step_graphs.py` (tier order, steps for `holds_value`), and in `ak-py` the `RESPONSE_DELIVERED` trace
  after the WebSocket send.
- **Unchanged:** the rest of `run/`, `results/`, `fetchers/core/`, `load/`, `ak-py/`, and all of `ak-deployment/`.
  The other harness changes are #912's (design: "Harness changes moved to #912").

### Config changes

- **`AKConfig`:** none. The folder sets existing keys through `AK_*` env vars: `AK_EXECUTION__QUEUES__TYPE=sqs`
  (`_QueuesConfig.type` is mandatory once the module injects queue URLs, `core/config.py:849-857`),
  `AK_SECRET__PROVIDER__TYPE=aws_ssm` (`_SecretProviderConfig.type`, `:1407`), and `AK_SECRET__PREFIX` on the
  connection handler only (the module sets it on the other three, `modules/agent-runner/main.tf:356-357`).
  `app/config.yaml` is unchanged.
- **`ak-bench.yaml`:** no new keys. `host_settings.lambda.lambda_insights` already passes through to `deploy.sh`
  unchecked (`run/commands.py:116-117`); the folder now validates it.
- **`ak-bench.example.yaml`:** the `aws.ecs_api` block (`:25-26`) is removed; `fetchers.sqs` stays (it is a `lambda`
  fetcher name, so `Deploy.check` accepts it, `run/commands.py:102`).
- **`benchmark/pyproject.toml`:** `"boto3>=1.42.96,<2.0.0"` in `dependencies` (the first boto3 whose botocore
  takes `maxItems` / `nextToken` on `GetQueryResults`; `agentkernel[aws]`'s `>=1.41.4` doesn't); then `uv lock`.

### Behavioural changes

1. **`HostRegistry.names()` returns `["lambda"]`** instead of `[]`; `ak-bench run` with no `--host` and no `hosts`
   in the config now deploys `lambda` (intentional: first built-in host). The unknown-host error lists `lambda`.
2. **`ak-bench.example.yaml` no longer configures `aws.ecs_api`** (intentional: the example deploys `lambda`).
3. **`finish` on a `lambda` deployment prints `post-run needed: aws.cost_explorer` and returns `True`** instead of
   "post-run not needed"; `post-run` on it writes `cost.<fetcher>.csv` and only the billed cost graph, through #912's
   `FetcherGraphs` (intentional: the billed cost, #786 Cost). The `finish` / `post-run` code is #912's; `lambda`'s
   per-step fetchers are in `after_all_steps` (empty `after_step`), so a step has no after-step wait and
   `after-all-steps` waits `after_all_steps_wait_s` (default 900 s) once, then reads each step.
4. **Every command prints its progress lines to the console** (stderr), the same lines as in `run.log` (intentional:
   without a handler only warnings reached the console, so the `INFO` lines were invisible). Nothing else in the run changes.

**Non-changes:** the `deployment.json` / `state.json` / CSV layouts; the script contract; the existing `BaseFetcher`
and family signatures (`errors()` and `holds_value` are added with defaults); `app/` code and `config.yaml`; every
`ak-deployment` file and every `ak-py` file but the two response handlers.

## Error handling

| Failure | Where it surfaces |
|---|---|
| Delay rule broken, `OPENAI_API_KEY` missing for a real-agent run, region not in the layer map with Insights on | `terraform apply` fails at plan with the validation / precondition message, nothing created; `destroy.sh` destroys an empty state |
| Deployment id too long for the IAM role names | AWS refuses the name during apply; `destroy.sh` removes what was created |
| Packaging fails (no wheel for the platform, `uv` missing, no Docker daemon) | `deploy.sh` exits non-zero (no daemon: at `terraform apply`); `destroy.sh` makes the placeholder packages and destroys what the state holds |
| `terraform apply` fails part-way | `destroy.sh` destroys what the state holds |
| Ctrl-C during deploy | harness runs nothing; `finish` later runs `destroy.sh` with the same inputs from `state.json` |
| `destroy.sh` fails | harness logs "resources may be left running" (`run/commands.py:86`) |
| Concurrent `destroy.sh` on a running `deploy.sh` | the S3 state lock (`use_lockfile`) makes the second Terraform command fail; nothing is changed twice |
| Any SDK error in a fetcher (credentials, throttling, missing permission) | raised; `FetcherInvoker` logs `fetcher <name> in <list> failed: ...` and the columns stay empty (`run/fetcher_invoker.py:19-39`) |
| Logs Insights query `Failed` / `Cancelled` / `Timeout` | `RuntimeError` → same as above |
| Row limit on a range that can't be split | `LogsInsightsLimitError` → same as above |
| `/aws/lambda-insights` doesn't exist | `aws.lambda_insights` returns no samples (the one caught error) |
| `deployment.settings` without `region` (old or hand-written state) | `KeyError` → logged as a fetcher failure (not `aws.cost_explorer`, which needs no region) |
| Cost Explorer refuses or fails (no `ce:GetCostAndUsage`, `DataUnavailableException`, throttling) | raised; logged as `fetcher aws.cost_explorer in after_teardown failed: ...`; no `cost.<fetcher>.csv`; `post-run` can be run again |
| Tag not activated as a cost allocation tag, or post-run too early | no error: Cost Explorer returns no groups, so no `cost.<fetcher>.csv` is written (`KeyedCsv.append` writes nothing for no rows) and no cost graph is drawn; the README says to check the activation and re-run later |
| No credentials / region at import time | none: `AwsClients` makes no client until a fetcher runs |

**Concurrency:** `AwsClients.get` is lock-guarded; boto3 clients are shared across threads (thread-safe per boto3).
A `during_step` poll of `sqs` and the cool-down's `sqs` read can run at once; every fetcher keeps
per-call state in locals only. `LogsInsights` / `MetricData` objects are created per `fetch()` call.

**Per-operation cost:** `sqs` makes 2 `GetQueueAttributes` per poll (each `poll_interval_s`, default 5 s) and per
cool-down poll. after-all-steps runs, per step, one Logs Insights query for traces, 3 for the START / END / REPORT lines (one per tier, read
from `timeout_s` before the step; three lines per invocation, so a big step splits into many) and 1 for Lambda Insights
(more when split), billed per GB scanned; the Lambda Insights one searches from the step's start to the time of the
read, so an early step read at the end of the run scans the later steps' events too. Accepted: record and
report only; the first-run check measures the trace split for the 1000 step. `aws.cost_explorer`: one
`GetCostAndUsage` per page, $0.01 each, once per `post-run` (one or two pages per deployment); not on any step path.

## Testing

All cloud-free; `cd benchmark && uv run pytest -q` and `uv run ruff check . && uv run ruff format --check .`.
Test files are named uniquely (the test folders have no `__init__.py`). SDK calls are stubbed with
`botocore.stub.Stubber` on real clients built offline (`boto3.client(service, region_name="eu-west-1",
aws_access_key_id="x", aws_secret_access_key="x")`), handed to the fetcher through a `FakeClients` whose `get()`
returns them; `LogsInsights(poll_s=0)` in tests; the metric fetcher's clock through
`monkeypatch.setattr(CloudWatchMetricScalingInfoFetcher, "_now", ...)`.

| File | Asserts |
|---|---|
| `tests/fetchers/aws/common/test_aws_common_session.py` | `AwsClients.get` from many threads gives one client per (service, region); a second region gives another client; construction makes no client |
| `tests/fetchers/aws/common/test_aws_common_logs_insights.py` | `@timestamp` half-open filter prepended with ms values; whole-second `startTime`/`endTime` rounded out; a 10,000-row result split into `ceil(recordsMatched / 10,000)` sub-queries whose filters chain without gaps or overlaps; split points on `align_s` multiples, clamped to the boundary inside the range when the equal-width point floors to `start` or before; a sub-range still at the limit split again (recursion); a one-bin (or one-second) range at the limit raises `LogsInsightsLimitError`; `Failed` raises; `Running` polled until `Complete`; pages read until no `nextToken` (2,500 rows in pages of 1,000); pages adding up to 10,000 rows still split; paging stops on an empty page with a token and at 10,000 rows |
| `tests/fetchers/aws/common/test_aws_common_metric_data.py` | all queries in one `GetMetricData` call with `ScanBy=TimestampAscending`; `NextToken` followed; a query with no datapoints → `{}`; `Forbidden` / `InternalError` raise |
| `tests/fetchers/aws/common/test_aws_common_periods.py` | `window()` floors, clips at `now − delay`, moves a short read back one period |
| `tests/fetchers/aws/queue_depth/test_aws_queue_depth_sqs.py` | both queues read by URL; attributes → ints, `waiting` = visible + delayed, `in_flight` = not visible; one sample per queue at `end`; `is_settled()` true only when every count of both queues is 0 (visible, delayed, in flight); empty `queues` → no call |
| `tests/fetchers/aws/trace/test_aws_trace_cloudwatch_logs.py` | parsing via `TraceLine`, non-trace lines skipped, all log groups in one query, earliest stage kept for a repeated stage, line timestamp used (not `@timestamp`) |
| `tests/fetchers/aws/scaling/test_aws_scaling_cloudwatch_metric.py` | period-end `ts`; missing minute → 0 once older than `metric_delay_s`; newer minutes left out; short read moved back; idle lookback → zeros; one query per tier with `FunctionName`; a datapoint off the grid raises; empty `resources` → no samples and no call; `name == "aws.cloudwatch_metric.ConcurrentExecutions"`; `is_settled` through the base; an old step read at the end of the run has every minute known |
| `tests/fetchers/aws/scaling/test_aws_scaling_lambda_log_streams.py` | rows per bin = running count; the same missing-period cases with `log_delay_s`; `period_s=120` queries `bin(2m)`; a bin off the grid raises; `period_s` 30, 90 and 3660 refused |
| `tests/fetchers/aws/scaling/test_aws_scaling_lambda_invocations.py` | query over `[start − timeout_s, min(end + timeout_s, now))` per tier; a line without its pair → one error per request id, not for an END before the step, a START at or after its end, or a START whose END may still come; START / END paired by id; a START before the step counts from its start; a cold start opens at END − Duration − Init Duration, an init timeout also minus its INIT_REPORT on the same log stream (`Phase: invoke` skipped); END without REPORT → error, counted from START; INIT_REPORT without a later REPORT → error; a START with no END open to the end; non-matching rows skipped; no tiers → no call; `holds_value` set |
| `tests/fetchers/common/test_fetchers_common_open_spans.py` | no spans → 0 at start and end; overlapping spans; open before start or unseen; never closed; spans outside left out; close and open in the same millisecond → one sample, no dip |
| `tests/fetchers/aws/resources/test_aws_resources_lambda_report_memory.py` | `mem_mb` = value ÷ 10⁶, `mem_pct` maths for max and avg, bin-end `ts`, worker = log stream, `fetch_and_store` writes `resource-usage.<fetcher>.csv` |
| `tests/fetchers/aws/resources/test_aws_resources_lambda_insights.py` | per-stream grouping; `per_log_stream=False` drops `@logStream` from the query and gives `worker=None`; `function_name` → tier; no rows → empty; `ResourceNotFoundException` → empty; another `ClientError` raises |
| `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py` | the request (Stubber `expected_params`): tag `ak-bench-run-id` = `run.deployment_id` with `EQUALS`, `UnblendedCost`, `DAILY`, `GroupBy` SERVICE + USAGE_TYPE, `Start` = deploy day and `End` = teardown day + 1 (a run across UTC midnight covers both days); client asked for `("ce", "us-east-1")`; groups → one `CostItem` per day × service with usage types summed and `metric == "UnblendedCost"`; two pages read through `NextPageToken`, a day split over both pages summed; `USE2-DataScanned-Bytes` and `DataScanned-Bytes` groups dropped; an empty `Deployment("", {}, {}, {}, {})` gives the same request; no groups → empty `CostInfo`; a `ClientError` raises; `fetch_and_store` writes `cost.<fetcher>.csv` with the `aws.cost_explorer` fetcher column; constructing it makes no client |
| `tests/hosts/test_aws_hosts.py` | `HostRegistry.get("lambda")` passes `validate()`; per list, the fetcher names equal the design table in order (`after_step` empty, the three per-step fetchers in `after_all_steps`, `after_teardown == ["aws.cost_explorer"]`); no two distinct fetcher objects share a name; importing `ak_bench.hosts.aws` with `AWS_REGION` / credentials unset works |

Changed tests:

- Progress logging: `tests/run/test_step_runner.py` (the progress lines in order, the final counts),
  `tests/run/test_step_end_check.py` (`status` after each poll), `tests/run/test_commands.py` (a failed step is an
  `ERROR` in `run.log`), `tests/load/test_load_generator.py` (`summary()` while sending, replying and timing out),
  `tests/test_config.py` (one console handler after three CLI runs).
- `tests/test_registries.py`:
  - `:13-16` `test_unknown_host_lists_builtins`: expected message `built-ins: lambda, mock`.
  - `:19-21` `test_unknown_host_with_no_builtins`: patches `_BUILTINS` to `{}` with `monkeypatch.setattr`, so the
    `(none)` branch is still covered.
  - `:28` `test_get_returns_the_host`: `names() == ["lambda", "mock"]` (also changed by the new built-in, though
    the design names only `:13` and `:19`).

Not tested in CI: `deploy.sh` / `destroy.sh` / Terraform (cloud). The by-hand acceptance run in the design covers
them, plus the first-run checks (package sizes, the Logs Insights split and `@timestamp` filter, teardown
completeness, the 128 MB request handler, R1-R4). Checked by hand before the first run (2026-11-29): `terraform validate`;
an offline `terraform test` plan with mocked providers (mock and real agent, the `openai_api_key` validation);
`deploy.sh` / `destroy.sh` against a stub `terraform` (full deploy with no region in the shell, destroy of a deploy that stopped before packaging); the four entry
files imported from the built package; the docker provider without a daemon (before the runner became an image,
2026-11-30).
