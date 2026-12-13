# #916: AWS benchmark cost (Cost Explorer), implementation plan

Order of work for [spec.md](spec.md) (requirements: [design.md](design.md)). Iterations 1-3 were done on the #914 and
#915 branches and moved here with the code; 4 needs a real run from #914 / #915 and runs about a day after its
`finish`.

## Progress

- [x] Iteration 1: Module `propagate_tags`
- [x] Iteration 2: `CostExplorerCostFetcher`, bound to `lambda` and `ecs`
- [x] Iteration 3: Docs and changelog
- [ ] Iteration 4: `post-run` on real deployments, R7
- [ ] Iteration 5: Custom cost (scope to be agreed)

## Iteration 1: Module `propagate_tags`

- **Goal:** both ECS services of the containerized module copy their tags onto their tasks.
- **Files:** `ak-deployment/ak-aws/containerized/modules/agent-runner/main.tf`,
  `ak-deployment/ak-aws/containerized/modules/rest-service/main.tf`, the module's `README.md`,
  `changelog.d/916.changed.md`.
- **Steps:**
  1. `propagate_tags = "SERVICE"` with its one-line comment in both services: after `launch_type` in the agent runner,
     after `security_group_ids` in the REST service (spec: Module change).
  2. The README line and the changelog fragment (spec: Module change).
- **Closes:** none (the tag on the tasks is checked under R7, iteration 4).
- **Verify:** in `ak-deployment/ak-aws/containerized/`, `TF_DATA_DIR=$(mktemp -d) terraform init -backend=false &&
  terraform validate`; `git diff --stat ak-deployment/` shows only the two `main.tf` files and the README.

## Iterations 2-4: Billed cost (`aws.cost_explorer`), Lambda

- **Goal:** `post-run` on a `lambda` deployment writes `cost.<fetcher>.csv` (UnblendedCost per day × service, by the
  `ak-bench-run-id` tag) and only the billed cost graph; R7 answered.
- **Files:** new `ak_bench/fetchers/aws/cost/{__init__,cost_explorer}.py`; `ak_bench/hosts/aws.py`; new
  `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py`; `tests/hosts/test_aws_hosts.py`;
  `app/deploy/aws/lambda/websocket/README.md`; `benchmark/README.md`; `changelog.d/916.added.md`.
- **Steps:**
  1. `CostExplorerCostFetcher`: request, every page, Logs Insights usage dropped, rows per day × service (spec:
     `CostExplorerCostFetcher`).
  2. `hosts/aws.py`: `cost = CostExplorerCostFetcher(clients)` in `after_teardown`, replacing the "#916" comment
     (spec: `lambda` host).
  3. Tests:
     - new `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py` per the spec's Testing row: the request filter
       (tag key and value, metric, granularity, grouping, window), the mapping to `CostItem` rows, pagination, the
       excluded Logs Insights charges, an empty deployment record, `fetch_and_store` writing `cost.<fetcher>.csv`; no
       `__init__.py` in the new test folder;
     - `tests/hosts/test_aws_hosts.py`: `LAMBDA_LISTS["after_teardown"] = ["aws.cost_explorer"]`; post-run's
       graphs for that list are `cost-by-service.png` only (#912's `FetcherGraphs`).
  4. Folder README: cost prerequisites (tag activation, `ce:GetCostAndUsage`), the `post-run` line, no-`cost.<fetcher>.csv`
     advice, the untagged log group (spec: Folder `README.md`); `benchmark/README.md`: `ce:GetCostAndUsage` and the
     tag prerequisite; the changelog fragment mentions the billed cost.
  5. Activate `ak-bench-run-id` as a cost allocation tag before the #914 acceptance run's deploy, if not yet.
  6. By hand, about a day after the #914 acceptance run's `finish` (which prints `post-run needed: aws.cost_explorer`):
     `ak-bench post-run --deployment $DEP`; check `cost.<fetcher>.csv` (rows per day × service, the deploy-to-teardown days,
     no Logs Insights `DataScanned-Bytes` charge) and `graphs/cost-by-service.png`; run it again and check the rows
     are replaced, not doubled.
  7. Answer R7: compare the tagged services with what the deployment creates (Lambda, SQS, API Gateway, CloudWatch
     Logs, SSM, ECR, ...), list anything untagged or shared (the `/aws/lambda-insights` log group), and confirm the
     torn-down resources' cost is returned. Record it in #786 `design.md` and `Scratches/25.Benchmarking-Design/`
     (both artifacts), and confirm the Logs Insights usage type name seen in the bill.
- **Verify:** `uv run pytest -q tests/fetchers/aws/cost tests/hosts`, then the full suite and lint as in #914's iteration 8;
  steps 6-7 by hand.

## Iteration 4 (ECS): Billed cost, a day after #915's acceptance run

- **Goal:** `post-run` writes the billed cost of the ECS deployment.
- **Steps:**
  1. `ak-bench post-run --deployment <id>` about a day after `finish`.
  2. Check `cost.aws.cost_explorer.csv` has an `Amazon Elastic Container Service` row (Fargate tagged through DD4).
- **Verify:** the CSV and `graphs/cost-by-service.png` exist; the ECS row is non-zero.

## Iteration 5: Custom cost

- Scope to be agreed with the maintainer (issue #916), then designed here before it is built.
