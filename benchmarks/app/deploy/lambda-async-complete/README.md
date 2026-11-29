# lambda-async-complete

The `lambda` host's deployment folder: deploys [the benchmark app](../../) on AWS Lambda + SQS in queue mode, with
WebSocket (API Gateway) complete delivery, through the repo's own serverless module
([`ak-deployment/ak-aws/serverless`](../../../../ak-deployment/ak-aws/serverless/)). `ak-bench deploy --host lambda`
runs `deploy.sh`; `ak-bench finish` (or a failed deploy) runs `destroy.sh`. The script contract is in
[../README.md](../README.md).

## Prerequisites

- Terraform >= 1.11 (S3 native state locking), `uv`, `zip`. No Docker daemon.
- AWS credentials (default chain) allowed to deploy the module (Lambda, IAM, SQS, API Gateway, DynamoDB, VPC, SSM,
  CloudWatch Logs) and to read and write the state bucket `agent-kernel-terraform-state-bucket-dev`
  (ap-southeast-2).
- `OPENAI_API_KEY` in the shell for a real-agent run (no `mock_agent` in `ak-bench.yaml`).

## What it deploys

| Tier | Function | Timeout | Memory |
|---|---|---|---|
| `request_handler` | `<id>-req` | 45 s | 128 MB |
| `runner` | `<id>-runner` | 60 s | 512 MB |
| `response_handler` | `<id>-resp` | 45 s | 256 MB |
| not measured (connection handler) | `<id>-wsconn` | 30 s | 256 MB |

- `<id>` is `AK_BENCH_DEPLOYMENT_ID`: the prefix of every resource name and of the SSM parameters, and the value of
  the `ak-bench-run-id` tag every resource gets (provider `default_tags`).
- Queues (FIFO, AK's default): visibility timeout 360 s (input) and 300 s (output), retention 300 s, no DLQ; event
  source mappings with batch size 10 and batching window 0 s.
- AK config on every function (environment, none secret): `AK_EXECUTION__QUEUES__TYPE=sqs`,
  `AK_SECRET__PROVIDER__TYPE=aws_ssm`; `AK_SECRET__PREFIX` comes from the module on three functions and from this
  folder on the connection handler. Everything else comes from [`config.yaml`](../../config.yaml).
- The mock delays (`AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S`) go unchanged to all four functions, since each
  imports `agent.py`; only the agent runner sleeps.
- Secrets: `AK_BENCH_AUTH_SECRET` as the SSM `SecureString` `/ak/<id>/ak_bench_auth_secret`, and for the real agent
  `OPENAI_API_KEY` as `/ak/<id>/openai_api_key`. They reach Terraform only as `TF_VAR_*`, are never set as an
  environment variable on a function, and are also kept in the Terraform state (encrypted S3 backend). The folder
  grants the connection handler the same `ssm:GetParameter` on `/ak/<id>/*` the module gives the other three.
- One zip per function (`dist_<entry file>.zip`), built like the examples' `dist_*` packages: the app's locked
  dependencies plus `agentkernel[aws]` built from this branch's `ak-py/`, as Lambda Python 3.12 x86_64 wheels. `deploy.sh` prints the zipped and unzipped size.
  **Known blocker:** with the app's dependencies as they are (`agentkernel[api,openai]`; the `openai` extra pulls
  `openai-guardrails` and spaCy) each zip is 116 MB zipped / 366 MB unzipped, over Lambda's 50 MB direct upload and
  250 MB unzipped limits, so `terraform apply` fails until the app's or AK's dependencies get smaller.

## Settings and limits

- The region is in [terraform.tfvars](terraform.tfvars) (`ap-southeast-2`), like the examples; edit it to deploy
  elsewhere.
- `host_settings.lambda.lambda_insights` (default `true`): adds the Lambda Insights layer (x86_64, version
  1.0.776.0, ARNs per region in `insights_layers.tf`) to all four functions. `false` deploys without it. With it on, a
  region that has no ARN in the map fails the plan. Other `host_settings.lambda` keys are ignored.
- `batch_size 10 × mock_agent.max_delay` must stay under the 60 s agent runner timeout, so `max_delay` must be under
  6 s; a larger one fails the plan. A real agent has no such bound: ten slow LLM calls in one batch can time the
  runner out (recorded, not prevented).
- The deployment id must be at most 45 characters, or the IAM role name (`<id>-wsconn-lambda-role`) is over AWS's 64
  and the apply fails. The default id is 38; only a long `--run-id` can break it.

There is no separate input check: bad inputs fail in Terraform or AWS, and `destroy.sh` removes anything created.

## Working files

Everything per deployment is under `$AK_BENCH_OUTPUT/lambda/`, never in this folder, so two deployments can run at
once: the `dist_*` packages and `terraform/` (`TF_DATA_DIR`), all removed by a successful `destroy.sh`. The Terraform state is in S3 at `benchmarks/lambda-async-complete/<id>/terraform.tfstate`; its lock
stops a `destroy.sh` running on top of a `deploy.sh`. Providers come from `TF_PLUGIN_CACHE_DIR`
(`~/.terraform.d/plugin-cache` by default). Terraform doesn't lock that cache, so start two deployments at once only
after one `init` has filled it.

## Left after teardown

The account-wide `/aws/lambda-insights` log group: the Lambda Insights extension creates it, every function in the
account that uses Lambda Insights writes to it, and it carries no run tag. Everything else is removed by
`terraform destroy`.
