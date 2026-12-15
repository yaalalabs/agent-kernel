# #916: AWS benchmark cost (Cost Explorer), implementation spec

- **Issues:** #916
- **Follows:** `design.md`
- **Readers:** the agent that implements it, then a maintainer spot-checking.

How [design.md](design.md) is built. Moved here from the #914 and #915 specs, where it was first written.

## Design

### Layout of new and changed files

```
ak-deployment/ak-aws/containerized/
├── README.md                              # tasks carry their service's tags
├── modules/agent-runner/main.tf           # aws_ecs_service.agent_runner: propagate_tags = "SERVICE"
└── modules/rest-service/main.tf           # module "ecs_service": propagate_tags = "SERVICE"
changelog.d/
├── 916.added.md                           # the billed cost
└── 916.changed.md                         # the module change
benchmark/
├── README.md                              # ce:GetCostAndUsage, cost allocation tag
├── ak_bench/
│   ├── fetchers/aws/cost/cost_explorer.py # CostExplorerCostFetcher
│   └── hosts/aws.py                       # cost in lambda's and ecs's after_teardown
├── app/deploy/aws/lambda/websocket/README.md   # billed cost prerequisites, post-run
├── app/deploy/aws/ecs/websocket/README.md      # the same; main.tf comment names propagate_tags
└── tests/
    ├── fetchers/aws/cost/test_aws_cost_cost_explorer.py
    └── hosts/test_aws_hosts.py            # after_teardown == ["aws.cost_explorer"]; post-run graph
```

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
- `changelog.d/916.changed.md`: "Terraform (`ak-aws` containerized): both ECS services set `propagate_tags =
  "SERVICE"`, so their tasks carry the service's tags and tag-based cost reports include Fargate tasks. On the next
  `terraform apply` the REST service rolls its tasks; agent runner tasks get the tags as they are replaced." (The
  upstream service module defaults `force_new_deployment = true`; the agent runner's own `aws_ecs_service` doesn't.)

Nothing else in `ak-deployment/` changes.

### Folder `README.md`s

Billed cost (added with `aws.cost_explorer`):

- Prerequisites: `ak-bench-run-id` activated once as a cost allocation tag in the billing / management account
  (Billing console → Cost allocation tags; without it Cost Explorer's tag filter returns nothing, and costs show only
  from activation on); `ce:GetCostAndUsage` for the harness caller.
- "Running a benchmark": the commands end with `post-run`, after `finish`; the `post-run` line is
  `# about a day after finish: billed cost (cost.<fetcher>.csv + its graph only)`; a sentence says it can be run again (a later
  run picks up late charges), that the cost covers the whole deployment, never one step, and that post-run draws only
  the cost-by-service graph. The `run` paragraph says `post-run` stays a separate command.
- No `cost.<fetcher>.csv` after `post-run`: check the tag activation, wait for Cost Explorer (up to a day or more), and run
  `post-run` again.
- "Left after teardown" (Lambda only): the `/aws/lambda-insights` log group's charges aren't in `cost.<fetcher>.csv` (untagged, shared).

`benchmark/README.md` (next to the caller IAM list from #914 / #915): `ce:GetCostAndUsage` and the cost allocation
tag prerequisite.

The ECS folder's README gets the same, without the Lambda Insights log group line; its "What it deploys" says the
run tag is copied onto each task by the module's `propagate_tags`.

### `CostExplorerCostFetcher` (`cost/cost_explorer.py`, `name = "aws.cost_explorer"`)

```python
class CostExplorerCostFetcher(CostFetcher):
    """Billed cost of one deployment per UTC day x service, from Cost Explorer, by the ak-bench-run-id tag."""

    name = "aws.cost_explorer"
    TAG = "ak-bench-run-id"
    METRIC = "UnblendedCost"
    REGION = "us-east-1"                # Cost Explorer's one endpoint
    EXCLUDED_SERVICE = "AmazonCloudWatch"  # Logs Insights query charge: the benchmark measuring, not AK running
    EXCLUDED_USAGE = "DataScanned-Bytes"   # Timestream bills a usage type with the same suffix, so the service is checked too

    def __init__(self, clients: AwsClients, **kwargs): ...   # no client made here
    def fetch(self, run: RunInfo, deployment: Deployment, start: datetime, end: datetime) -> CostInfo: ...
```

- **The exception to the fetchers' empty-deployment rule (#914 spec):** it reads nothing from `deployment` (neither `resources` nor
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
    `USE1-DataScanned-Bytes`, `USE2-DataScanned-Bytes`, `Global-DataScanned-Bytes`).
  - `NextPageToken` from the previous page while the response has one; every page is read.
