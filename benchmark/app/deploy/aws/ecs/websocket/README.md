# ecs websocket

The `ecs` host's deployment folder: deploys [the benchmark app](../../../../) on AWS ECS Fargate + SQS in queue mode,
with WebSocket (API Gateway) complete delivery, through the repo's own containerized module
([`ak-deployment/ak-aws/containerized`](../../../../../../ak-deployment/ak-aws/containerized/)). `ak-bench deploy --host
ecs` runs `deploy.sh`; `ak-bench finish` (or a failed deploy) runs `destroy.sh`. The script contract is in
[../README.md](../../../README.md).

## Prerequisites

- Terraform >= 1.11 (S3 native state locking), `uv`, `python3`, the AWS CLI, and a running Docker daemon (Terraform
  builds both services' images for `linux/amd64`, at deploy and destroy).
- AWS credentials (default chain) allowed to deploy the module (ECS, ECR, IAM, SQS, API Gateway, ELB, DynamoDB, VPC,
  SSM, CloudWatch Logs, Application Auto Scaling) and to read and write the state bucket
  `agent-kernel-terraform-state-bucket-dev` (ap-southeast-2); also `ecs:DescribeServices` and
  `ecs:DescribeTaskDefinition` (`deploy.sh`), `logs:DeleteLogGroup` (`destroy.sh`), and `logs:StartQuery` and
  `logs:GetQueryResults` (Logs Insights, `after-all-steps`) on both services' log groups and
  `/aws/ecs/containerinsights/<prefix>/performance`, and `sqs:GetQueueAttributes` (queue depth, `step`) on the input
  and output queues.
- `OPENAI_API_KEY` in the shell for a real-agent run (no `mock_agent` in `ak-bench.yaml`).
- For the billed cost (`post-run`): `ak-bench-run-id` activated once as a cost allocation tag in the billing /
  management account (Billing console → Cost allocation tags), and `ce:GetCostAndUsage` for the caller. Without the
  activation Cost Explorer's tag filter returns nothing. The key is listed there only once a resource has carried it
  (up to 24 hours after the first deploy), and costs show from activation on; for a deployment that ran before it,
  request a cost allocation tag backfill (up to 12 months back, one request per 24 hours).

## What it deploys

| Tier | ECS service | CPU units | Memory | Tasks |
|---|---|---|---|---|
| `rest_service` | the module's REST / IO service (`rest_service.py`: `AWSWebsocketAPI.run()`) | 256 | 512 MiB | 1 to 10 |
| `runner` | the module's agent runner (`agent_runner.py`: `AgentRunner.run()`) | 512 | 1024 MiB | 1 to 10 |

- `<prefix>` is `akb-` and the first 12 hex characters of the SHA-256 of `AK_BENCH_DEPLOYMENT_ID` (16 characters,
  [`terraform_env.sh`](terraform_env.sh)): the prefix of every resource name, the cluster name and the SSM prefix. The
  id itself is too long for the module's ALB and target group names (32 characters). The `ak-bench-run-id` tag every
  resource gets (provider `default_tags`, copied onto each task by the module's `propagate_tags`) keeps the id as
  given.
- The front door: API Gateway WebSocket → VPC Link → NLB → ALB → `rest_service`. The rest service authenticates
  `$connect`, puts chat frames on the input queue and pushes the replies from the output queue; the connections are
  kept in DynamoDB.
- The rest service starts with 1 task and scales on CPU and on memory (target 75%, 1 to 10 tasks, scale-in cooldown
  300 s, scale-out 60 s): the module leaves the upstream ECS service module's default autoscaling on, and has no
  input to change it.
- The runner scales on the module's `BacklogPerTask` metric (target 10 messages per task): min 1, max 10, scale-out
  cooldown 30 s, scale-in cooldown **60 s** (AK's default is 120 s; 60 s lets a 10 → 1 scale-in, one task at a
  time, fit the 30 min maximum cool-down). Every size and scaling value is written out in [`main.tf`](main.tf), so a
  change of AK's defaults doesn't change the benchmark silently.
- Queues (FIFO, the module's only kind): the same settings as the `lambda` folder, so the two hosts compare side by
  side: visibility timeout 360 s (input) and 300 s (output), retention 300 s, batch size 10, no DLQ.
- AK config on both services (environment, none secret): `AK_EXECUTION__QUEUES__TYPE=sqs`,
  `AK_SECRET__PROVIDER__TYPE=aws_ssm`; the module adds the queue URLs, the batch size, the execution mode,
  `AK_SECRET__PREFIX` and the connection table. Everything else comes from [`config.yaml`](../../../../config.yaml).
- The mock delays (`AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S`) go unchanged to both services; only the agent
  runner imports `agent.py` and reads them.
- Secrets: `AK_BENCH_AUTH_SECRET` as the SSM `SecureString` `/ak/<prefix>/ak_bench_auth_secret`, and for the real
  agent `OPENAI_API_KEY` as `/ak/<prefix>/openai_api_key`. They reach Terraform only as `TF_VAR_*`, are never set as
  an environment variable on a task, and are also kept in the Terraform state (encrypted S3 backend). The module's
  `ssm_enabled` grants both services `ssm:GetParameter` on `/ak/<prefix>/*`.
- One image per service. `deploy.sh` builds the folder `dist_<entry file>`: a `Dockerfile`
  ([rest service](Dockerfile.rest_service), [agent runner](Dockerfile.agent_runner); base `python:3.12-slim`) and
  `app/`, the service's extra from the app's [pyproject.toml](../../../../pyproject.toml) (`uv export --extra <entry
  file>`) installed as Python 3.12 x86_64 Linux wheels, with the app files. `agentkernel` is the PyPI release that
  file pins, or with `--build-ak-local` a wheel `deploy.sh` builds fresh from the `ak-py/` working tree (checked
  against `ak-py/src/agentkernel`; see the [contract](../../../README.md#rules)). Only the agent runner gets
  `agent.py` / `mock_agent.py` and the `openai` extra; only the rest service gets the `api` extra (FastAPI). The
  module builds each image and pushes it to its own ECR repository, which `terraform destroy` deletes with its
  images. `deploy.sh` prints each folder's size.
- `deploy.sh` waits until both services run their tasks (`aws ecs wait services-stable`, at most 10 min per service)
  before it writes `deployment.json`, so the first step starts from the running count.
- `deployment.json`: Terraform's `deployment` output ([outputs.tf](outputs.tf)), plus each tier's `task_family` and
  log group (`logs`), which `deploy.sh` reads from the deployed task definitions (`describe-services`, then
  `describe-task-definition`): the task definition is the only place that names the true log group.
- Container Insights is on for the cluster (the module's default). It gives the per-task CPU and memory
  (`aws.ecs_container_insights`).

## Settings and limits

- The region is in [terraform.tfvars](terraform.tfvars) (`us-east-2`); edit it to deploy elsewhere.
- There are no `host_settings.ecs` keys of the folder's own; any are ignored. `max_cooldown_s` there is the harness's.
- `batch_size 10 × mock_agent.max_delay` must stay under the 360 s input visibility timeout, so `max_delay` must be
  under 36 s; a larger one fails the plan. A consumer thread handles its 10 messages one after another, so a longer
  batch would make the last ones visible again and run them twice. A real agent has no such bound (recorded, not
  prevented).
- Network: by default the module creates a VPC, its subnets and the security groups, all removed by `destroy.sh`. To
  use an existing VPC, export these before `ak-bench deploy` (and keep them exported for `finish`):

  ```bash
  export TF_VAR_vpc_id=vpc-0abc...
  export TF_VAR_private_subnet_ids='["subnet-0aaa...","subnet-0bbb..."]'
  ```

  They go together (one alone fails the plan). The module still creates its security groups in that VPC. The subnets
  must reach SQS, SSM, ECR, DynamoDB, CloudWatch and API Gateway (`execute-api`, where the rest service posts the
  replies) through a NAT gateway or VPC endpoints. `deployment.json` records them
  under `settings.network` (`null` = created by the deployment).

There is no separate input check: bad inputs fail in Terraform or AWS, and `destroy.sh` removes anything created.

## Running a benchmark

From `benchmark/`, with an `ak-bench.yaml` there (`hosts: [ecs]`). Two settings matter for ECS:

- `step_run.after_all_steps_wait_s` at least 300, so Container Insights has written the last minutes;
- `step_run.max_cooldown_s` kept at its default 1800: ECS scale-in takes about 15–25 min, and each step's
  cool-down waits for it.

`--build-ak-local` is required for now: `main.tf` uses the repo's module by local path with
`execution_mode = "websocket"`, and `config.yaml` logs at `TRACE`, which the pinned PyPI release (0.10.2) doesn't
accept, so `deploy.sh` stops without it. Both go back to the published releases once one has them.

The step numbers below assume `load_steps: [1, 10]`. Stage by stage:

```bash
uv run ak-bench deploy --host ecs --mode websocket --build-ak-local   # last line printed: the deployment id
export DEP=<deployment id>                    # <run-id>-ecs-websocket, e.g. 20261130T101500Z-ecs-websocket
cat results/${DEP%%-*}/aws/ecs/websocket/deployment.json              # ${DEP%%-*} = the run id

uv run ak-bench step --deployment $DEP --test-type steady --step 1         # repeat per load step;
uv run ak-bench step --deployment $DEP --test-type burst  --step 1         # --replace reruns a step
uv run ak-bench step --deployment $DEP --test-type steady --step 10
uv run ak-bench step --deployment $DEP --test-type burst  --step 10

uv run ak-bench after-all-steps --deployment $DEP                           # reads every step's cloud data (see below)
uv run ak-bench plot --deployment $DEP                                      # any time, as often as you like
uv run ak-bench finish --deployment $DEP                                    # destroy.sh only: reads no data, draws no graphs
uv run ak-bench post-run --deployment $DEP                                  # about a day after finish: billed cost
```

**When the cloud data is read:** a step reads the SQS queue depth and the desired and running task counts per tier
(`aws.ecs_api`, the ECS API). The trace lines and the per-task CPU and memory (Container Insights) of every step are
read by `after-all-steps`, each over its own step's time range, after one wait of `step_run.after_all_steps_wait_s`
since the last step ended. Run it **before `finish`**: `terraform destroy` deletes the services' log groups, so the
trace lines are gone after teardown.

`post-run` reads the deployment's billed cost from Cost Explorer (UnblendedCost per UTC day × service, by the
`ak-bench-run-id` tag), for the whole deployment, never one step, and draws only the cost-by-service graph (the step
graphs are `plot`'s). It can be run again: a later run picks up late charges and replaces the earlier rows. No
`cost.aws.cost_explorer.csv` after `post-run`: check the tag activation, wait for Cost Explorer (up to a day or
more), and run `post-run` again.

Check that teardown left nothing behind (empty list; deleted resources can show for a few minutes):

```bash
aws resourcegroupstaggingapi get-resources --region us-east-2 \
  --tag-filters Key=ak-bench-run-id,Values=$DEP --query 'ResourceTagMappingList[].ResourceARN'
```

All at once: `uv run ak-bench run --host ecs --build-ak-local` does deploy, every step (steady then burst),
after-all-steps, plot and finish; `post-run` stays a separate command. A failed step, after-all-steps or plot stops
`run` and **leaves the deployment up** (and billing): the error prints `ak-bench finish --deployment $DEP`, which
tears it down.

## Working files

Everything per deployment is under `$AK_BENCH_OUTPUT/ecs/`, never in this folder, so two deployments can run at once:
the image folders `dist_rest_service/` and `dist_agent_runner/` and `terraform/` (`TF_DATA_DIR`), all removed by a
successful `destroy.sh`. The Terraform state is in S3 at `benchmarks/ecs-websocket/<id>/terraform.tfstate`; its lock
stops a `destroy.sh` running on top of a `deploy.sh`. Providers come from `TF_PLUGIN_CACHE_DIR`
(`~/.terraform.d/plugin-cache` by default). Terraform doesn't lock that cache, so start two deployments at once only
after one `init` has filled it.

## Left after teardown

Nothing. ECS creates the Container Insights log group `/aws/ecs/containerinsights/<prefix>/performance` itself, so
`terraform destroy` doesn't remove it, and it can come back from buffered metrics after the cluster is gone.
`destroy.sh` deletes it 180 s after the destroy and again 120 s later if it came back, so it takes about 5 minutes
longer than `terraform destroy` alone. When there was no Terraform state (the deploy stopped before `terraform apply`),
`destroy.sh` skips those waits; a state it can't read fails it. If the log group delete fails, `destroy.sh` exits 1
and the group is deleted by hand:

```bash
aws logs delete-log-group --region us-east-2 --log-group-name /aws/ecs/containerinsights/<prefix>/performance
```
