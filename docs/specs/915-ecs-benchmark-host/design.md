# #915: AWS ECS benchmark host (`ecs`, WebSocket)

- **Issues:** #915
- **Status:** Approved
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.
- **Length:** a deployment folder, four fetchers and a module change, plus the code facts behind DD1–DD5.

This adds the second real host to `ak-bench`: `ecs`. It has three parts:

1. A deployment folder that runs the benchmark app on ECS Fargate + SQS in queue mode.
2. The ECS fetchers that read worker counts and CPU / memory.
3. The `ecs` entry in the host registry.

Everything else is reused: the #912 harness, plus the shared AWS code from #914 (SQS queue depth, the CloudWatch Logs
trace fetcher, Cost Explorer, and the boto3 / Logs Insights / `GetMetricData` helpers). The system design is
`docs/specs/786-benchmark-system/design.md`. This document cites it and doesn't repeat it. The sibling host's design
is `docs/specs/914-lambda-ws-complete-host/design.md`. Where nothing here says otherwise, ECS does what Lambda does.

How a request flows, and what each bound fetcher reads:

```mermaid
flowchart LR
  C[clients] --> GW[API Gateway WebSocket] --> LB[VPC Link → NLB → ALB] --> RS[rest_service tier]
  RS --> IQ[(input queue)] --> RN[runner tier] --> OQ[(output queue)] --> RS
  RS -. replies .-> GW
  F1[sqs] -.-> IQ & OQ
  F2[aws.ecs_api] -.-> RS & RN
  F3[trace + Container Insights] -.-> L[(CloudWatch Logs)]
```

## Motivation

The issue gives the goal. These are the facts found in the code while designing; each one led to a decision below.

- **There is no ECS host yet.** `HostRegistry._BUILTINS` holds only `lambda` (`benchmark/ak_bench/hosts/aws.py:21-34`),
  and `benchmark/app/deploy/` has only `aws/lambda/`.
- **Only one fetcher per family per host.** Since 2026-12-07, `FetcherSchedule.validate()` refuses two fetchers of the
  same family (`benchmark/ak_bench/fetchers/core/fetcher_schedule.py:36-43`). ECS has two scaling fetchers and two
  resource fetchers, so only one of each is bound (DD1).
- **Late data is read once, at the end of the run.** Since 2026-12-06, Lambda reads every late source in
  `after_all_steps` (`hosts/aws.py:30`), so a run waits once instead of once per step. ECS does the same (DD2).
