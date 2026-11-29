# #914: AWS Lambda benchmark host (`lambda`, WebSocket complete) — Implementation Spec

How the approved [design.md](design.md) is built: the deployment folder
`benchmarks/app/deploy/lambda-async-complete/`, the shared AWS code under `benchmarks/ak_bench/fetchers/aws/`, the
`lambda` host bundle in `benchmarks/ak_bench/hosts/aws.py`, and the one harness fix (the chat route in the WebSocket
frame). The design is the requirements source; this document says how each requirement is met. Everything plugs in
through the existing seams: the deployment folder script contract (`benchmarks/app/deploy/README.md`), the five
`InfoFetcher` families (`benchmarks/ak_bench/fetchers/core/`) and `HostRegistry`
(`benchmarks/ak_bench/hosts/registry.py:10`). No `ak-py/` or `ak-deployment/` file changes.

Dev skills this follows: `ak-dev-bench-new-host`, `ak-dev-bench-new-fetcher`, `ak-dev-bench-architecture`.
File layout follows `Scratches/25.Benchmarking-Design/implementation/code-layout.md` ("aws/").

## Design

### Layout of new and changed files

```
benchmarks/
├── pyproject.toml                         # + boto3 dependency
├── ak-bench.example.yaml                  # - fetchers.aws.ecs_api
├── README.md                              # lambda host, caller IAM
├── ak_bench/
│   ├── hosts/
│   │   ├── aws.py                         # NEW: HOSTS = {"lambda": ...}
│   │   └── registry.py                    # _BUILTINS = {**aws.HOSTS}
│   ├── load/driver/ws_complete.py         # frame gets "route": "chat"
│   └── fetchers/aws/                      # NEW (each folder has an empty __init__.py)
│       ├── common/
│       │   ├── session.py                 # AwsClients
│       │   ├── cloudwatch_logs.py         # LogsInsights, LogsInsightsLimitError
│       │   ├── cloudwatch_metrics.py      # MetricData
│       │   └── periods.py                 # DelayedPeriods
│       ├── transport/sqs.py               # SqsTransportCollector
│       ├── trace/cloudwatch_logs.py       # CloudWatchLogsTraceCollector
│       ├── scaling/
│       │   ├── cloudwatch_metric.py       # CloudWatchMetricScalingInfoFetcher
│       │   └── lambda_log_streams.py      # LambdaLogStreamsScalingInfoFetcher (not bound)
│       └── resources/
│           ├── memory_bins.py             # MemoryBinsResourceFetcher (shared base of the two below)
│           ├── lambda_report_memory.py    # LambdaReportMemoryResourceFetcher
│           └── lambda_insights.py         # LambdaInsightsResourceFetcher
├── app/
│   ├── README.md                          # mock delays reach every component that imports agent
│   └── deploy/
│       ├── README.md                      # lambda folder named; mock delay wording
│       └── lambda-async-complete/         # NEW
│           ├── README.md
│           ├── providers.tf  variables.tf  main.tf  outputs.tf  .terraform.lock.hcl
│           ├── deploy.sh  destroy.sh
│           ├── deploy_inputs.py           # pre-Terraform checks, writes deploy.tfvars.json
│           └── request_handler.py  agent_runner.py  response_handler.py  ws_connection_handler.py
└── tests/
    ├── fetchers/aws/...                   # one test file per fetcher / helper (see Testing)
    ├── hosts/test_aws_hosts.py            # NEW
    ├── deploy/test_lambda_deploy_inputs.py  # NEW
    ├── load/test_ws_complete_driver.py    # route asserted
    ├── mocks/ws_server.py                 # refuses frames without the chat route
    └── test_registries.py                 # lambda is now a built-in
```

`deploy_inputs.py` is the one file the design's file list doesn't name: the pre-Terraform checks need a JSON parser
(`AK_BENCH_HOST_SETTINGS`) and float maths (the delay rule), and the design's prerequisites have `uv` (so Python) but
not `jq`. Keeping the checks in one small Python class also lets them run in CI (see Testing). It is part of the
folder, not of the harness.

