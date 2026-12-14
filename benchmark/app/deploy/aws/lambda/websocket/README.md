# lambda websocket

The `lambda` host's deployment folder: deploys [the benchmark app](../../../../) on AWS Lambda + SQS in queue mode, with
WebSocket (API Gateway) complete delivery, through the repo's own serverless module
([`ak-deployment/ak-aws/serverless`](../../../../../../ak-deployment/ak-aws/serverless/)). `ak-bench deploy --host lambda`
runs `deploy.sh`; `ak-bench finish` (or a failed deploy) runs `destroy.sh`. The script contract is in
[../README.md](../../../README.md).

## Prerequisites

- Terraform >= 1.11 (S3 native state locking), `uv`, `zip`, `unzip`, `curl`, `python3`, the AWS CLI, and a running
  Docker daemon (Terraform builds the agent runner's image for `linux/amd64`, at deploy and destroy).
- AWS credentials (default chain) allowed to deploy the module (Lambda, IAM, SQS, API Gateway, DynamoDB, VPC, SSM,
  CloudWatch Logs, ECR) and to read and write the state bucket `agent-kernel-terraform-state-bucket-dev`
  (ap-southeast-2); also `logs:StartQuery` and `logs:GetQueryResults` (Logs Insights, `after-all-steps`) on the
  functions' log groups and `/aws/lambda-insights`, and `sqs:GetQueueAttributes` (queue depth, `step`) on the input
  and output queues.
- `OPENAI_API_KEY` in the shell for a real-agent run (no `mock_agent` in `ak-bench.yaml`).
- For the billed cost (`post-run`): `ak-bench-run-id` activated once as a cost allocation tag in the billing /
  management account (Billing console → Cost allocation tags), and `ce:GetCostAndUsage` for the caller. Without the
  activation Cost Explorer's tag filter returns nothing. The key is listed there only once a resource has carried it
  (up to 24 hours after the first deploy), and costs show from activation on; for a deployment that ran before it,
  request a cost allocation tag backfill (up to 12 months back, one request per 24 hours).

## What it deploys

| Tier | Function | Timeout | Memory |
|---|---|---|---|
| `request_handler` | `<id>-req` | 45 s | 128 MB |
| `runner` | `<id>-runner` | 60 s | 512 MB |
| `response_handler` | `<id>-resp` | 45 s | 256 MB |
| not measured (connection handler) | `<id>-wsconn` | 30 s | 256 MB |

- `<id>` is `AK_BENCH_DEPLOYMENT_ID` in lowercase: the prefix of every resource name and of the SSM parameters
  (lowercase because ECR repository names allow no capitals, and the default run id has some). The
  `ak-bench-run-id` tag every resource gets (provider `default_tags`) keeps the id as given.
- Queues (FIFO, AK's default): visibility timeout 360 s (input) and 300 s (output), retention 300 s, no DLQ; event
  source mappings with batch size 10 and batching window 0 s.
- AK config on every function (environment, none secret): `AK_EXECUTION__QUEUES__TYPE=sqs`,
  `AK_SECRET__PROVIDER__TYPE=aws_ssm`; `AK_SECRET__PREFIX` comes from the module on three functions and from this
  folder on the connection handler. Everything else comes from [`config.yaml`](../../../../config.yaml).
- The mock delays (`AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S`) go unchanged to all four functions; only the
  agent runner imports `agent.py` and reads them.
- Secrets: `AK_BENCH_AUTH_SECRET` as the SSM `SecureString` `/ak/<id>/ak_bench_auth_secret`, and for the real agent
  `OPENAI_API_KEY` as `/ak/<id>/openai_api_key`. They reach Terraform only as `TF_VAR_*`, are never set as an
  environment variable on a function, and are also kept in the Terraform state (encrypted S3 backend). The folder
  grants the connection handler the same `ssm:GetParameter` on `/ak/<id>/*` the module gives the other three.
- One package per function, built like the examples' `dist_*` packages: the function's extra from the app's
  [pyproject.toml](../../../../pyproject.toml) (`uv export --extra <entry file>`), with `agentkernel` the PyPI release that file pins, or with
  `--build-ak-local` from a wheel `deploy.sh` builds fresh from the `ak-py/` working tree (checked against
  `ak-py/src/agentkernel`; see the [contract](../../../README.md#rules)), as Lambda Python 3.12 x86_64 wheels. Only the agent runner gets `agent.py` / `mock_agent.py` and
  the `openai` extra; only the request handler gets the `api` extra (FastAPI). `deploy.sh` prints each package's size.
  - `--build-ak-local` is required for now: `main.tf` uses the repo's module by local path with
    `execution_mode = "websocket"` (#1045), which the pinned PyPI release (0.10.2) doesn't accept, so `deploy.sh`
    stops without it. Both go back to the published releases once one has the new mode names.
  - Agent runner: an **image** (`package_type = "Image"`). `deploy.sh` leaves the folder `dist_agent_runner` with
    the [Dockerfile](Dockerfile) (base `public.ecr.aws/lambda/python:3.12`, `CMD agent_runner.handler`); the module
    builds it for `linux/amd64` and pushes it to an ECR repository `<id>-runner`, which `terraform destroy` deletes
    with its images.
  - Request handler, response handler and connection handler: zips (`dist_<entry file>.zip`, `LocalZip`).
  - `deployment.json` records each tier's `package` (`image` or `zip`) under `settings.tiers`, since it changes
    the cold start.
  - Sizes (local build, 2026-11-30): each zip is about 25 MB zipped / 50–55 MB unzipped, under Lambda's 50 MB
    direct upload and 250 MB unzipped limits. The runner's image is under Lambda's 10 GB image limit.

## Settings and limits

- The region is in [terraform.tfvars](terraform.tfvars) (`us-east-2`); edit it to deploy
  elsewhere.
- `host_settings.lambda.lambda_insights` (default `true`): Lambda Insights on all four functions. The three zips get
  the layer (x86_64, version 1.0.776.0, ARNs per region in the shared
  [`../modules/lambda_insights`](../modules/lambda_insights/main.tf) module). The runner's image can't take a
  layer, so `deploy.sh` downloads the same layer (`aws lambda get-layer-version-by-arn`, which needs
  `lambda:GetLayerVersion`) and the [Dockerfile](Dockerfile) copies it into `/opt`: all four run the same version.
  `false` deploys without it on all four. With it on, a region that has no ARN in the map fails `deploy.sh` before
  Terraform runs. Other `host_settings.lambda` keys are ignored.
- `batch_size 10 × mock_agent.max_delay` must stay under the 60 s agent runner timeout, so `max_delay` must be under
  6 s; a larger one fails the plan. A real agent has no such bound: ten slow LLM calls in one batch can time the
  runner out (recorded, not prevented).
- Network: by default the module creates a VPC, its subnets and a security group per tier, all removed by
  `destroy.sh`. To use existing ones, export them before `ak-bench deploy` (and keep them exported for `finish`):

  ```bash
  export TF_VAR_vpc_id=vpc-0abc...
  export TF_VAR_private_subnet_ids='["subnet-0aaa...","subnet-0bbb..."]'
  export TF_VAR_security_group_id=sg-0abc...   # optional: one group for all four functions
  ```

  `vpc_id` and `private_subnet_ids` go together; `security_group_id` needs them (any other mix fails the plan).
  Without `security_group_id` the module still creates one per tier in your VPC. The subnets must reach SQS, SSM, ECR
  and CloudWatch (a NAT gateway or VPC endpoints). `deployment.json` records them under `settings.network` (`null` =
  created by the deployment).
- The deployment id must be at most 45 characters, or the IAM role name (`<id>-wsconn-lambda-role`) is over AWS's 64
  and the apply fails. The default id is 38; only a long `--run-id` can break it.

There is no separate input check: bad inputs fail in Terraform or AWS, and `destroy.sh` removes anything created.

## Running a benchmark

From `benchmark/`, with an `ak-bench.yaml` there (`hosts: [lambda]`; `ecs` isn't registered yet). The step numbers
below assume `load_steps: [1, 10]`. Stage by stage:

```bash
uv run ak-bench deploy --host lambda --mode websocket --build-ak-local   # last line printed: the deployment id
export DEP=<deployment id>                    # <run-id>-lambda-websocket, e.g. 20261130T101500Z-lambda-websocket
cat results/${DEP%%-*}/aws/lambda/websocket/deployment.json            # ${DEP%%-*} = the run id

uv run ak-bench step --deployment $DEP --test-type steady --step 1         # repeat per load step;
uv run ak-bench step --deployment $DEP --test-type burst  --step 1         # --replace reruns a step
uv run ak-bench step --deployment $DEP --test-type steady --step 10
uv run ak-bench step --deployment $DEP --test-type burst  --step 10

uv run ak-bench after-all-steps --deployment $DEP                           # reads every step's cloud data (see below)
uv run ak-bench plot --deployment $DEP                                      # any time, as often as you like
uv run ak-bench finish --deployment $DEP                                    # destroy.sh only: reads no data, draws no graphs
uv run ak-bench post-run --deployment $DEP                                  # about a day after finish: billed cost (cost.aws.cost_explorer.csv + its graph only)
```

**When the cloud data is read:** a step reads only the SQS queue depth. The trace lines, the approximate worker count (from
the functions' `START` / `END` / `REPORT` lines, cold-start INIT included, `aws.lambda_invocations`: how many workers are busy at the same moment, not how many are up; the same as CloudWatch
`ConcurrentExecutions` when warm, about 1% lower in a cold-start burst, because AWS also counts the worker setup before INIT, which Lambda doesn't
log; an exact count would need X-Ray active tracing at 100% sampling) and Lambda Insights memory of every step are read by `after-all-steps`, each over its own step's time
range, after one wait: `step_run.after_all_steps_wait_s` (300 s for Lambda) since the last step ended, so CloudWatch
has published the last minutes. Until then a step's trace, approximate worker count and memory columns are empty, and `plot`
warns about it. `after-all-steps` can be run again (after `step --replace`, or a failed fetcher): it re-reads every
step and replaces the rows. Run it **before `finish`**: `terraform destroy` deletes the functions' log groups, so the
trace lines are gone after teardown (`finish` warns if steps were not read yet, and tears down anyway).

`post-run` reads the deployment's billed cost from Cost Explorer (UnblendedCost per UTC day × service, by the
`ak-bench-run-id` tag), for the whole deployment, never one step, and draws only the cost-by-service graph (the step
graphs are `plot`'s). It can be run again: a later run picks up late
charges and replaces the earlier rows. No `cost.aws.cost_explorer.csv` after `post-run`: check the tag activation, wait for Cost Explorer
(up to a day or more), and run `post-run` again.

Check that teardown left nothing behind (empty list; deleted resources can show for a few minutes):

```bash
aws resourcegroupstaggingapi get-resources --region us-east-2 \
  --tag-filters Key=ak-bench-run-id,Values=$DEP --query 'ResourceTagMappingList[].ResourceARN'
```

All at once: `uv run ak-bench run --host lambda --build-ak-local` (`--steps 1` for a single step) does deploy, every step (steady then burst), after-all-steps, plot and finish; `post-run` stays a
separate command. After the last step it waits `after_all_steps_wait_s` once, then reads every step's cloud data. A failed
step, after-all-steps or plot stops `run` and **leaves the deployment up** (and billing) so it can be looked at: the
error prints `ak-bench finish --deployment $DEP`, which tears it down. So does a Ctrl-C, or a stage that stopped part
way.

## Working files

Everything per deployment is under `$AK_BENCH_OUTPUT/lambda/`, never in this folder, so two deployments can run at
once: the `dist_*` packages (the zips and the runner's image folder) and `terraform/` (`TF_DATA_DIR`), all removed by a successful `destroy.sh`. The Terraform state is in S3 at `benchmarks/lambda-websocket/<id>/terraform.tfstate`; its lock
stops a `destroy.sh` running on top of a `deploy.sh`. Providers come from `TF_PLUGIN_CACHE_DIR`
(`~/.terraform.d/plugin-cache` by default). Terraform doesn't lock that cache, so start two deployments at once only
after one `init` has filled it. With `--build-ak-local`, don't start two from the same checkout: each `deploy.sh`
rebuilds the shared `ak-py/dist`, so one can delete the other's wheel.

## Left after teardown

The account-wide `/aws/lambda-insights` log group: the Lambda Insights extension creates it, every function in the
account that uses Lambda Insights writes to it, and it carries no run tag. Everything else is removed by
`terraform destroy`, including each function's `/aws/lambda/<function>` log group with the trace and `REPORT` lines
(so `after-all-steps` must run before `finish`). The log group's charges aren't in `cost.aws.cost_explorer.csv` (untagged and shared).