- **No released version can run the bench today** (DD3).
  - `agentkernel` 0.10.2 (the app's pin, `benchmark/app/pyproject.toml:8`) was tagged on 2026-11-20. It refuses
    `logging.ak.level: TRACE` (`git show v0.10.2:ak-py/src/agentkernel/core/config.py:879`), because trace logging
    (#1002) landed on 2026-12-01.
  - The latest `yaalalabs/ak-containerized/aws` module, 0.10.2, only knows `execution_mode = "async"`. Since #1045,
    ak-py refuses that name, so `--build-ak-local` fails too. The Lambda folder has the same problem
    (`benchmark/app/deploy/aws/lambda/websocket/README.md:51-53`).
- **Fargate tasks won't carry the run tag** (DD4). Neither ECS service sets `propagate_tags`: the agent runner's
  `aws_ecs_service` has none (`ak-deployment/ak-aws/containerized/modules/agent-runner/main.tf:368-386`), and the
  rest service module's default is `null` (`terraform-aws-modules/ecs` 6.10.0, `modules/service/variables.tf:250-254`).
  ECS copies tags onto a task only when `propagateTags` is set when the task is created, and Cost Explorer needs it
  ([ECS tagging troubleshooting](https://aws.amazon.com/premiumsupport/knowledge-center/ecs-troubleshoot-tagging-tasks/),
  [`AWS::ECS::Service`](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-ecs-service.html)).
  Without it, the Fargate compute (the biggest cost) is missing from `cost.aws.cost_explorer.csv`.
- **The default deployment id is too long for the module's resource names** (DD5). The id is 30 characters
  (`20261127T101500Z-ecs-websocket`, run id format `benchmark/ak_bench/run/commands.py:67`), more with `--run-id`. The
  module names resources after `prefix`:
  - the ALB `<prefix>-alb`, the target groups `<prefix>-tg` and `<prefix>-nlb-tg`
    (`modules/rest-service/main.tf:233,244,287`). AWS allows at most 32 characters for these names
    ([CreateTargetGroup](https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_CreateTargetGroup.html),
    [create-load-balancer](https://docs.aws.amazon.com/cli/latest/reference/elbv2/create-load-balancer.html)), so the
    prefix must be at most 25 (`-nlb-tg` takes 7);
  - the rest service's IAM roles use `name_prefix = "<prefix>-service-"` (`terraform-aws-modules/ecs` service module,
    `main.tf:1080,1245`). IAM role names are at most 64 characters and the provider adds a 26-character suffix to a
    `name_prefix`, so 38 are left: the AWS provider refuses a longer one with "expected length of name_prefix to be
    in the range (1 - 38)" ([terraform-aws-eks #2555](https://github.com/terraform-aws-modules/terraform-aws-eks/issues/2555)).
    The 25-character limit above keeps it
    at 34 anyway.
- **The module already has most of what's needed** (`ak-deployment/ak-aws/containerized/`):
  - queue mode, the WebSocket modes and `scaling_config` (`variables.tf:289,295,427-453`);
  - target tracking on `BacklogPerTask`, published by a Lambda every minute (`modules/agent-runner/main.tf:390-623`);
  - `ssm_enabled` grants `/ak/<prefix>/*` read access and sets `AK_SECRET__PREFIX` on **both** services
    (`modules/agent-runner/main.tf:34-36,283-306`, `modules/rest-service/main.tf:28-30,166-178`). So unlike Lambda,
    no extra SSM grant is needed;
  - Container Insights is on: the cluster module defaults `cluster_setting` to `containerInsights = enabled`, and
    `rest_service.tf:72-79` doesn't override it (default checked in the module's 6.10.0 copy,
    `modules/cluster/variables.tf:66-77`);
  - the queues are always FIFO (`modules/queues/main.tf:13,45`);
  - there is no output for the cluster name or the log groups. The cluster name is `prefix` (`rest_service.tf:76`). The
    runner logs to `/ecs/<prefix>-agent-runner` (`modules/agent-runner/main.tf:327`). The rest service's
    `log_configuration` (`modules/rest-service/main.tf:422-429`) is ignored, because the `terraform-aws-modules/ecs`
    6.10.0 container definition reads `logConfiguration` (`modules/service/variables.tf:548`). So the rest service logs
    to the module default `/aws/ecs/<prefix>-service/<prefix>-app`, not `/ecs/<prefix>`.
- **The ECS trace points exist** (#911): `REQUEST_HANDLER_START` and `INPUT_ENQUEUED` in the containerized WebSocket
  API (`ak-py/src/agentkernel/deployment/aws/containerized/core/api/websocket_api.py:354,379`), the agent runner stages
  in `pipeline/agent_runner.py:133-142`, and `OUTPUT_RECEIVED` / `RESPONSE_DELIVERED` in
  `pipeline/response_handler.py`.
- **The rest service is two tiers in one.** In WebSocket queue mode it handles `$connect` and the chat frames, and it
  also consumes the output queue and pushes the replies (`rest_service.tf:59-65`). So its log group has four trace
  stages, and the runner's has the rest.

## Design decisions

- **DD1: One fetcher per family. `aws.ecs_api` and `aws.ecs_container_insights` are bound; the other two are written
  but not bound** (decided 2026-12-13).
  - Chosen: bind `aws.ecs_api` (scaling; the cool-down check needs its `running` count) and `aws.ecs_container_insights`
    (per-task CPU / memory, so percentiles across tasks). Write `aws.ecs_scaling_activities` and
    `aws.ecs_service_metrics` too, tested, with a comment in `hosts/aws.py` on how to swap them in, like Lambda's spares.
  - Rejected: relax the rule for the scaling and resource families (their columns carry the fetcher name). That's a
    harness change against a rule decided a week ago.
  - Effect: R1's "which fetcher" half is settled; its parse check is done by hand (see Check on the first runs).
  - If R5 shows no `Type = "Task"` events for Fargate tasks, `aws.ecs_service_metrics` replaces Container Insights.

- **DD2: Late fetchers go in `after_all_steps`, not `after_step`.**
  - Chosen: the trace fetcher and `aws.ecs_container_insights` are read per step by `after-all-steps`. `after_step` is
    empty, so steps run back to back with no per-step wait.
  - Rejected: `after_step` with `after_step_wait_s: 300`, as first planned (it adds 5 min to each of the 8 steps).
  - Why: the same decision Lambda made on 2026-12-06. Both sources keep their data far longer than a run.
  - ECS runs set `step_run.after_all_steps_wait_s` to at least 300 s (CloudWatch Logs ingestion lag, R3).

- **DD3: Use the in-repo module by local path, and require `--build-ak-local`, as the Lambda folder does**
  (decided 2026-12-13, changed the same day).
  - Chosen: `main.tf` uses `ak-deployment/ak-aws/containerized` by relative path, and `deploy.sh` stops without
    `AK_BENCH_BUILD_AK_LOCAL=true`, both as in `lambda/websocket/` (`main.tf:60-61`, `deploy.sh:55-57`). The app pin
    stays at 0.10.2.
  - Rejected: wait for the next registry release of the module and `agentkernel` (the first real run, and D1-D5, D9
    and D10 with it, could only happen after this issue's module change was merged and released).
  - Effect: every done item, the first real run included, is checked before merge.
  - Later, out of this issue: once a release has `execution_mode = "websocket"`, `TRACE` and DD4's `propagate_tags`,
    the maintainer moves both folders and the app pin to it by hand.

- **DD4: Fargate tasks get the run tag through the module: `propagate_tags = "SERVICE"`** (decided 2026-12-13).
  - Chosen: set it on both ECS services in `ak-deployment/ak-aws/containerized` (the agent runner's `aws_ecs_service`
    and the rest service's `ecs_service` module call). Each task then carries the service's tags, including the
    `default_tags` the folder sets.
  - Rejected: `aws ecs update-service --propagate-tags` in `deploy.sh` (drifts from the Terraform state); accepting
    untagged tasks (the billed cost would miss Fargate compute).
  - Why it's safe for every module user: tags cost nothing, and a normal app just gets its service tags on its tasks.

- **DD5: Resource names use a short hash of the deployment id, not the id itself.**
  - Chosen: Terraform `prefix` = `akb-` + the first 12 hex characters of the SHA-256 of `AK_BENCH_DEPLOYMENT_ID`
    (16 characters). The run tag, the Terraform state key and `deployment.json` keep the full id. The prefix is
    recorded in `settings`.
  - Rejected: the lowercased id, as on Lambda (30 characters breaks the 32-character load balancer and target
    group names, see Motivation); cutting the id short (two runs could get the same names).

- **DD6: ECS creates the Container Insights log group; `destroy.sh` deletes it** (decided 2026-12-13).
  - Chosen: ECS creates `/aws/ecs/containerinsights/<cluster>/performance` itself on its first write. It carries no
    run tag (its ingestion cost is a fixed allocation under R7). Terraform doesn't own it, so `destroy.sh` deletes it
    with the AWS CLI after `terraform destroy`.
  - Rejected: create it in Terraform (tagged, deleted at `finish`); not worth the extra resource. Leaving it behind
    after teardown.
  - Why a wait and a second check: users report ECS still flushes buffered metrics after the cluster is deleted and
    recreates the group, once 94 s after it was deleted
    ([infrahouse PR #34](https://github.com/infrahouse/terraform-aws-github-backup/pull/34),
    [deors #74](https://github.com/deors/workshop-platform-eng/issues/74)). No AWS page states it; checked on the
    first teardown.
  - `after-all-steps` reads the group before `finish`, so deleting it at teardown loses nothing.

- **DD7: Log groups and task families are read from the deployed task definitions.**
  - Chosen: after `terraform apply`, `deploy.sh` reads each service's current task definition and takes its `family`
    and `logConfiguration.options.awslogs-group` (the AWS CLI is already a prerequisite of the Lambda folder).
  - Rejected: building `/ecs/<prefix>...` names in the folder (breaks silently if the module renames them, as #786
    warns).

- **DD8: The same queue settings as Lambda, set explicitly.**
  - Chosen: input visibility timeout 360 s, output 300 s, retention 300 s on both queues, batch size 10, no DLQ.
  - Why: results from the two hosts are compared side by side, so the queues behave the same.
  - On ECS, each consumer thread takes up to 10 messages and handles them one after another. So the last one waits
    for the nine before it, and `batch_size × max agent delay` must stay under the input visibility timeout, or the
    message comes back and runs twice. A Terraform variable check refuses `10 × AK_BENCH_MOCK_AGENT_MAX_DELAY_S ≥ 360`
    (the same kind of check as Lambda's).

- **DD9: The worker sizes and scaling settings are AK's defaults, written out explicitly, except a 60 s scale-in
  cooldown.**
  - Chosen: runner 512 CPU units / 1024 MiB, rest service 256 / 512 with `desired_count = 1`; `scaling_config` enabled,
    `min_count = 1`, `max_count = 10`, `backlog_target = 10`, `scale_in_cooldown = 60`, `scale_out_cooldown = 30`.
  - Why: the bench measures AK as users deploy it. Writing every value out means a change to AK's defaults doesn't
    change the benchmark silently (as on Lambda).
  - `scale_in_cooldown` is 60 s, not AK's 120 s (decided 2026-12-13): the wait between two scale-ins halves, so a
    one-task-at-a-time 10 → 1 scale-in takes about 15 + 9 × 1 = 24 min and fits the 30 min maximum cool-down. The
    bench scales in faster than a default AK deployment; scale-out is unchanged.
  - No `host_settings.ecs` keys in phase 1 (the harness's `max_cooldown_s` aside). Unknown keys are ignored, as on
    Lambda.
  - The rest service autoscales too (found 2026-12-13, kept and tracked): the module leaves `terraform-aws-modules/ecs`'s
    service autoscaling on (`enable_autoscaling = true` in 6.10.0) and has no input for it. So it runs 1 to 10 tasks,
    with target tracking on `ECSServiceAverageCPUUtilization` and on `ECSServiceAverageMemoryUtilization` (75%,
    scale-in cooldown 300 s, scale-out 60 s). The bench keeps it, as AK deploys it, and tracks it like the runner:
    `aws.ecs_api` reads its desired and running counts, the cool-down waits for it to scale back in, Container
    Insights reads its tasks, and `deployment.json` records its autoscaling.

- **DD10: Two tiers, `rest_service` and `runner`, and `rest_service` is drawn first.**
  - Chosen: add `rest_service` to the front of `TIER_ORDER` (`benchmark/ak_bench/results/graphs/step_graphs.py:19`).
    A request enters there first.
  - Rejected: leave it to sort after `runner` as an unknown tier (the panels would read in the wrong order).

## Requirements

### Module change (`ak-deployment/ak-aws/containerized/`)

- Both ECS services set `propagate_tags = "SERVICE"` (DD4). Nothing else in the module changes.
- A changelog fragment for it (`changelog.d/915.changed.md`). The ECS folder uses it at once through the local
  path (DD3).

### Deployment folder `benchmark/app/deploy/aws/ecs/websocket/`

- **Files:** `main.tf`, `variables.tf`, `outputs.tf`, `providers.tf`, the committed `terraform.tfvars` (region
  `us-east-2`, as on Lambda), `deploy.sh`, `destroy.sh`, a shared `terraform_env.sh`, the two entry files, one
  `Dockerfile` per service, and a `README.md`.
- **Script contract** (`benchmark/app/deploy/README.md`): inputs only from the `AK_BENCH_*` variables and the caller's
  AWS environment; exit code 0 = done; `deploy.sh` writes `$AK_BENCH_OUTPUT/deployment.json`.
- **Same plumbing as the Lambda folder:**
  - Terraform state in the S3 backend the examples use, one key per deployment:
    `benchmarks/ecs-websocket/<AK_BENCH_DEPLOYMENT_ID>/terraform.tfstate`;
  - per-deployment working files under `$AK_BENCH_OUTPUT/ecs/` (`TF_DATA_DIR`, the build folders), so two deployments
    can run at once; a shared `TF_PLUGIN_CACHE_DIR`;
  - `aws` provider with `default_tags { ak-bench-run-id = <AK_BENCH_DEPLOYMENT_ID> }`, and a `docker` provider with ECR
    auth (the module builds and pushes both images). Deploy and destroy need a Docker daemon.
- **Module settings:** `queue_mode = true`, `execution_mode = "websocket"`, `ssm_enabled = true`;
  `create_redis_cluster`, `create_valkey_cluster`, `create_dynamodb_memory_table` = `false`;
  `enable_api_gateway_logs = false`; `ws_chat_route` left at its default (`chat`, which the driver sends).
- **Sizes, scaling and queues:** as in DD8 and DD9.
- **Images:** one per service, built for `linux/amd64` from `python:3.12-slim`, like the
  `openai-websocket-scalable` example.
  - Rest service: `rest_service.py` (`AWSWebsocketAPI.run()`), `identity.py`, `config.yaml`; installs a new
    `rest_service` extra in `benchmark/app/pyproject.toml` (`agentkernel[aws,api]`).
  - Agent runner: `agent_runner.py` (`import agent` first, then `AgentRunner.run`), `agent.py`, `mock_agent.py`,
    `identity.py`, `config.yaml`; installs the existing `agent_runner` extra.
  - `agentkernel` is a fresh wheel from `ak-py/` (`AK_BENCH_BUILD_AK_LOCAL=true`, required for now, DD3).
    `deploy.sh` fails if an image's `agentkernel` folder differs from `ak-py/src/agentkernel`.
- **AK configuration set by the folder** (environment variables on both services, none of them a secret):
  `AK_EXECUTION__QUEUES__TYPE=sqs`, `AK_SECRET__PROVIDER__TYPE=aws_ssm`. Everything else comes from
  `benchmark/app/config.yaml` (`session.type: in_memory`, `logging.ak.level: TRACE`, `execution.mode: websocket`,
  `identity.provider`).
- **Auth secret:** a Terraform `aws_ssm_parameter` `SecureString` at `/ak/<prefix>/ak_bench_auth_secret`, its value
  from `AK_BENCH_AUTH_SECRET` (`TF_VAR_*`, never written to a file). Both services read it through the module's
  `ssm_enabled` grant. No component has an `AK_BENCH_AUTH_SECRET` environment variable.
- **Mock agent:** when both delay inputs are set, they go unchanged into the shared `environment_variables`, so both
  services get them (only the runner reads them). When they aren't set, none is set, and `deploy.sh` requires
  `OPENAI_API_KEY` in the caller's shell, which becomes the `SecureString` `/ak/<prefix>/openai_api_key`.
- **Names:** `prefix` from DD5. Cluster name = `prefix`.
- **Container Insights log group:** none created by the folder; `destroy.sh` deletes the one ECS creates (DD6).
- **`deployment.json`** (from the Terraform outputs, plus the log groups from DD7):
  - `endpoint`: `websocket_api_endpoint_url` + `/` + `websocket_api_stage_name` (the URL output has no stage, as on
    Lambda);
  - `resources`: per tier `{"cluster": ..., "service": ..., "task_family": ...}`, for `rest_service` and `runner`
    (`task_family` read from the same task definition as the log group, DD7);
  - `queues`: `{"input": {"url": ...}, "output": {"url": ...}}`;
  - `logs`: `{"rest_service": <its awslogs-group>, "runner": <its awslogs-group>}`;
  - `settings`:
    - `region`, `name_prefix`;
    - `tiers.<tier>`: `cpu_units`, `memory_mib`, `min_workers`, `max_workers`, and for `runner`
      `autoscaling: {"metric": "BacklogPerTask", "backlog_target", "scale_in_cooldown_s", "scale_out_cooldown_s"}`
      (`rest_service`: min 1, max 10, `autoscaling: {"metric": "ECSServiceAverageCPUUtilization and
      ECSServiceAverageMemoryUtilization", "target_pct": 75, "scale_in_cooldown_s": 300, "scale_out_cooldown_s": 60}`,
      the upstream module's defaults, DD9);
    - `transport`: `{"type": "sqs", "fifo": true, "batch_size": 10, "visibility_timeout_s": {"input": 360,
      "output": 300}, "retention_s": 300}`;
    - `session_store`: `{"type": "in_memory"}`; `connection_store`: `{"type": "dynamodb"}` (the module's WebSocket
      connection table);
    - `resource_usage`: `{"container_insights": "enabled"}`;
    - `front_door`: `{"type": "api_gateway_websocket", "path": "VPC Link → NLB → ALB → rest_service"}`.
- **`destroy.sh`:** `terraform init` with the deployment's state key, then `terraform destroy` (a placeholder secret
  when `AK_BENCH_AUTH_SECRET` is empty). It copes with a partial deploy (missing image folders get empty placeholders)
  and never reads `deployment.json`.
  - Then it deletes the Container Insights log group (DD6): wait 180 s, `aws logs delete-log-group` (cluster name =
    `prefix`, worked out from `AK_BENCH_DEPLOYMENT_ID` as in DD5; "not found" is ignored), wait 120 s, and delete it
    again if it came back. Any other error fails the script.

### ECS fetchers

All four take the shared `AwsClients` and read the region from `deployment.settings["region"]`. One `fetch()` covers
every tier in `deployment.resources`. Errors raise; `FetcherInvoker` logs them and the columns stay empty.

- **`EcsApiScalingInfoFetcher`** (`aws.ecs_api`, `fetchers/aws/scaling/ecs_api.py`), **bound**:
  - one `DescribeServices` call per cluster (both tiers share one; a call takes up to 10 services,
    [DescribeServices](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_DescribeServices.html)), no
    `DescribeTasks`;
  - returns a `desired` (`desiredCount`) and a `running` (`runningCount`) sample per tier, stamped with the time of
    the read; `count_types = {"desired", "running"}`;
  - a service missing from the answer (`failures`) raises, naming the tier.
- **`EcsContainerInsightsResourceFetcher`** (`aws.ecs_container_insights`, `fetchers/aws/resources/ecs_container_insights.py`),
  **bound**:
  - one Logs Insights query over `/aws/ecs/containerinsights/<cluster>/performance` through the shared `LogsInsights`
    helper (so a big step splits its time range): `filter Type = "Task"`, with fields `TaskId`,
    `TaskDefinitionFamily`, `CpuUtilized`, `CpuReserved`, `MemoryUtilized`, `MemoryReserved`, `Timestamp`;
  - the tier comes from `TaskDefinitionFamily`, matched against `resources.<tier>.task_family`. AWS's `Type = "Task"`
    event has no `ServiceName` field
    ([performance log events](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Container-Insights-reference-performance-logs-ECS.html));
    an event of another family is skipped; `worker` = `TaskId`;
  - records `cpu_pct = CpuUtilized / CpuReserved × 100`, `mem_pct = MemoryUtilized / MemoryReserved × 100` and
    `mem_mb = MemoryUtilized × 1024² / 10⁶` (AWS gives MiB; converted to MB, the unit Lambda's `mem_mb` uses, so the
    two hosts compare side by side), each with `stat = "value"`;
  - `period_s = 60`; `ts` = the end of the minute the event covers (R5 confirms whether `Timestamp` is its start or its
    end);
  - no events (Container Insights off) gives empty columns, and the read's progress line shows 0 samples. A missing log
    group raises, so the run log gets an `ERROR` and the run carries on (D7).
- **`EcsScalingActivitiesScalingInfoFetcher`** (`aws.ecs_scaling_activities`, `fetchers/aws/scaling/ecs_scaling_activities.py`),
  **written, not bound**:
  - Application Auto Scaling `DescribeScalingActivities` (`ServiceNamespace = ecs`, `ResourceId =
    service/<cluster>/<service>`), every page, per tier; a tier without autoscaling has no activities;
  - one `desired` sample per activity whose `StartTime` is in the step, at its `StartTime`, with N taken from the
    `Description` "Setting desired count to N." (AWS's ECS example,
    [scaling activities](https://docs.aws.amazon.com/autoscaling/application/userguide/application-auto-scaling-scaling-activities.html));
  - an activity whose description doesn't match, or whose `StatusCode` is `Failed` (the count wasn't set), gives no
    sample and an entry in `ScalingInfo.errors`;
  - `count_types = {"desired"}`, so it can't be in `cooldown_checks`.
- **`CloudWatchMetricResourceFetcher`** (`fetchers/aws/resources/cloudwatch_metric.py`), generic, **written, not
  bound**; set up as `aws.ecs_service_metrics`:
  - constructor parameters: `name`, `namespace`, `metrics` (CloudWatch metric name → `cpu_pct` / `mem_pct`), the
    dimensions per tier, `period_s` (60) and `metric_delay_s`;
  - for ECS: `AWS/ECS` `CPUUtilization` and `MemoryUtilization`, dimensions `ClusterName` + `ServiceName`, statistics
    `Minimum` / `Average` / `Maximum` → `stat` `min` / `avg` / `max`, `worker = None`;
  - all queries in one `GetMetricData` call through the shared `MetricData` helper; `ts` = the end of each minute;
    minutes newer than `metric_delay_s` aren't returned (the shared `DelayedPeriods` rule).

### `ecs` host (`benchmark/ak_bench/hosts/aws.py`)

- Added to `HOSTS` next to `lambda`, sharing the same `sqs`, trace and cost objects:

  | List | Fetchers, in order |
  |---|---|
  | `during_step` | `aws.ecs_api`, `sqs` |
  | `cooldown_checks` | `sqs` (`settle_window_s = 60`), then `aws.ecs_api`: requests → queues → workers |
  | `after_step` | none |
  | `after_all_steps` | trace, `aws.ecs_container_insights` (per step) |
  | `after_teardown` | `aws.cost_explorer` |

- The step's cool-down ends once every request settled, both queues were empty in every poll of the last 60 s, and
  every tier's running count is back at its starting count and equals its desired count. Checking desired too stops a
  late scale-out from ending the step early: the runner's backlog metric is published once a minute and CloudWatch
  lags, so the alarm can raise desired after the queues are empty, and running stays at its starting count while the
  new tasks start (Fargate takes about 30-60 s).
- A comment in the bundle says how to swap in `aws.ecs_scaling_activities` or `aws.ecs_service_metrics` (DD1).
- Importing `hosts/aws.py` still makes no cloud call.

### Harness, config and docs

- `TIER_ORDER` starts with `rest_service` (DD10). No other harness change.
- `step_run.max_cooldown_s` default goes from 2700 to 1800 (30 min, decided 2026-12-13): `config.py`, the
  `benchmark/README.md` table and diagram, and `ak-bench.example.yaml`. ECS needs no `host_settings.ecs.max_cooldown_s`.
- `benchmark/ak-bench.example.yaml`: `fetchers.aws.ecs_api.poll_interval_s: 1` comes back (the gitignored
  `benchmark/ak-bench.yaml` uses 0, as for `sqs`; one `DescribeServices` call per read, under ECS's 20 per second).
  ECS scale-in is expected to take about 15–25 min: 15 one-minute datapoints below target, then `scale_in_cooldown`
  between activities. The 15 (and 3 to scale out) is widely cited but not on any AWS page; R6 reads the real alarms.
- Docs: `benchmark/README.md` (the `ecs` host, the harness caller's extra IAM permissions: `ecs:DescribeServices`,
  `application-autoscaling:DescribeScalingActivities`), `benchmark/app/deploy/README.md` (folder tree),
  `benchmark/app/README.md`, the folder's `README.md`, the `HostRegistry` docstring.
- ECS runs set `after_all_steps_wait_s ≥ 300` and keep the 30 min maximum cool-down.
- Dev skills: `ak-dev-bench-new-host` and `ak-dev-bench-new-fetcher` name `ecs` as the second reference host and
  `CloudWatchMetricResourceFetcher` as the generic metric fetcher.
- Changelog: `changelog.d/915.added.md` for the `ecs` host.
- #786 `design.md` gets DD1, DD2, DD4, DD5 and DD6, and the answered R checks after the first run.

### Tests (cloud-free, `benchmark/tests/`)

- Every fetcher, with `botocore.stub.Stubber` or a fake client:
  - `aws.ecs_api`: both tiers from one call, desired / running mapping, a missing service raises, `is_settled()`
    (the family base's start-count check, plus desired equals running per tier);
  - `aws.ecs_container_insights`: the maths, tier from `TaskDefinitionFamily`, other families skipped,
    worker = task id, no events → no samples, a missing log group raises;
  - `aws.ecs_scaling_activities`: parsing, paging, an unparseable description or a `Failed` activity → no sample + an error, activities
    outside the step left out, a tier without autoscaling;
  - `CloudWatchMetricResourceFetcher`: min / avg / max mapping, minute-end `ts`, late minutes left out.
- Host: `HostRegistry.get("ecs")` passes `validate()`; the lists hold the names above, in order.
- `tests/test_registries.py`: the built-in list includes `ecs`.
- The deployment folder isn't run in CI. The by-hand run (D9) checks it.

## Definition of done

The issue's checklist.

- [ ] **D1:** `ak-bench deploy --host ecs --mode websocket` deploys with the settings above and writes `deployment.json`
  and `run-metadata.json`; `ak-bench finish` tears it down.
- [ ] **D2:** Every resource the folder creates carries the `ak-bench-run-id` tag with the deployment id, the Fargate
  tasks included (DD4).
- [ ] **D3:** The auth secret is in SSM and in no component's environment, and the clients' signed tokens are accepted.
- [ ] **D4:** The agent runner autoscales (`scaling_config.enabled = true`, `min_count >= 1`), recorded in the run
  metadata.
- [ ] **D5:** `ak-bench step` on ECS (steady and burst), followed by `after-all-steps` and `plot`, writes every ECS
  column: queue depth for both queues, trace stages per request, `aws.ecs_api` desired and running counts per tier,
  and per-task CPU / memory from Container Insights.
- [ ] **D6:** The cool-down check runs `sqs` (both queues empty in every poll of the last 60 s), then `aws.ecs_api`
  (every tier back at its starting running count, with desired equal to running).
- [ ] **D7:** With Container Insights off or its log group missing, the `aws.ecs_container_insights` columns stay empty
  and the run carries on.
- [ ] **D8:** Cloud-free tests (stubbed SDK) for every fetcher in this issue, including the unparseable scaling
  activity description and the host's lists.
- [ ] **D9:** First real run done, with R1, R5, R6, R7 (for the ECS resources) and R9 answered in #786 `design.md`.
- [ ] **D10:** `post-run` about a day after `finish` writes `cost.aws.cost_explorer.csv` for the ECS deployment.
- [ ] **Standard items:** tests; `make lint-check-all`; docs; dev skills; bundled skills; changelog; example;
  migration note

## Non-goals

- Custom / estimated cost (#916).
- Lambda and the shared AWS fetchers (#914).
- Moving the ECS and Lambda folders and the app pin to the next registry releases (done by hand later, DD3).
- Other modes (`websocket_streaming`, `rest_polling`).
- The task metadata endpoint `/task/stats`, and Container Insights enhanced observability (only if R5 fails and the
  service metrics aren't enough).
- AK trace points (#911) and the harness (#912), apart from `TIER_ORDER` (DD10).
- Any `ak-deployment/` change other than `propagate_tags` (DD4).
- Changing the rest service's autoscaling. It keeps the upstream module's default (DD9), and its count is recorded.

## Open questions

None. Decided on 2026-12-13 with the maintainer: one fetcher per family (DD1), the in-repo module by local path
(DD3, changed the same day from the next registry release), and `propagate_tags` in the module (DD4).

## Check on the first runs

- **R1:** the "which fetcher" half is decided by DD1 (`aws.ecs_api` alone). The other half: call
  `aws.ecs_scaling_activities`' `fetch()` once by hand on the first run's deployment and check that "Setting desired
  count to N" parses on every activity; also read each activity's `StatusCode` and `StatusMessage`, to confirm that a `Successful` or
  `Unfulfilled` activity's N is a desired count that was set and a `Failed` one's was not (AWS documents
  neither).
- **R5:** `Type = "Task"` events exist for Fargate tasks (AWS's reference shows only an EC2 example), carry
  `TaskDefinitionFamily`, come once a minute, and whether `Timestamp` (epoch ms, on a whole minute) marks the minute's
  start or end. If the events are missing, swap in `aws.ecs_service_metrics`.
- **R6:** the CloudWatch alarms the target tracking policy creates still use 3 datapoints to scale out and 15 to scale
  in (after AWS's June 2026 faster-scaling change), and every step scales back in within the 30 min maximum
  (no `cooldown_max_reached = true`); if not, `host_settings.ecs.max_cooldown_s` is raised. The same for the rest
  service: whether a step scales it out, what its CPU / memory alarms use, and whether its scale-in (300 s cooldown)
  also ends within the 30 min.
- **R7:** the run tag reaches every billed ECS resource (Fargate tasks, NLB / ALB, VPC Link, the backlog Lambda).
  The Container Insights log group is untagged (DD6). Anything untagged is listed as a fixed allocation.
- **R9:** no ECS API throttling errors in the run log (`DescribeServices` back to back during the step with
  `poll_interval_s: 0`, plus every 10 s in the cool-down; ECS allows 20 per second).
- Teardown leaves nothing tagged with the deployment id, and the Container Insights log group is still gone a few
  minutes after `destroy.sh` ends (DD6).