### Deployment folder `benchmarks/app/deploy/lambda-async-complete/`

#### Working files

All per-deployment files live under `W = $AK_BENCH_OUTPUT/lambda/` (`AK_BENCH_OUTPUT` is the deployment's results
directory, `results/<run-id>/aws/lambda/async/complete/`, `benchmarks/ak_bench/run/commands.py:107,134`):

| Path | What | Written by | Removed by |
|---|---|---|---|
| `W/deploy.tfvars.json` | every Terraform input except the two secrets | `deploy_inputs.py` | kept (small; records what was deployed) |
| `W/build/` | wheel, staging dir `pkg/`, `requirements.txt`, `app.zip` | `deploy.sh` packaging | `destroy.sh` on success |
| `W/terraform/` | `TF_DATA_DIR` (backend config, modules) | `terraform init` | `destroy.sh` on success |

- `TF_PLUGIN_CACHE_DIR` defaults to `$HOME/.terraform.d/plugin-cache` when the caller hasn't set it; both scripts
  `mkdir -p` it.
- `.terraform.lock.hcl` is **committed in the folder** (generated once with `terraform providers lock -platform=linux_amd64
  -platform=darwin_arm64 -platform=darwin_amd64`). Terraform writes the lock file next to the configuration, not into
  `TF_DATA_DIR`; with it committed and matching, `init` only reads it, so two deployments running `init` at once don't
  both write the same file in the folder.

#### `deploy_inputs.py`: `DeployInputs`

```python
class DeployInputs:
    """Reads the AK_BENCH_* inputs, refuses bad ones before Terraform runs, writes deploy.tfvars.json."""

    MAX_ID_LEN = 45                       # 64 (IAM role name) - len("-wsconn-lambda-role")
    ID = re.compile(r"[A-Za-z0-9-]+")
    KNOWN_HOST_SETTINGS = ("lambda_insights",)
    BATCH_SIZE = 10                       # same value as main.tf queue_config.batch_size
    RUNNER_TIMEOUT_S = 60                 # same value as main.tf's runner timeout
    INSIGHTS_LAYER_VERSION = <N>          # LambdaInsightsExtension version the map below was copied for
    INSIGHTS_LAYERS: dict[str, str] = {...}   # region -> x86_64 layer ARN, copied from AWS's table for that version

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "DeployInputs": ...   # raises InputError (one message per problem)
    def tfvars(self, package_path: Path) -> dict[str, Any]: ...

    def main(argv) -> int: ...            # python deploy_inputs.py <tfvars path> <package path>; prints the error, exit 2
```

Checks in `from_env`, in this order; each failure raises `InputError` with a message naming the input, the rule and
the limit, and `deploy.sh` exits non-zero before anything is built or created:

1. `AK_BENCH_DEPLOYMENT_ID` matches `ID` and is at most `MAX_ID_LEN` characters. Message names both rules and the
   actual length, and says it can only happen with a long `--run-id`.
2. Region = `AWS_REGION`, else `AWS_DEFAULT_REGION`; neither set (or empty) is refused.
3. `AK_BENCH_HOST_SETTINGS` parses as a JSON object. Every key other than `lambda_insights` is refused, naming the
   key and the known ones. `lambda_insights` absent = `true`; present, it must be a JSON boolean (a string `"false"`
   is refused, it would otherwise read as on).
4. With `lambda_insights` on, the region must be in `INSIGHTS_LAYERS`; otherwise refused, naming the region and
   `host_settings.lambda.lambda_insights: false`.
5. Mock delays: both `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S` set, or neither (the harness always passes
   both, `run/deployment_folder.py:29-31`). Both set: `BATCH_SIZE × float(max) ≥ RUNNER_TIMEOUT_S` is refused, naming
   the rule (`batch_size 10 × mock_agent.max_delay must stay under the 60 s agent runner timeout`).
6. No mock delays (real agent): `OPENAI_API_KEY` must be set and non-empty in the caller's environment.

`tfvars()` returns (and `main` writes, `json.dumps(..., indent=2)`):