- **Mapping:** for each `ResultsByTime[]` entry and each of its `Groups[]` (`Keys = [service, usage_type]`): skip a
  group whose service is `AmazonCloudWatch` and whose usage type ends with `DataScanned-Bytes` (this also drops
  `<region>-Omni-DataScanned-Bytes`, Logs Insights queries billed as CloudWatch Omni); else add
  `float(Metrics["UnblendedCost"]["Amount"])` to (day, service). One
  `CostItem(period_start, period_end, service, usd, "UnblendedCost")` per (day, service), with
  `period_start` / `period_end` = the entry's `TimePeriod.Start` / `End` as UTC midnight datetimes. Days with no
  groups give no rows; zero amounts are kept as 0. Pages may repeat a day (Cost Explorer pages by group), so the sum
  is over every page before the rows are made.
- **Rows on re-run:** `post-run` reads with `replace=True`, so once the new read succeeded the fetcher's old
  `cost.<fetcher>.csv` is deleted and the new rows written: a second `post-run` replaces each day × service with the newer amount.
- **Errors:** every `ClientError` (missing `ce:GetCostAndUsage`, `DataUnavailableException`, throttling) raises;
  nothing is caught. A wrong amount type raises `ValueError`. `cost.<fetcher>.csv` is then not written.
- Stateless: per-call state (the page token, the sums) in locals.

### Hosts (`hosts/aws.py`)

```python
cost = CostExplorerCostFetcher(clients)
# in both the lambda and the ecs FetcherSchedule:
            after_teardown=[cost],  # run by `ak-bench post-run`, about a day after finish
```

### Behavioural changes

1. **`finish` on a `lambda` or `ecs` deployment prints `post-run needed: aws.cost_explorer`** instead of "post-run
   not needed"; `post-run` on it writes `cost.<fetcher>.csv` and only the billed cost graph, through #912's
   `FetcherGraphs`.
2. **The containerized module's ECS tasks carry their service's tags** for every module user (DD4). Tags are free,
   and AWS applies them only to tasks started after the change.

## Error handling

| Failure | Where it surfaces |
|---|---|
| Cost Explorer refuses or fails (no `ce:GetCostAndUsage`, `DataUnavailableException`, throttling) | raised; logged as `fetcher aws.cost_explorer in after_teardown failed: ...`; no `cost.<fetcher>.csv`; `post-run` can be run again |
| Tag not activated as a cost allocation tag, or post-run too early | no error: Cost Explorer returns no groups, so no `cost.<fetcher>.csv` is written (`KeyedCsv.append` writes nothing for no rows) and no cost graph is drawn; the README says to check the activation and re-run later |

**Per-operation cost:** `aws.cost_explorer`: one `GetCostAndUsage` per page, $0.01 each, once per `post-run` (one or
two pages per deployment); not on any step path.

## Testing

| File | What it checks |
|---|---|
| `tests/fetchers/aws/cost/test_aws_cost_cost_explorer.py` | the request (Stubber `expected_params`): tag `ak-bench-run-id` = `run.deployment_id` with `EQUALS`, `UnblendedCost`, `DAILY`, `GroupBy` SERVICE + USAGE_TYPE, `Start` = deploy day and `End` = teardown day + 1 (a run across UTC midnight covers both days); client asked for `("ce", "us-east-1")`; groups → one `CostItem` per day × service with usage types summed and `metric == "UnblendedCost"`; two pages read through `NextPageToken`, a day split over both pages summed; `AmazonCloudWatch` `USE2-DataScanned-Bytes`, `DataScanned-Bytes`, `Global-DataScanned-Bytes` and `USE1-Omni-DataScanned-Bytes` groups dropped; another service's `DataScanned-Bytes` usage (`Amazon Timestream`) kept; an empty `Deployment("", {}, {}, {}, {})` gives the same request; no groups → empty `CostInfo`; a `ClientError` raises; `fetch_and_store` writes `cost.<fetcher>.csv` with the `aws.cost_explorer` fetcher column; constructing it makes no client |
| `tests/hosts/test_aws_hosts.py` | `after_teardown == ["aws.cost_explorer"]` for `lambda` and `ecs`; post-run's graphs for the `lambda` `after_teardown` list are `cost-by-service.png` only, no step graph |
