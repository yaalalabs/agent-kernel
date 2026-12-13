# #914: AWS Lambda benchmark host (`lambda`, WebSocket complete)

Adds the first real host to `ak-bench`: the deployment folder `benchmark/app/deploy/aws/lambda/websocket/`, which
deploys the benchmark app on AWS Lambda + SQS in queue mode with WebSocket complete delivery; the shared AWS fetcher
code (`fetchers/aws/`) that reads queue depth, trace lines, worker counts, memory and the billed cost (Cost Explorer);
and the `lambda` entry in the host registry. Built on the #912 harness; everything plugs in through the deployment folder script contract, the
`BaseFetcher` families and `HostRegistry`. The shared harness changes found while building it, the `"route": "chat"`
frame among them (without it API Gateway never routes a frame to the chat handler, see Motivation), moved to #912;
the harness changes left here are progress logging and the ones the first runs needed, plus one ak-py trace fix (see
"Harness changes moved to #912" and "Harness and ak-py changes made here").

The system design is `docs/specs/786-benchmark-system/design.md` (PR #893): sections "Hosts", "Deployment folders",
"Scaling", "Resource usage", "Cost", "Throughput and latency" and "Check on the first runs". This document cites them instead
of restating them and pins down what the Lambda build needs. Script contract: `benchmark/app/deploy/README.md`.
Research behind the fetcher choices: `docs/specs/786-benchmark-system/research/platform-scaling-and-cost.md` and
`research/resource-usage.md`. Research specific to this host: [research/](research/README.md).

## Motivation

- `HostRegistry._BUILTINS` is empty (`benchmark/ak_bench/hosts/registry.py:10`) and there are no deployment folders
  (`benchmark/app/deploy/README.md:5`), so `ak-bench deploy` has nothing to deploy. #786 builds `lambda` first
  (#786 Scope, build order).
- The serverless Terraform module already has what the folder needs, so no `ak-deployment/` change:
  - queue mode + `execution_mode = "async"` + `message_type` (`ak-deployment/ak-aws/serverless/variables.tf:34,56,70`);
  - per-function `timeout`, `memory_size`, `layers`, `environment_variables` (`:329-456`), `function_name` is
    configurable on all four functions (`:332,352,389,425`);
  - `queue_config`: visibility timeouts (`:466,476`), retention (`:468,478`), `batch_size` 10 and batching window 0
    (`:503-504`);
  - outputs: function names (`outputs.tf:1,90,116,239`), queue URLs (`:142,167`), WebSocket URL (`:188`);
  - the module has `required_providers` (`aws`, `docker`, `main.tf:2-13`) but no `provider` block, so every
    resource is created through the caller's `aws` provider and the folder's `default_tags` reach every resource.
- **Blocker: frames without a `route` never reach the chat handler on API Gateway.** The WebSocket API selects the
  route by `$request.body.route` (`modules/websocket-api-gateway/main.tf:15`); a frame without it goes to `$default`
  (`:32-36`), whose handler answers "Route ... not found" without enqueuing (`ws_lambda.py:328-338`). The #912 driver
  sent `{"request_id", "body"}` with no `route` (`benchmark/ak_bench/load/driver/ws_complete.py:48`; fixed in #912,
  see "Harness changes moved to #912"). The shared
  WebSocket handler (ECS / Kubernetes) treats a missing `route` and `route == chat_route` the same way
  (`pipeline/ws/handler.py:241-242`), so adding `"route": "chat"` works on every host. The module sets
  `AK_WEBSOCKET_API__CHAT_ROUTE` from `ws_chat_route`, default `chat` (`state.tf:547,637`, `variables.tf:242`).
- **Only the agent runner imports the agent.** `agent_runner.py` does `import agent`; the other three entry files
  import only `agentkernel.aws`. Without both delay variables, `agent.py` builds the real OpenAI agent and resolves
  `OPENAI_API_KEY` (`benchmark/app/agent.py:10-19`), which raises when it isn't stored (`secret/manager.py:74-75`).
- **The WebSocket URL output has no stage.** `websocket_api_endpoint_url` is the API's `api_endpoint`
  (`modules/websocket-api-gateway/outputs.tf:3-5`); the stage name is a separate output (`outputs.tf`
  `websocket_api_stage_name`).
- AK defaults that the #786 settings change: agent runner timeout 45 s (`variables.tf:391`), visibility timeouts 60 s
  (`:466,476`).
- **Gap: the WebSocket connection handler can't read SSM.** `ssm_enabled` grants `/ak/<prefix>/*` read and injects
  `AK_SECRET__PREFIX` on the request handler, agent runner and response handler only; "the WebSocket connection
  handler never gets it" (`variables.tf:199`; no SSM policy in `modules/ws-connection-handler/main.tf`). But
  `$connect` is where the bench token is checked (`deployment/aws/serverless/akwsconnectionhandler.py:10`,
  `core/router/ws_lambda.py:181`), and `BenchIdentityProvider` refuses to build without its secret
  (`benchmark/app/identity.py:19-21`). The folder adds that grant itself.
- **Gap: name lengths.** The module names IAM roles `<prefix>-<function_name>-lambda-role`
  (`modules/ws-connection-handler/main.tf:15`, `modules/response-handler/main.tf:65`, ...). IAM role names are at most
  64 characters ([IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html)). A default
  deployment id is 33 characters (`20261127T101500Z-lambda-websocket`, run id format
  `benchmark/ak_bench/run/commands.py:67`), so with the default `ws-connection-handler` name the role is 68
  characters.
- The queues are FIFO by default (`variables.tf:486`). The WebSocket path uses the session id as the message group
  (`deployment/aws/serverless/akresponsehandler.py:157`). For a FIFO event source, Lambda's concurrency is capped by
  the number of message groups, and messages of one group are delivered in order
  ([SQS scaling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html)). Each client has its own
  session, so N clients give N groups.
- The queue transport type is not injected by the module (only queue URLs, `modules/request-handler/main.tf:417,420`,
  `modules/agent-runner/main.tf:360-361`), and `app/config.yaml` leaves host keys out on purpose
  (`benchmark/app/config.yaml:1-2`), so the folder sets it.
- Lambda Insights layer ARNs differ per region, architecture and version, with no lookup API; AWS publishes them as
  tables ([x86-64](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Lambda-Insights-extension-versionsx86-64.html)).
- Logs Insights returns at most 10,000 rows per query by default (100,000 with `limit` and paging); `GetQueryResults`
  returns at most 10,000 per call; `startTime` / `endTime` are whole seconds and **both are inclusive**, so two
  sub-ranges that share a boundary second both read it
  ([StartQuery API](https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_StartQuery.html),
  [boto3](https://docs.aws.amazon.com/boto3/latest/reference/services/logs/client/start_query.html),
  [May 2026 limits](https://aws.amazon.com/about-aws/whats-new/2026/05/cloudwatch-logs-query-results/)). A steady
  1000-client step sends about 100,000 requests (1000 clients × 300 s ÷ 3 s average gap), about 8 trace lines each,
  so the trace read must split its time range too, not only the resource reads.
- **Billed cost has a home but no AWS fetcher.** The `CostFetcher` family and its `store()` writing `cost.<fetcher>.csv` exist
  (`benchmark/ak_bench/fetchers/core/cost.py:24-32`); `post-run` runs the host's `after_teardown` list for (deploy
  start, teardown) and draws only those fetchers' graphs (`FetcherGraphs`, `run/commands.py:325-330`); `finish`
  prints whether post-run is needed (`:307`); the cost graph draws `cost.<fetcher>.csv` (`results/graphs/cost_graph.py:10-18`). Before this issue
  the `lambda` host had no `after_teardown` fetcher, so a Lambda run had no billed cost; this issue binds
  `aws.cost_explorer` there (`hosts/aws.py`, see "Billed cost").
- The example config sets `fetchers.aws.ecs_api` (`benchmark/ak-bench.example.yaml:25`), and `deploy` refuses a
  `fetchers.<name>` key that the deployed host doesn't have, so the example can't deploy `lambda` until `ecs` exists.

## Requirements

### Deployment folder `benchmark/app/deploy/aws/lambda/websocket/`

- Files: Terraform (`main.tf`, `variables.tf`, `outputs.tf`, `providers.tf`), `deploy.sh`, `destroy.sh`, one entry
  file per function, the agent runner's `Dockerfile`, and a `README.md` (prerequisites: Terraform, uv, zip, a Docker
  daemon, AWS credentials).
- Uses the repo's module by local path (`ak-deployment/ak-aws/serverless`) with `--build-ak-local` required: the
  published release (`0.10.2`) has no `execution_mode = "websocket"` (#1045). Back to the registry module once a
  release has the new mode names (decided 2026-12-13; was the registry module, 2026-11-29).
- **Script contract** (`app/deploy/README.md`): inputs only from `AK_BENCH_*` and the caller's AWS environment, plus the optional
  network IDs (below); exit 0 = done; `deploy.sh` writes `$AK_BENCH_OUTPUT/deployment.json`.
- **Terraform state in S3**, like the examples (`examples/aws-serverless/openai/deploy/backend.tf`): `backend "s3"`
  with the same bucket, region, `use_lockfile` and `encrypt`; the key is per deployment,
  `benchmarks/lambda-websocket/<AK_BENCH_DEPLOYMENT_ID>/terraform.tfstate`, passed with
  `terraform init -backend-config=key=...`. So two deployments never share state, and the state lock stops a
  `destroy.sh` running on top of a `deploy.sh`.
- **Per-deployment working files, all under `$AK_BENCH_OUTPUT/lambda/`**, never in the folder, so two deployments of
  the folder can run at once:
  - `TF_DATA_DIR`;
  - the build directory, the zips and the runner's image folder;
  - Providers come from a shared `TF_PLUGIN_CACHE_DIR` (`~/.terraform.d/plugin-cache` unless the caller set one), so
    each deployment doesn't download the AWS provider into its results folder again.
- **Providers:** `aws` (region, `default_tags`) and a `docker` provider with ECR `registry_auth` (like
  `e2e/app/deploy/providers.tf`), which the module uses to build the agent runner's image and push it to the
  deployment's ECR repository. Deploy and destroy need a running Docker daemon (decided 2026-11-30, see Packaging).
- **Names:** Terraform `prefix` = `AK_BENCH_DEPLOYMENT_ID`. Short function names (`req`, `runner`, `resp`, `wsconn`)
  keep every role name ≤ 64 characters for the default id (38 + 1 + 6 + 12 = 57).
  - No id check of its own (decided 2026-11-29): an id over 45 characters (only with a long `--run-id`) makes AWS
    refuse the role name; `destroy.sh` removes what was created.
- **Region:** in the folder's committed `terraform.tfvars` (`us-east-2`, decided 2026-12-01),
  so `deploy.sh` and `destroy.sh` always use the same one; the other inputs are `TF_VAR_*` from the `AK_BENCH_*`
  variables.
- **Tag:** provider `default_tags { ak-bench-run-id = AK_BENCH_DEPLOYMENT_ID }`, so every resource Terraform creates
  carries it (#786 Cost).
- **Packaging (decided 2026-11-30):** one package per function, built the way the examples build their `dist_*`
  packages. The agent runner is a container image (`package_type = "Image"`): `dist_agent_runner/` plus the folder's
  `Dockerfile`, which the module builds for `linux/amd64` and pushes to the deployment's ECR repository. The request
  handler, response handler and connection handler are zips (`LocalZip`), `dist_<entry file>.zip`, with the Lambda
  Insights layer.
  - Each function installs its own extra of `benchmark/app/pyproject.toml` (`request_handler` = `agentkernel[aws,api]`,
    `agent_runner` = `agentkernel[aws,openai]`, the other two `agentkernel[aws]`), with `agentkernel` the app's pinned
    release or, with `AK_BENCH_BUILD_AK_LOCAL=true`, a wheel built from the repo's `ak-py/`, installed for the Lambda
    runtime (Python 3.12, x86_64 manylinux wheels).
  - Why an image for the runner: with one dependency set for every function (`agentkernel[api,openai]`; the `openai`
    extra pulls `openai-guardrails` and spaCy) each zip was 116 MB zipped / 366 MB unzipped (local build, 2026-11-29),
    over Lambda's 250 MB unzipped limit. Only the runner needs `openai`, and an image allows 10 GB; the other zips are
    about 25 MB zipped / 50–55 MB unzipped.
  - Files: `identity.py`, `config.yaml` and the function's entry file in every package; `agent.py` and
    `mock_agent.py` in the runner's only. Entry files: `request_handler.py` (`Lambda.handler`), `agent_runner.py`
    (`ServerlessAgentRunner.handle`, `import agent` first), `response_handler.py` (`ResponseHandler.handle`),
    `ws_connection_handler.py` (`WebsocketConnectionHandler.handler`).
- **AK configuration set by the folder** (as `AK_*` environment variables on every function; none is a secret):
  - `execution.queues.type: sqs`;
  - `secret.provider.type: aws_ssm`; `secret.prefix` comes from the module (`ssm_enabled = true`) on three functions,
    and from the folder on the connection handler;
  - everything else from `app/config.yaml`: `session.type: in_memory`, `logging.ak.level: TRACE`, `execution.mode:
    websocket`, `identity.provider`.
- **Module settings:** `queue_mode = true`, `execution_mode = "websocket"`;
  `create_redis_cluster`, `create_valkey_cluster`, `create_dynamodb_memory_table` = `false`; `enable_api_gateway_logs`
  stays `false`.
- **Auth signing secret:**
  - A Terraform `aws_ssm_parameter` `SecureString` at `/ak/<prefix>/ak_bench_auth_secret`, the path AK's SSM provider
    reads for the key `AK_BENCH_AUTH_SECRET` (`ak-py/src/agentkernel/secret/providers/aws_ssm.py:75`). The value is
    passed as `TF_VAR_...` from `AK_BENCH_AUTH_SECRET`, never written to a file.
  - Read access: `ssm_enabled = true` (request handler, agent runner, response handler), plus an IAM policy the folder
    attaches to the connection handler's role (`ws_connection_handler_lambda_role_name` output) for
    `ssm:GetParameter` on `/ak/<prefix>/*`, and `AK_SECRET__PREFIX` in its `environment_variables`.
  - No function has an `AK_BENCH_AUTH_SECRET` environment variable.
  - The value is also in the Terraform state (Terraform keeps resource values in state unmasked), which is in the
    encrypted S3 backend.
- **Real agent's OpenAI key** (only when `mock_agent` is off): a second Terraform `aws_ssm_parameter` `SecureString`
  at `/ak/<prefix>/openai_api_key`, the path the app reads `OPENAI_API_KEY` from (same as the examples), created and
  deleted with the deployment like the auth secret.
  - The value comes from `OPENAI_API_KEY` in the caller's environment (`TF_VAR_...`, never in a file);
    `deploy.sh` fails before Terraform when it is unset. With the mock agent the parameter isn't created.
  - Why not a fixed SSM prefix such as `ak-bench`: the module sets `AK_SECRET__PREFIX` to its resource `prefix` after
    the caller's variables (`modules/agent-runner/main.tf:356-357`, the same in the other modules) and grants only
    `/ak/<prefix>/*`, and the resource prefix must stay per deployment so two deployments don't clash. The auth
    secret must also stay per deployment.
  - Read access is the same `/ak/<prefix>/*` grant as the auth secret.
  - With the real agent the `batch_size × max agent delay` check can't apply (no fixed maximum): ten LLM calls of
    more than 6 s in one batch time out the agent runner. Recorded, not prevented.
- **Mock agent:** when both `AK_BENCH_MOCK_AGENT_MIN_DELAY_S` / `MAX_DELAY_S` are set, both go unchanged into the
  `environment_variables` of **all four functions** (one shared environment map); only the agent runner imports
  `agent` and reads them, the other three get them unused. When not, none is set and the runner runs the real
  agent. Deviation from the issue ("on the agent runner") in where they are set only, not in what reads them.
- **Functions:**

  | Tier | Function | Timeout | Memory |
  |---|---|---|---|
  | `request_handler` | `<prefix>-req` | 45 s (AK default) | 128 MB (AK default) |
  | `runner` | `<prefix>-runner` | **60 s** | 512 MB (AK default) |
  | `response_handler` | `<prefix>-resp` | 45 s (AK default) | 256 MB (AK default) |
  | not a tier (connection handler) | `<prefix>-wsconn` | 30 s (AK default) | 256 MB (AK default) |

  - Every value set explicitly, so a change of AK's defaults doesn't change the benchmark silently.
  - **The connection handler is not tracked** (decided 2026-11-27): it is in neither `resources` nor `logs`, so no
    worker counts, memory or cool-down check for it. All clients connect just before `before`, and with CloudWatch's
    delay the starting count read at the end of `before` can be that connect burst; the handler is idle in the
    cool-down, so it would never get back to that count and every step would run to the 45-min maximum. Connecting
    isn't measured in phase 1 anyway (#786: connect times aren't recorded). Deviation from the issue, which lists
    `ws_connect` as a tier.
  - A Terraform variable validation refuses `batch_size × max agent delay ≥ 60 s` (10 ×
    `AK_BENCH_MOCK_AGENT_MAX_DELAY_S`), so a `mock_agent.max_delay` of 6 s or more fails the deploy at plan, naming
    the rule.
- **Queues and event source mappings:**
  - input queue visibility timeout **360 s**, output **300 s**;
  - message retention **300 s** on both, set explicitly;
  - batch size **10** and batching window **0 s** on both mappings (AK defaults, set explicitly);
  - FIFO stays on (AK default), recorded in `settings`; no DLQ (AK default).
- **Lambda Insights** (`host_settings.lambda.lambda_insights`, default `true` when the key is absent):
  - `true`: the layer ARN for the region (x86_64, one pinned extension version) goes into `layers` of the three zip
    functions; the runner's image can't take a layer, so `deploy.sh` downloads the same layer by its ARN and the
    Dockerfile copies it into `/opt` (PR #1080 review, 2026-12-12). A Terraform module shared by every Lambda folder (`benchmark/app/deploy/aws/lambda/modules/lambda_insights`,
    decided 2026-12-01) holds a region → ARN map copied from AWS's table for that version; a region not in the map
    fails `deploy.sh` before Terraform (and the plan), naming the region and the setting to switch it off.
  - `false`: no layer.
  - Other `host_settings.lambda` keys are ignored, not refused (decided 2026-11-29: a typo is the caller's mistake).
  - IAM: none to add (`research/resource-usage.md`, "IAM: nothing to add").
- **`deployment.json`**, from the Terraform outputs:
  - `endpoint`: `websocket_api_endpoint_url` + `/` + `websocket_api_stage_name` (the output has no stage);
  - `resources`: `{"request_handler": {"function": ...}, "runner": {...}, "response_handler": {...}}` (function
    names from the outputs; no connection handler, see Functions);
  - `queues`: `{"input": {"url": ...}, "output": {"url": ...}}`;
  - `logs`: per tier `/aws/lambda/<function name>` (the module outputs no log group names; this is the log group the
    module creates for each function);
  - `settings`:
    - `region`;
    - `tiers.<tier>`: `worker_size_mb`, `timeout_s`, `min_workers` 0, `max_workers` `null` (no reserved concurrency),
      and for `runner` / `response_handler` `event_source_mapping: {"mode": "default", "max_concurrency": null}`;
    - `transport`: `{"type": "sqs", "fifo": true, "batch_size": 10, "batching_window_s": 0, "visibility_timeout_s":
      {"input": 360, "output": 300}, "retention_s": 300}`;
    - `session_store`: `{"type": "in_memory"}`;
    - `resource_usage`: `{"lambda_insights": true|false, "lambda_insights_layer": <ARN>|null}`;
    - `front_door`: `{"type": "api_gateway_websocket"}`;
    - `network`: `{"vpc_id", "private_subnet_ids", "security_group_id"}`, `null` = created by the deployment.
- **Network** (decided 2026-12-01): by default the module creates the VPC, subnets and a security group per tier. The
  caller can export `TF_VAR_vpc_id` + `TF_VAR_private_subnet_ids` (together) and optionally `TF_VAR_security_group_id`
  (one group for every function; needs the VPC) to deploy into existing ones; the folder passes them to the module.
  Any other mix fails the plan (Terraform variable validation). They stay exported for `finish`.
- **`destroy.sh`:**
  - `terraform init` with the deployment's state key, then `terraform destroy` with a
    placeholder secret when `AK_BENCH_AUTH_SECRET` is empty. An empty state (deploy stopped before Terraform created
    anything) makes the destroy a no-op, so a partial deploy needs no special case.
  - A missing zip (deploy stopped before packaging) is replaced by an empty placeholder, since destroy only needs the
    file to exist.
  - Removes the build directory and `TF_DATA_DIR` on success.
  - Doesn't need `deployment.json`.
- **Left after teardown (recorded in the README, not removed):** the account-wide `/aws/lambda-insights` log group,
  which the extension creates and every Lambda Insights function in the account shares. It carries no run tag.

### Shared AWS code (`benchmark/ak_bench/fetchers/aws/`, reused by #915)

- `boto3` added to `benchmark/pyproject.toml` `dependencies` with a bounded range, `>=1.42.96` (the first
  whose botocore pages `GetQueryResults`; `agentkernel[aws]`'s `1.41.4` doesn't).
- **`common/`**, helpers, not contracts:
  - `AwsClients`: thread-safe cache of boto3 clients per (service, region), created on first use under a lock (boto3
    clients are thread-safe, sessions are not). Credentials from the default chain. No client at construction, so
    `hosts/aws.py` imports offline.
  - Every fetcher takes the region from `deployment.settings["region"]`, not from the shell, so a later `step` from
    another shell reads the right region.
  - `LogsInsights.query(log_groups, query, start, end, align_s=None) -> list[dict]`: `StartQuery`, then
    `GetQueryResults` until `Complete`; `Failed` / `Cancelled` / `Timeout` raise.
    - **Exact, half-open ranges:** `StartQuery` gets the range rounded out to whole seconds, and the query itself
      starts with `filter toMillis(@timestamp) >= <start ms> and toMillis(@timestamp) < <end ms>`, so neighbouring
      ranges never read the same event twice (both `StartQuery` ends are inclusive). `toMillis(@timestamp)` is the
      documented way to compare to epoch milliseconds
      ([functions](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax-operations-functions.html));
      checked on the first run.
    - `StartQuery` gets `limit = 10,000` and `queryLanguage = CWLI` (the limit and paging apply to Logs Insights QL
      only), so a cut-off result is always exactly 10,000 rows. `GetQueryResults` returns a finished query's rows in
      pages (`nextToken`, since April 2026, botocore 1.42.96; `maxItems` is only an upper bound per page), so every page is read until no
      `nextToken` is left before counting rows. Splitting is kept rather than raising the limit to 100,000 because it
      also bounds the rows held per query.
    - **Splits the time range when a query is cut off:** a result with 10,000 rows is retried as
      `ceil(recordsMatched / 10,000)` equal sub-ranges (from the query's `statistics`), recursing on any part still at
      the limit. For a `stats` query (rows are aggregates, so `recordsMatched` over-counts) this only splits more than
      needed; the sub-ranges together scan the same data.
    - `align_s` (the `bin()` size of a `stats ... bin()` query): split points fall on multiples of it, so one bin is
      never split into two partial rows (a log stream counted twice, a wrong `avg`). A range that can't be split
      further (one bin, or one second without `align_s`) still at the limit raises.
    - **`bin()` is written in minutes:** Logs Insights caps a `bin()` value at 60 for `s` and `m`, so `bin(300s)` runs
      as 60 s ([functions](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax-operations-functions.html),
      checked 2026-11-29). Every `bin()` fetcher writes `bin(<size / 60>m)` and takes only whole minutes from 1 to 60.
    - Used by all four log-based fetchers, so "splits the time range" is written once.
  - `MetricData.get(queries, start, end, period_s) -> {id: {period_start: value}}`: `GetMetricData` with paging, all
    tiers in one call.
- **`SqsQueueDepthFetcher`** (`sqs`, `queue_depth/sqs.py`):
  - per key of `deployment.queues`: `GetQueueAttributes` `ApproximateNumberOfMessages` +
    `ApproximateNumberOfMessagesDelayed` → `waiting`, `ApproximateNumberOfMessagesNotVisible` → `in_flight`; one
    `QueueDepth` at `end` per queue. A delayed message (delay queue) isn't picked up yet, so it counts as waiting and
    the cool-down never reads a queue with a message on hold as empty; AK's queues have no delay (0 s default) (decided 2026-11-29, #914);
  - `settle_window_s = 60` is set in the host, not in the class.
- **`CloudWatchLogsTraceFetcher`** (`trace/cloudwatch_logs.py`):
  - one query over every log group in `deployment.logs` for (start, end): `fields @message | filter @message like
    "- TRACE - ["`;
  - each `@message` parsed with `TraceLine.parse` (`agentkernel.core`); `None` is skipped; the stage time is the
    line's own timestamp, not `@timestamp`;
  - returns `TraceInfo`; a stage seen twice for one request keeps the earliest (a redelivered message).
- **`CloudWatchMetricScalingInfoFetcher`** (`scaling/cloudwatch_metric.py`):
  - constructor: `namespace`, `metric`, `dimension`, `period_s` (default 60), `metric_delay_s`; statistic `Maximum`;
    `name = f"aws.cloudwatch_metric.{metric}"`; `count_types = {"running"}`;
  - one query per tier in `deployment.resources`, dimension value `resources[tier]["function"]`;
  - `ts` = the **end** of each period;
  - `known_until = min(end, now − metric_delay_s)`, floored to a period; `start` moved back to at most
    `known_until − period_s`, so a short read (step-end check, starting counts) still gets the latest known period;
  - every period up to `known_until` is returned, a period with no datapoint as 0; newer periods aren't returned;
  - returns no samples (poll not met) only when no period is old enough; a failed read raises;
  - `metric_delay_s` (not in `ak-bench.yaml`): the design leaves its default to the first Lambda runs (R2), so the
    code starts with **120 s** and R2 replaces it. `log_delay_s` of `aws.lambda_log_streams`: the same.
  - Side effect to know: a read only returns minutes older than `metric_delay_s`, so if `after_all_steps_wait_s`
    (counted from the last step's end) is shorter, the last minute or so of the last step's cool-down is never stored
    and its worker-count graph ends early. Earlier steps are read long after they ended, so every minute of them is
    known. Not bound on the `lambda` host, so it doesn't set the Lambda wait (see After-all-steps).
  - Written, not bound (2026-12-09): `aws.lambda_invocations` replaced it on the Lambda host.
- **`LambdaInvocationsScalingInfoFetcher`** (`scaling/lambda_invocations.py`, bound 2026-12-09):
  - `name = "aws.lambda_invocations"`, `count_types = {"running"}`, `period_s = None`, `holds_value = True` (each
    sample is true until the next one, so the graph draws steps);
  - per tier, one Logs Insights query of `deployment.logs[tier]`: `fields @timestamp, @message, @logStream | filter
    @message like "START RequestId: " or @message like "END RequestId: " or @message like "REPORT RequestId: " or
    @message like "INIT_REPORT"`, from `start − timeout_s` to `min(end + timeout_s, now)`
    (the tier's `settings.tiers.<tier>.timeout_s`): no invocation runs longer, so every line of an invocation in the
    step finds its pair;
  - each `@message` matched with `^(START|END) RequestId: (\S+)` (others skipped), paired by request id into (start,
    end) spans (a repeated line keeps the earliest START and the latest END);
  - INIT counted (2026-12-12, problem 6 of `Scratches/30.Benchmark-Lambda-WS-Complete`): rows sorted by time; a
    `REPORT RequestId: <id>` line gives the request's busy time, `Duration` + `Init Duration` (cold start) + the
    `Init Duration` of every `INIT_REPORT` line (init timeout, no request id) read before it on the same `@logStream`
    and not yet taken; an `INIT_REPORT` with `Phase: invoke` is skipped (that re-run is inside `Duration`). A span with
    END and REPORT opens at the earlier of `END − busy` and its START (warm: its START; a repeated START keeps the
    earliest), in `_taken_at`; without REPORT it opens at START; a REPORT with neither START nor END read is dropped;
  - the spans go to the shared `OpenSpans.counts` (`fetchers/common/open_spans.py`): one `running` sample per change
    at its exact time, plus one at the step start and one at its end; a START with no END stays open to the end;
  - what the number means: how many workers are busy (INIT or a request) at the same moment, as
    `ConcurrentExecutions` counts; a worker waiting for a request is not counted. Limitation: approximate during cold
    starts. AWS counts a cold-start request from when it reaches Lambda, our span from when INIT starts; the worker
    setup in between is missed, because Lambda doesn't log when a request reaches it (a new worker's first line is
    `INIT_START`). On run `20261212T074712Z`: the same as AWS when warm, about 1% lower in the cold-start minute (934 vs
    942). Exact count: X-Ray active tracing with a 100% sampling rule and a fetcher reading the `AWS::Lambda` segment;
    not done (see `research/platform-scaling-and-cost.md` in #786);
  - a line still without its pair is a lost line, returned in `ScalingInfo.errors` and logged by `FetcherInvoker` as
    one `ERROR` per request id (`<tier>: invocation <id> has a START line at <ts> but no END line`, or an END line but
    no START line; else `... has an END line at <ts> but no REPORT line, counted from its START line` for a span in
    the step; and `<tier>: log stream <s> has an INIT_REPORT line at <ts> but no REPORT line after it` for one before
    the step end whose REPORT was due by the read end). Not an error: an END before the step (its START was before the read), a START at or after the step
    end (the next step's), a START whose END may still come (`START + timeout_s` after `now`). Still counted as above.
- **Run-log on failure, never a fallback value:** every fetcher lets SDK errors raise; `FetcherInvoker` logs them and
  the columns stay empty (`benchmark/ak_bench/run/fetcher_invoker.py:19-35`).

### Lambda resource usage fetchers (`fetchers/aws/resources/`), memory only

- **Both:**
  - one `fetch()` covers every tier in `deployment.resources`;
  - reduced in the query per log stream × bin (`stats ... by @logStream, bin(<bin_s>)`), never raw invocations;
  - `bin_s` constructor parameter, default 60 s (whole minutes from 1 to 60 like `aws.lambda_log_streams`, fetchers don't read
    `step_run.throughput_latency_window_s`); each sample's `ts` = the bin's end;
  - `metrics = {(mem_mb, max), (mem_mb, avg), (mem_pct, max), (mem_pct, avg)}`, so the columns exist even when nothing
    was stored;
  - time-range splitting through `LogsInsights`;
  - no CPU: the Lambda CPU columns stay empty.
- **`LambdaReportMemoryResourceFetcher`** (`aws.lambda_report_memory`, `resources/lambda_report_memory.py`):
  - per tier, a query on `deployment.logs[tier]`: `filter @type = "REPORT" | stats max(@maxMemoryUsed),
    avg(@maxMemoryUsed), max(@memorySize) by @logStream, bin(<bin_s>)`;
  - `mem_mb` = value ÷ 10⁶ (Logs Insights stores `128 MB` as `128000000`), `mem_pct` = `@maxMemoryUsed ÷ @memorySize × 100`, each as `max` and `avg`;
    `worker` = log stream.
- **`LambdaInsightsResourceFetcher`** (`aws.lambda_insights`, `resources/lambda_insights.py`):
  - one query on `/aws/lambda-insights` (AWS's fixed log group) for all tiers, picked and binned by the invocation
    start `_aws.Timestamp`, not `@timestamp`: the extension writes an invocation's event when its environment is next
    invoked or shut down (minutes later), so `@timestamp` is the write time. `filter _aws.Timestamp >= <start ms> and
    _aws.Timestamp < <end ms> | filter function_name in [<functions>] | fields floor(_aws.Timestamp / <bin ms>) ×
    <bin ms> as period | stats max(used_memory_max), avg(used_memory_max), max(memory_utilization),
    avg(memory_utilization) by function_name, @logStream, period`; `function_name` → tier through
    `deployment.resources`;
  - the `@timestamp` range it reads runs from the step start up to the time of the read (not the step end), so the
    late events of the step are in it; no `align_s` on the split;
  - shortcut (commented in the code): a range split at the row limit cuts by `@timestamp`, so one bin could come back
    as two partial rows; only at 10,000 (stream, bin) rows per fetch;
  - `used_memory_max` → `mem_mb`, `memory_utilization` → `mem_pct` (as given);
  - `per_log_stream` constructor parameter (default `true`): `true` → `worker` = log stream; `false` → grouped by
    `function_name` only, `worker = None`. Set in the host after R4 (answered 2026-12-12: `true`, one stream per environment); the fetcher doesn't guess;
  - events without `function_name` don't match the filter, so the fetcher returns no samples (empty columns) instead
    of failing; the same when the layer is off (`lambda_insights: false`);
  - `/aws/lambda-insights` not existing yet (layer off in an account that never used Lambda Insights) is read as no
    events, not a failure: the only error the fetcher catches (`ResourceNotFoundException` for that log group).

### `LambdaLogStreamsScalingInfoFetcher` (`aws.lambda_log_streams`, `scaling/lambda_log_streams.py`): written, not bound

- Per tier, a query on `deployment.logs[tier]`: `filter @type = "REPORT" | stats count(*) by @logStream,
  bin(<period_s>)`; the rows per period = one `running` count per tier per period; `ts` = period end; no spans.
- `period_s` constructor parameter, default 60, refused unless whole minutes from 60 to 3600 (the `bin()` unit
  rule under `LogsInsights`).
- Same missing-period and short-read rules as the metric fetcher, with `log_delay_s`.
- Time-range splitting through `LogsInsights`.
- In no list of the `lambda` host; a comment in `hosts/aws.py` says how to bind it.

### Billed cost: `CostExplorerCostFetcher` (`aws.cost_explorer`, `cost/cost_explorer.py`)

#786 "Cost" is the source; this pins down the Lambda host's part. No harness change: `post-run`, `cost.<fetcher>.csv`, the
`CostFetcher` contract and the cost graph exist (see Motivation).

- A `CostFetcher` in `benchmark/ak_bench/fetchers/aws/cost/cost_explorer.py`; `name = "aws.cost_explorer"`; takes
  the shared `AwsClients`.
- **Query:** AWS Cost Explorer `GetCostAndUsage`:
  - filter: tag `ak-bench-run-id` = the deployment id (`<run-id>-<host>-<mode>`, `run.deployment_id`),
    so only this deployment's charges come back;
  - metric **`UnblendedCost`** (no discounts or credits); **daily** granularity; grouped by service (and by usage
    type, only to drop the Logs Insights charge below);
  - window: the UTC days from deploy start to teardown, both included, so every day the deployment was up is read.
- **Rows:** one `CostItem` per day × service (`period_start` / `period_end` = the day, `metric = "UnblendedCost"`).
  The run's billed cost is the sum of the rows.
- **Works from the deployment id alone:** nothing is read from `deployment`, so an empty deployment record (deploy
  stopped before `deployment.json`) still gets its bill. Cost Explorer has one endpoint (`us-east-1`), so no region
  is needed either.
- **Every page is read** (`NextPageToken`).
- **Logs Insights query charges excluded:** charges for CloudWatch Logs Insights queries (data scanned) are dropped,
  even if Cost Explorer attributes them to the tag: they are the benchmark's own fetchers measuring, not AK running
  (#786 Cost).
- Constructing it makes no cloud call, so `hosts/aws.py` still imports without a region or credentials.
- Errors are raised, never swallowed (`FetcherInvoker` logs them; `cost.<fetcher>.csv` isn't written).
- **When it runs:** only through `ak-bench post-run`, which the person runs about a day after `finish`, once Cost
  Explorer has the bill. `finish` then says post-run is needed for the `lambda` host (`post-run needed:
  aws.cost_explorer`). `post-run` writes `cost.<fetcher>.csv` in the deployment folder and draws only the billed cost graph
  (`cost-by-service.png`, through #912's fetcher family → graph map); it can be run again.
- **Whole deployment only:** every step together, never per step (one tag value per deployment, #786 Cost).
- **Prerequisites and permissions** (in the folder README and `benchmark/README.md`):
  - `ak-bench-run-id` activated once as a cost allocation tag in the billing / management account; without it the
    filter returns nothing;
  - the harness caller needs `ce:GetCostAndUsage`.
- **Cost notes:** Cost Explorer bills $0.01 per API request (each page is a request); a post-run reads one or two
  pages per deployment. The `/aws/lambda-insights` log group is shared and untagged, so its ingestion isn't in
  `cost.<fetcher>.csv` (see "Left after teardown"; checked under R7).

### `lambda` host (`benchmark/ak_bench/hosts/aws.py`)

- `HOSTS = {"lambda": Host(platform="aws", fetchers=FetcherSchedule(...))}`, merged into `HostRegistry._BUILTINS`.
- One object per fetcher, shared by the lists (and later by `ecs`):

  | List | Fetchers, in order |
  |---|---|
  | `during_step` | `sqs` |
  | `cooldown_checks` | `sqs` (`settle_window_s = 60`) |
  | `after_step` | none |
  | `after_all_steps` | trace fetcher, `aws.lambda_invocations`, `aws.lambda_insights` (all per step) |
  | `after_teardown` | `aws.cost_explorer` |

- Written, not bound (one fetcher per family): `aws.lambda_report_memory`, `aws.lambda_log_streams` and
  `CloudWatchMetricScalingInfoFetcher("AWS/Lambda", "ConcurrentExecutions", "FunctionName")`, which
  `aws.lambda_invocations` replaced on 2026-12-09 (one value per minute vs one per change).
- No `poll_interval_s` in the host: `sqs` takes `fetchers.sqs.poll_interval_s` (or the default) from `ak-bench.yaml`.
- Importing `hosts/aws.py` makes no cloud call and needs no credentials or region.

### Stages on this host (decided 2026-12-05)

The harness stages are #912's (#786 Run flow): deploy → steps → after-all-steps → plot → finish → post-run a day
later. On this host (fetchers moved to `after_all_steps` 2026-12-06, so a run waits once instead of once per step):

- **Steps:** `sqs` during the step and in the cool-down check only. `after_step` is empty, so a step has no
  after-step wait: the next step starts right after the cool-down.
- **After-all-steps:** waits what is left of `after_all_steps_wait_s` (default 900 s; Lambda runs use at least 300 s,
  set by the Logs Insights ingestion lag of the trace, `REPORT` and Lambda Insights lines the three fetchers read; no
  CloudWatch metric fetcher is bound) since the last step ended, then reads the
  trace, `aws.lambda_invocations` and `aws.lambda_insights` once per step, over that step's
  `[started, ended]`, into its step folder; the next `plot` builds the step CSVs from them.
- **Finish:** `destroy.sh` only; prints `post-run needed: aws.cost_explorer`. `terraform destroy` deletes the
  functions' log groups, which `after-all-steps` reads, so it runs before `finish` (as `run` does).
- **Post-run:** `aws.cost_explorer` writes `cost.<fetcher>.csv` and only the cost-by-service graph is drawn.
- A failed step, after-all-steps or plot in `run` leaves the Lambda deployment up (billing) and prints the `finish`
  command.

### Harness changes moved to #912 (decided 2026-12-05)

Shared harness changes made while building this host were moved to #912, the harness issue, so this issue's diff is
Lambda work, progress logging and the changes in "Harness and ak-py changes made here". Each moved one is described in the #912 spec and the #786 design:

- the WebSocket complete driver sends `"route": "chat"` (AK's default chat route, which every deployment folder keeps:
  `ws_chat_route` unset), and the mock WebSocket server answers a frame without it as API Gateway's `$default` does;
- `per-time-window.csv`: the window that contains the load start (`t_load_up`) is `load` (decided 2026-12-03), and the
  "which slot is time t in" maths is one class, `TimeGrid(start, size_s)` in `ak_bench/time_grid.py`, which this
  issue's `DelayedPeriods` and `LogsInsights._split_points` use;
- deployment folders at `<platform>/<host>/<mode>/` (`<mode>` an AK `execution.mode` name since #1081);
- `--build-ak-local` on `deploy` and `run` (`AK_BENCH_BUILD_AK_LOCAL`), with `ak_source` and `git_dirty` in
  `run-metadata.json`; this issue's `deploy.sh` acts on the flag;
- late cloud data in the fetcher contract: `BaseFetcher.period_s` and `has_data_after()`, used by this issue's
  CloudWatch and Logs Insights fetchers;
- `during_step` polls run start to start (`poll_interval_s: 0` = read again as soon as the last read returns);
- `per-time-window.csv` keeps every value at the time it describes (decided 2026-12-07): one row per window start and
  one per reading time, keyed by `ts`; a point reading on the row at its `ts`, a span value (`period_s`) on the row
  at its period start (clipped to the step start); nothing carried forward; the request columns on the window rows
  only; `step_run.time_window_s` renamed `throughput_latency_window_s`. The graphs draw each reading at its exact
  time (a failed poll leaves no reading: the line joins over it) and a span value flat across its period;
- graph fixes: a line style per fetcher, y-axes from 0, queue panels in the burst timeline, the stage-breakdown average
  and the in-flight caption.

### Harness and ak-py changes made here

Found on the first Lambda runs and kept in this issue (PR #1080) rather than moved to #912:

- **Steady load schedule** (`load/schedule.py`): each client waits a random gap before its first send too, so the
  clients don't all send at 0 (a burst at the start of a steady step); `load_time_s` counts from the first send of
  any client (`t_load_up`). `offsets(client)` became `plans(clients)`.
- **`BaseFetcher.errors(result)`**: problems a fetcher found in the source data (e.g. a `START` line without its
  `END`), logged by `FetcherInvoker` as errors, never stored; `ScalingInfo.errors` carries them for scaling fetchers.
  `fetch_and_store()` returns the result.
- **`BaseFetcher.holds_value`** (default `false`): each point reading is true until the next one, so the graphs draw
  it as steps (`steps-post`), no dots. `aws.lambda_invocations` sets it.
- **`OpenSpans`** (`fetchers/common/open_spans.py`): how many spans are open at each moment, one `(ts, count)` per
  change; `aws.lambda_invocations` counts its invocations with it.
- **Graph tier order** (`results/graphs/step_graphs.py`, `TIER_ORDER`): tier panels top to bottom in the request's
  path (`request_handler`, `runner`, `response_handler`), any other tier after them.
- **ak-py: `RESPONSE_DELIVERED` after the WebSocket send** (`pipeline/response_handler.py`,
  `deployment/aws/serverless/akresponsehandler.py`): traced after `broadcast()`, so AK's send time isn't counted as
  the trip to the client. Tests check the order against the send for Lambda complete and delta and for the pipeline
  handler. Deviation from the issue, which lists AK trace points (#911) as out of scope.

### Progress logging

- Every command writes its progress to the run log and prints the same lines to the console (#786 "Progress
  logging"): deploy / destroy scripts, each step's stages, the request counts every 10 s during the load, each
  cool-down poll (what each check saw, how long it has held), each fetcher read, graphs drawn, the deployment lock
  and a failed step.
- `INFO` lines (a failed step `ERROR`); they change nothing in the run.

### Tests (cloud-free, `benchmark/tests/`)

- Every fetcher, with `botocore.stub.Stubber` or a fake client; test files named uniquely
  (`test_aws_<family>_<source>.py`):
  - `sqs`: both queues, attribute mapping, `is_settled()` through the family base;
  - trace: parsing, non-trace lines skipped, several log groups, earliest stage kept;
  - `ConcurrentExecutions`: period-end `ts`, missing minute → 0 once older than `metric_delay_s`, newer minutes left
    out, short read moved back, empty lookback → zeros, nothing old enough → no samples;
  - `aws.lambda_log_streams`: the same missing-period cases with `log_delay_s`;
  - `aws.lambda_invocations`: query and read-back start per tier timeout, START / END paired by id, a START before
    the step counts from its start, a cold start from `END − Duration − Init Duration`, an init timeout from its
    `INIT_REPORT` on the same log stream (`Phase: invoke` skipped), missing REPORT / unclaimed INIT_REPORT errors, non-matching rows skipped, no tiers → no call; `OpenSpans` on its own (overlaps,
    open before start, never closed, outside the window, close and open in the same millisecond);
  - `aws.lambda_report_memory`: `mem_mb` / `mem_pct` maths, bin-end `ts`, worker = log stream;
  - `aws.lambda_insights`: per-stream and `per_log_stream=false` grouping, events without `function_name`, no
    events;
  - `aws.cost_explorer` (stubbed Cost Explorer responses): the request (tag key and value, `UnblendedCost`, `DAILY`,
    grouping, the window's first and last day), the mapping to `CostItem` rows, pagination, the excluded Logs Insights
    charges, an empty deployment record, and `fetch_and_store` writing `cost.<fetcher>.csv`;
  - `LogsInsights`: a cut-off result split by `recordsMatched`, split points on `align_s`, the half-open
    `@timestamp` filter on every sub-query, recursion, the smallest-range limit, failed status raises;
  - `AwsClients`: one client per (service, region) under concurrent calls.
- Host: `HostRegistry.get("lambda")` passes `validate()`; the lists hold the names in the table above, in order
  (`aws.cost_explorer` in `after_teardown`); no two distinct fetcher objects share a name; post-run's graphs for the
  `lambda` `after_teardown` list are `cost-by-service.png` only, no step graph.
- `tests/test_registries.py`: the built-in list now includes `lambda` (`:13`, `:19`, `:28` assume none).
- The deployment folder isn't run in CI. The by-hand check is the acceptance run below.

### Docs, skills, changelog and config

- `benchmark/ak-bench.example.yaml`: drop `fetchers.aws.ecs_api` (back with #915), so the example deploys `lambda`.
- **Harness-only wording, written for #912 when no host existed; #914 replaces it** (the first host):
  - `benchmark/README.md:7`: "no built-in host yet; ... come with the AWS issues (#917)" → the `lambda` host and
    its folder (`ecs` comes with #915); plus the harness caller's IAM permissions (`sqs:GetQueueAttributes`,
    `logs:StartQuery`, `logs:GetQueryResults`, `cloudwatch:GetMetricData`, `ce:GetCostAndUsage`, plus what Terraform
    needs to deploy) and the cost allocation tag prerequisite.
  - `benchmark/README.md:58`: the `deploy --host ecs` example → `--host lambda`.
  - `benchmark/app/deploy/README.md:5`: "There are none yet: they come with the host issues" → names
    `aws/lambda/websocket/`.
  - `benchmark/ak_bench/hosts/registry.py:8` docstring: "ecs / lambda are added by the AWS issues" → "ecs comes with
    #915". The `(none)` branch of the unknown-host error stays (it is generic).
  - `changelog.d/912.added.md`: drop "No built-in host ships yet" (#912 is unreleased, not in `CHANGELOG.md`).
  - `.agents/skills/ak-dev-bench-new-host/SKILL.md:194-196` ("once `_BUILTINS` holds real hosts, update
    `tests/test_registries.py`") and `:212` ("remove 'no built-in host yet' once the first host lands"): done by
    #914, so they describe the current tests and point to `lambda` as the reference host.
- **Other dev skills:**
  - `ak-dev-bench-new-fetcher/SKILL.md:142-147`: the lock-guarded client cache it asks for now exists; name
    `fetchers/aws/common/` (`AwsClients`, `LogsInsights`, `MetricData`, `DelayedPeriods`) as the helpers to reuse,
    and the `FakeClients` + `Stubber` test pattern (`:199`).
  - `ak-dev-bench-new-client-driver/SKILL.md:118`: the front door's route selection is part of the frame shape (API
    Gateway routes on `$request.body.route`).
  - `ak-dev-bench-architecture`: no change (its code map is already generic).
- **Changelog:** `changelog.d/914.added.md`: `ak-bench`'s first built-in host, `lambda` (AWS Lambda + SQS,
  WebSocket complete), with its deployment folder and AWS fetchers, including the billed cost from Cost Explorer
  through `post-run`. No `fixed` fragment for the chat route: the
  harness is unreleased, so no user ever had the bug.
- #786 `design.md` and `Scratches/25.Benchmarking-Design` (done 2026-11-27, with both artifacts): the decisions in this
  document
  (the chat route in the driver frame, mock delays on every function, short function names,
  the connection handler not tracked, the connection handler's SSM grant, the endpoint's stage, Terraform state in S3,
  the OpenAI key as a Terraform `SecureString`,
  the Lambda Insights region map, no pre-Terraform input check (2026-11-29), the `LogsInsights` split, `bin_s`,
  `per_log_stream`, `metric_delay_s`'s starting default and the after-step wait line), and R1-R4 answered after the
  first run.
- `Scratches/25.Benchmarking-Design/testing-checklist.md` (done 2026-11-27, wait moved 2026-12-06): Lambda runs set
  `step_run.after_all_steps_wait_s` to at least 300 s, for the Logs Insights ingestion lag (see After-all-steps).
- The folder's `README.md` prerequisites also list access to the state bucket, `OPENAI_API_KEY` in the shell for
  a real-agent run, and for the billed cost: `ak-bench-run-id` activated as a cost allocation tag and
  `ce:GetCostAndUsage` for the caller. Its "Running a benchmark" section lists the by-hand commands in stage order
  (`after-all-steps` between the steps and `plot`), says `finish` only runs `destroy.sh` and `post-run` writes the
  billed cost and its graph only, about a day after `finish`, and that a failed `run` is left up.
- `benchmark/app/README.md` / `app/deploy/README.md`: the mock delay variables go to every component that imports
  `agent`, not only the agent runner.

### Acceptance

- As in the issue: deploy / `finish`; tag on every resource; secret only in SSM and the tokens accepted; steady and
  burst steps fill every Lambda column (queue depth both queues, trace stages, `aws.lambda_invocations` per tier,
  memory from Lambda Insights; CPU empty); the cool-down check order; `lambda_insights: false` path; cloud-free tests;
  first real run answers R1-R4; its run log shows deploy → steps (no after-step wait) → after-all-steps (one wait, then
  3 fetchers per step) → plot → finish, and
  `finish` runs only `destroy.sh`; `post-run` about a day after `finish` writes `cost.<fetcher>.csv` and only the billed cost
  graph, and answers R7.

## Non-goals

- ECS, its fetchers and its billed cost (#915). Custom / estimated cost (done by hand).
- WebSocket delta, `rest_async`; image packaging for the request handler, response handler and connection handler.
- Any change to the harness (`run/`, `load/`, `results/`, `fetchers/core/`) other than progress logging and the
  changes in "Harness and ak-py changes made here" (the other harness changes are in #912), or to `ak-deployment/`
  (the connection handler's SSM grant is added by the folder, not the module).
- Removing the shared `/aws/lambda-insights` log group.
- Working around the API Gateway connect quota (500 new connections/s per account and region, burst not adjustable,
  [quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-execution-service-websocket-limits-table.html))
  or the Lambda concurrency quota. They show in the 1000 step's results (record and report only).

## Open questions

- None open. Decided 2026-12-06: every Lambda per-step fetcher moved from `after_step` to `after_all_steps`, which
  #912 now reads per step over each step's range (`per_step`), so the step CSVs and graphs keep the data and the run
  waits once instead of 300 s per step.

Decided 2026-11-27: the connection handler isn't tracked (see Functions); `metric_delay_s` starts at 120 s
until R2; FIFO queues; the OpenAI key through Terraform; Terraform state in S3; the module's network as AK deploys it.

## Check on the first runs (added by this issue)

- ~~Zip size: under Lambda's direct-upload (50 MB) and unzipped (250 MB, layers included) limits with the real
  agent's dependencies plus the Lambda Insights layer.~~ Answered 2026-11-29: 116 MB zipped / 366 MB unzipped with
  one dependency set, over both; since 2026-11-30 the runner is an image (10 GB limit) and the other zips are about
  25 MB zipped / 50–55 MB unzipped (see Packaging). `deploy.sh` prints each package's size.
- Logs Insights split: how many queries a steady 1000 step's trace read needs, and how long it takes; the
  `toMillis(@timestamp)` millisecond filter works as written.
- Teardown: nothing tagged with the deployment id is left.
- ~~The empty `docker` provider needs no Docker daemon.~~ Answered 2026-11-29: an empty one pings the daemon at plan
  time. Moot since 2026-11-30: the runner's image needs the daemon (see Providers).
- 128 MB request handler (AK default): cold-start time and memory use with the app's imports (shows in
  `request_handler` memory and the `sent → REQUEST_HANDLER_START` duration).
- REPORT memory unit: `@memorySize` reads `<memory> × 10⁶` (e.g. `128000000` for 128 MB), so `mem_mb` = ÷ 10⁶ matches the
  configured size and Lambda Insights' `used_memory_max` (AWS's Lambda Operator Guide converts with `/1000/1000`).
- R1-R4 as in #786.
- R7 (#786) for the Lambda host: the `ak-bench-run-id` tag reaches every billed resource (anything untagged or shared,
  such as the account-wide `/aws/lambda-insights` log group, is listed), and Cost Explorer returns the cost of
  torn-down resources when `post-run` reads it after teardown.