```json
{
  "deployment_id": "...", "region": "...", "package_path": "<W>/build/app.zip",
  "mock_delays": {"min": "1.0", "max": "5.0"} | null,
  "lambda_insights_layer": "arn:aws:lambda:<region>:580247275435:layer:LambdaInsightsExtension:<N>" | null
}
```

The delay values are passed as the strings the harness gave, unchanged (design: "both go unchanged").

The ARN map is copied from AWS's x86-64 table
(<https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Lambda-Insights-extension-versionsx86-64.html>) for
one version at implementation time; the version and the date copied go in a comment above the map.

#### `deploy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`. Runs with the folder as working directory (`run/deployment_folder.py:64`).

1. `W="$AK_BENCH_OUTPUT/lambda"`; `mkdir -p "$W"`.
2. `uv run --no-project --python 3.12 python deploy_inputs.py "$W/deploy.tfvars.json" "$W/build/app.zip"` (checks
   1-6, then writes the tfvars). Nothing exists in the cloud yet if this fails.
3. **Package** (`rm -rf "$W/build"` first):
   - `uv build --wheel ../../../../ak-py --out-dir "$W/build/wheel"` (agentkernel from the branch, not editable).
   - `uv export --project .. --frozen --no-hashes --no-dev --no-emit-package agentkernel > "$W/build/requirements.txt"`
     (`..` is `benchmarks/app/`, with its `uv.lock`; the editable agentkernel source is left out and replaced by the
     wheel).
   - `uv pip install --target "$W/build/pkg" --python-platform x86_64-manylinux_2_34 --python-version 3.12
     --only-binary :all: -r "$W/build/requirements.txt" "agentkernel[aws] @ file://<wheel path>"` (same target
     flags as `examples/aws-serverless/slack-openai/deploy/deploy.sh:10`).
   - Copy `../../agent.py ../../mock_agent.py ../../identity.py ../../config.yaml` and the folder's four entry files
     into `pkg/`; `(cd "$W/build/pkg" && zip -qr ../app.zip .)`.
   - Print the zipped and unzipped size (first-run check "Zip size"; record only, no limit check).
4. `export TF_DATA_DIR="$W/terraform" TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"`;
   `export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"`; with the real agent `export
   TF_VAR_openai_api_key="$OPENAI_API_KEY"`.
5. `terraform init -input=false
   -backend-config="key=benchmarks/lambda-async-complete/$AK_BENCH_DEPLOYMENT_ID/terraform.tfstate"`.
6. `terraform apply -input=false -auto-approve -var-file="$W/deploy.tfvars.json"`.
7. `terraform output -json deployment > "$AK_BENCH_OUTPUT/deployment.json"`.

The secrets are only ever in `TF_VAR_*` of the Terraform process, never in a file the folder writes.

#### `destroy.sh`

`#!/usr/bin/env bash`, `set -euo pipefail`.

1. `W="$AK_BENCH_OUTPUT/lambda"`. No `W/deploy.tfvars.json` → print "nothing was deployed" and `exit 0` (deploy
   stopped before the checks passed; nothing can exist in the cloud).
2. Same `TF_DATA_DIR` / `TF_PLUGIN_CACHE_DIR` as deploy.
3. `TF_VAR_auth_secret="${AK_BENCH_AUTH_SECRET:-destroy-placeholder}"` (empty after a finished teardown,
   `run/commands.py:73`); `TF_VAR_openai_api_key="${OPENAI_API_KEY:-destroy-placeholder}"` (only read when
   `mock_delays` is null). Destroy never writes either value anywhere.
4. Missing `W/build/app.zip` → `mkdir -p "$W/build" && : > "$W/build/app.zip"` (the module hashes the file at plan
   time; destroy needs it to exist only).
5. The same `terraform init` (same key), then `terraform destroy -input=false -auto-approve
   -var-file="$W/deploy.tfvars.json"`. An empty state (deploy stopped before apply) is a no-op.
6. On success: `rm -rf "$W/build" "$W/terraform"`.

Never reads `deployment.json`.

