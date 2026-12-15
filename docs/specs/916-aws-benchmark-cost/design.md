# #916: AWS benchmark cost (Cost Explorer)

- **Issues:** #916 (sub-issue of #913)
- **Status:** Draft. The billed cost sections below were written and approved under #914 (Lambda) and #915 (ECS),
  then moved here unchanged.
- **Readers:** the maintainer who approves it, then the agent that writes `spec.md` from it.

Records what each benchmark run costs on AWS: the billed cost from Cost Explorer, read by `ak-bench post-run` about
a day after teardown, for the `lambda` (#914) and `ecs` (#915) hosts. The system design is
`docs/specs/786-benchmark-system/design.md` (PR #893), section "Cost". The harness side (`post-run`, the `CostFetcher`
family, `cost.<fetcher>.csv` and the cost graph) is #912's; the hosts and the `ak-bench-run-id` tag on their
resources are #914's and #915's.

## Motivation

- **Billed cost has a home but no AWS fetcher.** The `CostFetcher` family and its `store()` writing `cost.<fetcher>.csv` exist
  (`benchmark/ak_bench/fetchers/core/cost.py:24-32`); `post-run` runs the host's `after_teardown` list for (deploy
  start, teardown) and draws only those fetchers' graphs (`FetcherGraphs`, `run/commands.py:325-330`); `finish`
  prints whether post-run is needed (`:307`); the cost graph draws `cost.<fetcher>.csv` (`results/graphs/cost_graph.py:10-18`). Before this issue
  the `lambda` and `ecs` hosts had no `after_teardown` fetcher, so a run had no billed cost; this issue binds
  `aws.cost_explorer` in both (`hosts/aws.py`, see "Billed cost").
- **Fargate tasks won't carry the run tag** (DD4). Neither ECS service sets `propagate_tags`: the agent runner's
  `aws_ecs_service` has none (`ak-deployment/ak-aws/containerized/modules/agent-runner/main.tf:368-386`), and the
  rest service module's default is `null` (`terraform-aws-modules/ecs` 6.10.0, `modules/service/variables.tf:250-254`).
  ECS copies tags onto a task only when `propagateTags` is set when the task is created, and Cost Explorer needs it
  ([ECS tagging troubleshooting](https://aws.amazon.com/premiumsupport/knowledge-center/ecs-troubleshoot-tagging-tasks/),
  [`AWS::ECS::Service`](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-ecs-service.html)).
  Without it, the Fargate compute (the biggest cost) is missing from `cost.aws.cost_explorer.csv`.

## Design decisions

- **DD4: Fargate tasks get the run tag through the module: `propagate_tags = "SERVICE"`** (decided 2026-12-13).
  - Chosen: set it on both ECS services in `ak-deployment/ak-aws/containerized` (the agent runner's `aws_ecs_service`
    and the rest service's `ecs_service` module call). Each task then carries the service's tags, including the
    `default_tags` the folder sets.
  - Rejected: `aws ecs update-service --propagate-tags` in `deploy.sh` (drifts from the Terraform state); accepting
    untagged tasks (the billed cost would miss Fargate compute).
  - Why it's safe for every module user: tags cost nothing, and a normal app just gets its service tags on its tasks.

## Requirements

### Billed cost: `CostExplorerCostFetcher` (`aws.cost_explorer`, `cost/cost_explorer.py`)

#786 "Cost" is the source; this pins down the `lambda` and `ecs` hosts' part. No harness change: `post-run`, `cost.<fetcher>.csv`, the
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
  (#786 Cost). Only `AmazonCloudWatch` rows whose usage type ends in `DataScanned-Bytes` are dropped: Amazon
  Timestream bills a usage type with the same ending, and that cost is kept (AWS Price List, checked 2026-12-15).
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
  `cost.<fetcher>.csv` (#914 design, "Left after teardown"; checked under R7).

### Module change (`ak-deployment/ak-aws/containerized/`)

- Both ECS services set `propagate_tags = "SERVICE"` (DD4). Nothing else in the module changes.
- A changelog fragment for it (`changelog.d/916.changed.md`). The ECS folder uses it at once through the local
  path (#915 DD3).

### Hosts (`benchmark/ak_bench/hosts/aws.py`)

- `lambda` and `ecs` share one `cost = CostExplorerCostFetcher(clients)` object, in `after_teardown` (run by
  `ak-bench post-run`, about a day after `finish`). `finish` then prints `post-run needed: aws.cost_explorer`.

### Docs and changelog

- `benchmark/README.md`: `ce:GetCostAndUsage` for the caller and the cost allocation tag prerequisite; the stage list's
  post-run line names `lambda, ecs: cost`.
- Both deployment folder READMEs: the billed cost prerequisite, the `post-run` line in "Running a benchmark", the
  post-run paragraph (whole deployment, never one step; can be run again; no CSV → check the activation and re-run
  later); on Lambda, the `/aws/lambda-insights` log group's charges aren't in the CSV (untagged, shared).
- `changelog.d/916.added.md` (the billed cost) and `changelog.d/916.changed.md` (the module's `propagate_tags`).

## Definition of done

- [ ] `post-run` writes `cost.aws.cost_explorer.csv` for a torn-down `lambda` deployment and for a torn-down `ecs`
  deployment (with an `Amazon Elastic Container Service` row), and draws only the cost-by-service graph.
- [ ] R7 answered: the tag reaches every billed resource, and Cost Explorer returns the cost of torn-down resources.
- [ ] **Standard items:** tests; `make lint-check-all`; docs; dev skills; changelog.

## Non-goals

- LLM token cost; cost per step (the AWS bill can't split steps).
- Any estimated cost (from prices × usage): the cost is only what Cost Explorer bills.

## Check on the first runs

- R7 (#786) for the Lambda host: the `ak-bench-run-id` tag reaches every billed resource (anything untagged or shared,
  such as the account-wide `/aws/lambda-insights` log group, is listed), and Cost Explorer returns the cost of
  torn-down resources when `post-run` reads it after teardown.
- **R7:** the run tag reaches every billed ECS resource (Fargate tasks, NLB / ALB, VPC Link, the backlog Lambda).
  The Container Insights log group is untagged (DD6). Anything untagged is listed as a fixed allocation.