#### Terraform

`providers.tf`:

```hcl
terraform {
  required_version = ">= 1.9.5"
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

provider "docker" {}   # required by the module for image packaging; unused with LocalZip
```

`variables.tf`: `deployment_id` (string), `region` (string), `package_path` (string), `mock_delays`
(`object({min = string, max = string})`, default `null`), `lambda_insights_layer` (string, default `null`),
`auth_secret` (string, `sensitive = true`), `openai_api_key` (string, `sensitive = true`, default `null`, with a
`validation` that it is non-empty when `mock_delays == null`). No defaults that hide a missing input other than these.

`main.tf`:

```hcl
data "aws_caller_identity" "current" {}

locals {
  # Every value set explicitly, so a change of AK's defaults doesn't change the benchmark (design: Functions).
  tiers = {
    request_handler  = { name = "req",    timeout = 45, memory = 128 }
    runner           = { name = "runner", timeout = 60, memory = 512 }
    response_handler = { name = "resp",   timeout = 45, memory = 256 }
  }
  wsconn        = { name = "wsconn", timeout = 30, memory = 256 }
  batch_size    = 10
  visibility    = { input = 360, output = 300 }
  retention_s   = 300
  layers        = var.lambda_insights_layer == null ? [] : [var.lambda_insights_layer]
  env = merge(
    { AK_EXECUTION__QUEUES__TYPE = "sqs", AK_SECRET__PROVIDER__TYPE = "aws_ssm" },
    var.mock_delays == null ? {} : {
      AK_BENCH_MOCK_AGENT_MIN_DELAY_S = var.mock_delays.min
      AK_BENCH_MOCK_AGENT_MAX_DELAY_S = var.mock_delays.max
    },
  )
}

module "ak" {
  source = "../../../../ak-deployment/ak-aws/serverless"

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
                       package_path = var.package_path, package_type = "LocalZip", layers = local.layers, environment_variables = local.env }
  agent_runner     = { function_name = "runner", handler_path = "agent_runner.handler",     timeout = 60, memory_size = 512, ... }
  response_handler = { function_name = "resp",   handler_path = "response_handler.handler", timeout = 45, memory_size = 256, ... }
  ws_connection_handler = { function_name = "wsconn", handler_path = "ws_connection_handler.handler", timeout = 30, memory_size = 256,
                            package_path = var.package_path, layers = local.layers,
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
  count = var.mock_delays == null ? 1 : 0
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
      tiers = {
        for tier, t in local.tiers : tier => merge(
          { worker_size_mb = t.memory, timeout_s = t.timeout, min_workers = 0, max_workers = null },
          tier == "request_handler" ? {} : { event_source_mapping = { mode = "default", max_concurrency = null } },
        )
      }
      transport = { type = "sqs", fifo = true, batch_size = 10, batching_window_s = 0,
                    visibility_timeout_s = { input = 360, output = 300 }, retention_s = 300 }
      session_store  = { type = "in_memory" }
      resource_usage = { lambda_insights = var.lambda_insights_layer != null, lambda_insights_layer = var.lambda_insights_layer }
      front_door     = { type = "api_gateway_websocket" }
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

Four files, each two statements; `import agent` first so the agent is registered before AK's entry point loads:

```python
# request_handler.py
import agent  # noqa: F401  registers the benchmark agent (mock or real) before AK's handler runs
from agentkernel.aws import Lambda

handler = Lambda.handler
```

| File | Handler |
|---|---|
| `request_handler.py` | `Lambda.handler` |
| `agent_runner.py` | `ServerlessAgentRunner.handle` |
| `response_handler.py` | `ResponseHandler.handle` |
| `ws_connection_handler.py` | `WebsocketConnectionHandler.handler` |

All four are exported by `agentkernel.aws` (as in `examples/aws-serverless/websocket-openai/lambda_ws_connection_handler.py`).

#### Folder `README.md`

Prerequisites: Terraform ≥ 1.9.5, `uv`, `zip`; AWS credentials with rights to deploy the module and to read/write the
state bucket `agent-kernel-terraform-state-bucket-dev` (ap-southeast-2); `AWS_REGION` (or `AWS_DEFAULT_REGION`);
`OPENAI_API_KEY` in the shell for a real-agent run. What the folder sets (the AK env vars, function sizes, queue
settings), the `host_settings.lambda.lambda_insights` key, the 45-character id limit, the `batch_size × max delay`
rule, and what's **left after teardown**: the account-wide `/aws/lambda-insights` log group (created by the
extension, shared, untagged).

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
  seconds), where `step = align_s or 1`, then clamped to the first / last multiple strictly inside `(start, end)` (a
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

`floor` is to a multiple of `period_s` since the epoch (CloudWatch's and `bin()`'s period grid). Because `read_start`
is always at least one period before `known_until`, every read returns at least one period per tier.

### Fetchers

All are stateless (constructor parameters only; no per-call state on `self`) and get `AwsClients` as their first
constructor argument. Every fetcher returns an empty result for an empty `deployment.resources` / `queues` / `logs`
**before** reading `settings["region"]` (`finish` after a failed deploy passes `Deployment("", {}, {}, {}, {})`,
`run/commands.py:52`).

#### `SqsTransportCollector` (`transport/sqs.py`, `name = "sqs"`)

```python
class SqsTransportCollector(TransportCollector):
    name = "sqs"
    def __init__(self, clients: AwsClients, **kwargs): ...   # poll_interval_s / settle_window_s through InfoFetcher
    def fetch(self, run, deployment, start, end) -> QueueInfo:
        # per (queue, ids) in deployment.queues.items():
        #   GetQueueAttributes(QueueUrl=ids["url"], AttributeNames=[ApproximateNumberOfMessages,
        #                      ApproximateNumberOfMessagesDelayed, ApproximateNumberOfMessagesNotVisible])
        #   -> QueueDepth(ts=end, queue=queue, waiting=int(Messages) + int(MessagesDelayed), in_flight=int(MessagesNotVisible))
```

`is_settled()` / `has_value()` come from `TransportCollector` (`fetchers/core/transport.py:30-35`).

#### `CloudWatchLogsTraceCollector` (`trace/cloudwatch_logs.py`, `name = "aws.cloudwatch_logs"`)

- One `LogsInsights.query(sorted(set(deployment.logs.values())), 'fields @message | filter @message like "- TRACE - ["',
  start, end)` (no `align_s`: a non-`stats` query, so `recordsMatched` is exact and splits are by second).
- Each `@message` → `TraceLine.parse` (`ak-py/src/agentkernel/core/logger.py:49`); `None` skipped. Stage time =
  `line.timestamp` (the line's own, from the app's clock), not `@timestamp`.
- `TraceInfo.stages[request_id][stage]` keeps the **earliest** timestamp when a stage appears twice (redelivered
  message).

The name isn't stored in `stage-timestamps.csv` (no fetcher column, `fetchers/core/trace.py:20`); it exists for
`StageFetchers.validate` and the run log.

#### `CloudWatchMetricScalingInfoFetcher` (`scaling/cloudwatch_metric.py`)

```python
class CloudWatchMetricScalingInfoFetcher(ScalingInfoFetcher):
    count_types = frozenset({"running"})

    def __init__(self, clients, namespace: str, metric: str, dimension: str, period_s: int = 60, metric_delay_s: float = 120, **kwargs):
        super().__init__(**kwargs)
        self.name = f"aws.cloudwatch_metric.{metric}"
        ...

    @staticmethod
    def _now() -> datetime:          # patched in tests, like run/commands.py:59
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
`aws.lambda_log_streams`); queries reduce per log stream × `bin(<bin_s / 60>m) as period` and pass `align_s=bin_s`; each row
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
on `/aws/lambda-insights` for all tiers:

```
filter function_name in ["<fn1>", "<fn2>", "<fn3>"]
| stats max(used_memory_max) as used_max, avg(used_memory_max) as used_avg,
        max(memory_utilization) as pct_max, avg(memory_utilization) as pct_avg
  by function_name, @logStream, bin(<bin_s / 60>m) as period         -- "@logStream, " left out when per_log_stream is false
```

- Function names from `deployment.resources[tier]["function"]`; `function_name` → tier through the same map; a row for
  an unknown function is skipped.
- `used_*` → `mem_mb`, `pct_*` → `mem_pct`, as given; `worker` = `@logStream`, or `None` when `per_log_stream` is
  false.
- `ResourceNotFoundException` from `StartQuery` (the log group doesn't exist yet) → empty `ResourceUsage`. The only
  error caught, and only that code: matched on `ClientError.response["Error"]["Code"]`.
- Events without `function_name`, or the layer off, simply match nothing → empty result.

### `lambda` host (`hosts/aws.py`)

```python
clients = AwsClients()
sqs = SqsTransportCollector(clients, settle_window_s=60)
traces = CloudWatchLogsTraceCollector(clients)
concurrent = CloudWatchMetricScalingInfoFetcher(clients, "AWS/Lambda", "ConcurrentExecutions", "FunctionName")
lambda_insights = LambdaInsightsResourceFetcher(clients)
report_memory = LambdaReportMemoryResourceFetcher(clients)
# Written, not bound: LambdaLogStreamsScalingInfoFetcher(clients) can replace or join `concurrent` in cooldown_checks /
# after_step once R1/R2 favour it; it gives "running" per tier, so validate() accepts it there.

HOSTS: dict[str, Host] = {
    "lambda": Host(
        platform="aws",
        fetchers=StageFetchers(
            during_step=[sqs],
            cooldown_checks=[sqs, concurrent],
            after_step=[traces, concurrent, lambda_insights, report_memory],
            after_all_steps=[],
            after_teardown=[],          # Cost Explorer comes with #916
        ),
    ),
}
```

- No `poll_interval_s` passed: `sqs` takes `fetchers.sqs.poll_interval_s` or `fetchers.default` from `ak-bench.yaml`.
- `registry.py`: `from ak_bench.hosts import aws`; `_BUILTINS: ClassVar[dict[str, Host]] = {**aws.HOSTS}`; the
  docstring drops "ecs / lambda are added by the AWS issues" for "ecs comes with #915".
- Import order is safe: `hosts/aws.py` → `fetchers/...` → `fetchers/core/info_fetcher.py` → `hosts/host.py`, which
  imports no registry (`hosts/host.py:6-7`).

### Consumer changes

- **`load/driver/ws_complete.py:48`:** the sent frame becomes
  `{"route": "chat", "request_id": request_id, "body": {"session_id": session_id, "prompt": prompt}}`. `chat` is a
  class constant `CHAT_ROUTE = "chat"` with a one-line comment (API Gateway routes on `$request.body.route`; every
  deployment folder keeps AK's default `ws_chat_route`). Nothing else in the driver changes.
- **`tests/mocks/ws_server.py`:** a frame whose `route` isn't `"chat"` gets API Gateway's `$default` answer
  (`{"status": "FAILED", "message": "Route '<route>' not found"}`, `ws_lambda.py:337`, plus `"type": "SYSTEM_RESPONSE"`)
  and no `CHAT_QUEUED` or reply, and is counted in a new `misrouted` counter. So a driver that drops the route fails
  every driver and load test, not only the shape test.
- **Unchanged:** `run/`, `results/`, `fetchers/core/`, `load/` (other than the frame), `ak-py/`, `ak-deployment/`.

### Config changes

- **`AKConfig`:** none. The folder sets existing keys through `AK_*` env vars: `AK_EXECUTION__QUEUES__TYPE=sqs`
  (`_QueuesConfig.type` is mandatory once the module injects queue URLs, `core/config.py:849-857`),
  `AK_SECRET__PROVIDER__TYPE=aws_ssm` (`_SecretProviderConfig.type`, `:1407`), and `AK_SECRET__PREFIX` on the
  connection handler only (the module sets it on the other three, `modules/agent-runner/main.tf:356-357`).
  `app/config.yaml` is unchanged.
- **`ak-bench.yaml`:** no new keys. `host_settings.lambda.lambda_insights` already passes through to `deploy.sh`
  unchecked (`run/commands.py:108-109`); the folder now validates it.
- **`ak-bench.example.yaml`:** the `aws.ecs_api` block (`:25-26`) is removed; `fetchers.sqs` stays (it is a `lambda`
  fetcher name, so `Deploy.check` accepts it, `run/commands.py:95`).
- **`benchmarks/pyproject.toml`:** `"boto3>=1.41.4,<2.0.0"` in `dependencies` (same range as `agentkernel[aws]`,
  `benchmarks/uv.lock` shows `boto3>=1.41.4,<2.0.0` under the `aws` extra); then `uv lock`.

### Behavioural changes

1. **Every WebSocket frame the harness sends carries `"route": "chat"`** (intentional: without it API Gateway sends
   it to `$default`, which doesn't enqueue). On the shared WebSocket handler (ECS / Kubernetes) a missing route and
   `chat` are handled the same (`pipeline/ws/handler.py:241-242`), so no host's behaviour changes there.
2. **The mock WebSocket server refuses frames without the chat route** (intentional: it is the test of (1)).
3. **`HostRegistry.names()` returns `["lambda"]`** instead of `[]`; `ak-bench run` with no `--host` and no `hosts`
   in the config now deploys `lambda` (intentional: first built-in host). The unknown-host error lists `lambda`.
4. **`ak-bench.example.yaml` no longer configures `aws.ecs_api`** (intentional: the example deploys `lambda`).

**Non-changes:** the `deployment.json` / `state.json` / CSV layouts; the script contract; `InfoFetcher` and family
signatures; `app/` code and `config.yaml`; every `ak-py` and `ak-deployment` file.

## Error handling

| Failure | Where it surfaces |
|---|---|
| Bad deployment id, region unset, unknown / non-boolean `host_settings.lambda` key, region not in the layer map, delay rule broken, `OPENAI_API_KEY` missing for a real-agent run | `deploy_inputs.py` prints one line naming the input and the rule, exit 2 → `deploy.sh` fails → harness logs `ScriptFailed` and runs `destroy.sh`, which exits 0 (no tfvars) |
| Packaging fails (no wheel for the platform, `uv` missing) | `deploy.sh` exits non-zero; `destroy.sh` finds tfvars, makes the placeholder zip, destroys an empty state |
| `terraform apply` fails part-way | `destroy.sh` destroys what the state holds |
| Ctrl-C during deploy | harness runs nothing; `finish` later runs `destroy.sh` with the same inputs from `state.json` |
| `destroy.sh` fails | harness logs "resources may be left running" (`run/commands.py:80-82`) |
| Concurrent `destroy.sh` on a running `deploy.sh` | the S3 state lock (`use_lockfile`) makes the second Terraform command fail; nothing is changed twice |
| Any SDK error in a fetcher (credentials, throttling, missing permission) | raised; `FetcherInvoker` logs `fetcher <name> in <list> failed: ...` and the columns stay empty (`run/fetcher_invoker.py:19-39`) |
| Logs Insights query `Failed` / `Cancelled` / `Timeout` | `RuntimeError` → same as above |
| Row limit on a range that can't be split | `LogsInsightsLimitError` → same as above |
| `/aws/lambda-insights` doesn't exist | `aws.lambda_insights` returns no samples (the one caught error) |
| `deployment.settings` without `region` (old or hand-written state) | `KeyError` → logged as a fetcher failure |
| No credentials / region at import time | none: `AwsClients` makes no client until a fetcher runs |

**Concurrency:** `AwsClients.get` is lock-guarded; boto3 clients are shared across threads (thread-safe per boto3).
A `during_step` poll of `sqs` and the cool-down's `sqs` / `concurrent` reads can run at once; every fetcher keeps
per-call state in locals only. `LogsInsights` / `MetricData` objects are created per `fetch()` call.

**Per-operation cost:** `sqs` makes 2 `GetQueueAttributes` per poll (each `poll_interval_s`, default 5 s) and per
cool-down poll. Each after-step read runs one Logs Insights query for traces, 3 for REPORT memory and 1 for Lambda
Insights (more when split), billed per GB scanned; one `GetMetricData` per `concurrent` read. Accepted: record and
report only; the first-run check measures the trace split for the 1000 step.

## Testing

All cloud-free; `cd benchmarks && uv run pytest -q` and `uv run ruff check . && uv run ruff format --check .`.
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
| `tests/fetchers/aws/transport/test_aws_transport_sqs.py` | both queues read by URL; attributes → ints, `waiting` = visible + delayed, `in_flight` = not visible; one sample per queue at `end`; `is_settled()` true only when every count of both queues is 0 (visible, delayed, in flight); empty `queues` → no call |
| `tests/fetchers/aws/trace/test_aws_trace_cloudwatch_logs.py` | parsing via `TraceLine`, non-trace lines skipped, all log groups in one query, earliest stage kept for a repeated stage, line timestamp used (not `@timestamp`) |
| `tests/fetchers/aws/scaling/test_aws_scaling_cloudwatch_metric.py` | period-end `ts`; missing minute → 0 once older than `metric_delay_s`; newer minutes left out; short read moved back; idle lookback → zeros; one query per tier with `FunctionName`; a datapoint off the grid raises; empty `resources` → no samples and no call; `name == "aws.cloudwatch_metric.ConcurrentExecutions"`; `is_settled` through the base |
| `tests/fetchers/aws/scaling/test_aws_scaling_lambda_log_streams.py` | rows per bin = running count; the same missing-period cases with `log_delay_s`; `period_s=120` queries `bin(2m)`; a bin off the grid raises; `period_s` 30, 90 and 3660 refused |
| `tests/fetchers/aws/resources/test_aws_resources_lambda_report_memory.py` | `mem_mb` = value ÷ 10⁶, `mem_pct` maths for max and avg, bin-end `ts`, worker = log stream, `fetch_and_store` writes `resource-usage.csv` |
| `tests/fetchers/aws/resources/test_aws_resources_lambda_insights.py` | per-stream grouping; `per_log_stream=False` drops `@logStream` from the query and gives `worker=None`; `function_name` → tier; no rows → empty; `ResourceNotFoundException` → empty; another `ClientError` raises |
| `tests/hosts/test_aws_hosts.py` | `HostRegistry.get("lambda")` passes `validate()`; per list, the fetcher names equal the design table in order; no two distinct fetcher objects share a name; importing `ak_bench.hosts.aws` with `AWS_REGION` / credentials unset works |
| `tests/deploy/test_lambda_deploy_inputs.py` | `DeployInputs` loaded from the folder by path (`importlib.util.spec_from_file_location`): 45-char id accepted, 46 refused, `_` refused; region fallback and missing region; unknown host setting refused; string `"false"` refused; region not in map refused only with Insights on; delay rule at 5.9 / 6.0; real agent without `OPENAI_API_KEY` refused; tfvars has no secret |

Changed tests:

- `tests/load/test_ws_complete_driver.py:34`: the expected frame gains `"route": "chat"`; a new case drives the mock
  server with a route-less frame and asserts the `$default` reply and `misrouted == 1`.
- `tests/test_registries.py`:
  - `:13-16` `test_unknown_host_lists_builtins`: expected message `built-ins: lambda, mock`.
  - `:19-21` `test_unknown_host_with_no_builtins`: patches `_BUILTINS` to `{}` with `monkeypatch.setattr`, so the
    `(none)` branch is still covered.
  - `:28` `test_get_returns_validated_host`: `names() == ["lambda", "mock"]` (also changed by the new built-in, though
    the design names only `:13` and `:19`).

Not tested in CI: `deploy.sh` / `destroy.sh` / Terraform (cloud). The by-hand acceptance run in the design covers
them, plus the first-run checks (zip size, the Logs Insights split and `@timestamp` filter, teardown completeness, the
`docker` provider without a daemon, the 128 MB request handler, R1-R4).
