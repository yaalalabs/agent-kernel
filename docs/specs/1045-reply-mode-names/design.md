# #1045: One name per reply mode — remove the `execution.mode` × `message_type` pair

`execution.mode` and `execution.message_type` describe one decision between them, and 2 of their 8
combinations cannot be delivered. This change gives each of the 6 working combinations a single
`execution.mode` name and removes `message_type`. The old spellings are removed rather than
deprecated: each one fails at load, naming its replacement.

## Motivation

- Two settings, one decision: the invocation (`config.py:920`) and the reply granularity
  (`config.py:928`). Every call site reads them only through four derived properties
  (`config.py:982-1005`) — the pair itself is never needed downstream.
- 2 of the 8 pairs are unusable and are caught by a validator rather than by the type
  (`_check_message_type`, `config.py:960-979`): `rest_async` + `delta` (polling returns one stored
  reply) and `realtime` + `complete` (realtime always streams).
- Validation is split across layers, so unusable configurations survive `terraform plan`:
  - Lambda's Terraform accepts `rest_sync` + `delta`; the Lambda router raises at init
    (`rest_lambda.py:52`).
  - Terraform checks `message_type` only against `complete`/`delta`, never against the mode
    (`ak-aws/serverless/variables.tf:70`, `ak-aws/containerized/variables.tf:309`).
  - The Helm chart injects both with no validation at all (`configmap-env.yaml:15-18`).
- Each stack already carries a per-stack allowed list for the mode — ECS four
  (`ak-aws/containerized/variables.tf:300`), Lambda three (`ak-aws/serverless/variables.tf:61`),
  GCP two (`ak-gcp/containerized/variables.tf:303`). But what a stack can serve is the
  *combination*, which that list cannot express without the new names.

## Requirements

### The names

`execution.mode` takes these six and nothing else; `ExecutionMode` (`model.py:316`) holds no others.

| New name | Replaces | Reply delivery |
|---|---|---|
| `rest` (default, unset) | `rest_sync` + `complete` | one JSON reply, caller waits |
| `rest_streaming` | `rest_sync` + `delta` | SSE |
| `rest_polling` | `rest_async` + `complete` | submit, then poll |
| `websocket` | `async` + `complete` | one WebSocket message |
| `websocket_streaming` | `async` + `delta` | WebSocket chunks |
| `realtime` | `realtime` (+ `delta`) | realtime sockets |

- The two unusable pairs get no name, so `_check_message_type` has nothing left to reject and goes.
- Unset `mode` still means `rest`. `realtime` still streams.

### Configuration (`core/config.py`)

- **No new fields.** One field removed (`message_type`), one field's allowed values changed
  (`mode`). Nothing else in the `execution` block moves.
- Two `mode="before"` validators raise `AKConfigError`, following the shape already there for the
  removed `stream` mode (`config.py:914-957`), with the messages as `ClassVar`s so tests can assert
  them:
  - `message_type` present in the incoming data → error naming the new mode. Needed because
    `_ExecutionConfig` does not forbid extra keys, so a deleted field would otherwise be ignored in
    silence. Verified that this also catches the env var: `AK_EXECUTION__MESSAGE_TYPE=delta`
    arrives as `{'message_type': 'delta', ...}` in the before validator of a nested model that
    declares no such field.
  - An old `mode` value → error naming its replacement. `rest_sync` and `async` name **both** of
    theirs, since the old value alone does not say which was meant.
- `STREAM_MIGRATION_MESSAGE` is rewritten — it currently tells the reader to set the very pair this
  change removes.
- The three booleans keep their names, meanings and types, so their readers do not change:
  `is_websocket` → either WebSocket name; `is_delta` → either streaming name (still false for
  `realtime`); `is_sse` → `rest_streaming`.
- `resolved_message_type` and `ReplyMessageType` (`model.py:335`) are **deleted**. Once one name
  fixes the whole pair, "how much of the reply" is no longer a separate question — `mode` answers
  it. Neither has a reader left: the property's two call sites are the startup log
  (`io_handler.py:96`, which drops the field) and the Lambda webhook guard (`webhook_host.py:126`,
  replaced by an allowed-names list). The enum appears in three source files and is exported from
  neither `agentkernel.core` nor `agentkernel`, so no public name is withdrawn.

### Python startup checks

Each keeps its current rule and reads the new names; none is added or dropped. Only the messages
and the values they compare change.

| Where | Reads | Change |
|---|---|---|
| `io_handler.py:96,137,227` | log, realtime selection, REST topology gate | log drops `message_type=`; gate reads the booleans, so confirm rather than assume |
| `ws/gateway.py:85` | `is_websocket` | message names `async`; must name both WebSocket names |
| `gcp/akcloudrun.py:122` | `is_websocket`, `REALTIME` | message must name `rest` and `rest_polling` |
| `rest_lambda.py:52` | `is_sse` | message must name `rest_streaming` and `websocket_streaming` |
| `webhook_host.py:94,118-131` | `REST_MODES` then `message_type` | one allowed list (`rest`, `rest_polling`) subsumes both; the second check goes |

### Where each name is allowed

Unchanged from today. This is what each stack's Terraform list and each startup check must agree on.

| Name | ECS | Lambda | Kubernetes | GCP |
|---|---|---|---|---|
| `rest` | yes | yes | yes | yes |
| `rest_streaming` | yes (warns without Redis/Valkey) | **no** | yes (needs a chunk-capable store) | yes |
| `rest_polling` | yes (queue mode) | yes (queue mode) | yes | yes |
| `websocket` | yes | yes | yes | **no** |
| `websocket_streaming` | yes | yes | yes | **no** |
| `realtime` | yes | **no** | yes | **no** |

Lambda webhooks (Slack and the other platform adapters) stay whole-reply only: `rest` or
`rest_polling`.

### Terraform (ECS, Lambda, GCP)

- `execution_mode` is validated against one allowed-names list per stack, from the table above.
  Lambda's omits `rest_streaming` and `realtime`; GCP's omits both `websocket*` and `realtime`.
  This is what moves Lambda + `rest_streaming` from a startup crash to a `terraform plan` failure.
- The `message_type` variable is removed from all four root modules and the two ECS child modules.
  A stale `message_type` in a `.tfvars` only warns, so the `execution_mode` validation message is
  what carries the migration.
- **ECS must inject `AK_EXECUTION__MODE` for every mode, not only the WebSocket ones.** Today it is
  injected only inside the WebSocket/realtime branches (`modules/rest-service/main.tf:55`,
  `modules/agent-runner/main.tf:40`) while `message_type` is injected unconditionally; Lambda
  (`serverless/state.tf:635`) and GCP (`*/queue_mode.tf:32`) already inject it always. Left as-is,
  `execution_mode = "rest_streaming"` would pass `plan` and never reach the container, and an SSE
  deployment relying on Terraform's `message_type = "delta"` alone would silently stop streaming —
  the exact failure this change exists to prevent.
- Expressions keyed on an old value are rekeyed: `is_websocket_mode` to both WebSocket names
  (`ak-aws/containerized/state.tf:25`, `ak-aws/serverless/state.tf:39`); `rest_async` to
  `rest_polling` (`containerized/state.tf:86`, `serverless/state.tf:77`, both GCP `state.tf`); the
  SSE `check` block to `rest_streaming` alone, dropping its `message_type` term
  (`containerized/state.tf:103-109`); the agent-runner's injection list to the WebSocket names plus
  `realtime` (`modules/agent-runner/main.tf:39`).
- `AK_EXECUTION__MESSAGE_TYPE` is no longer injected anywhere.

### Helm (`ak-deployment/ak-k8s`)

- A `fail` when `execution.mode` is not one of the six, naming the replacement for each old value.
  Follows the `fail` precedent in `templates/_helpers.tpl:184-199`.
- `execution.messageType` is removed from `values.yaml` and `templates/configmap-env.yaml`, and
  `fail`s when set — an unknown values key is otherwise ignored in silence.

### House patterns

- **Pluggability does not apply**: this is a closed configuration enum, not a touchpoint with an
  external system. No ABC, factory or dotted-path branch.
- **Classes, not scripts**: the migration messages are `ClassVar`s on `_ExecutionConfig` beside the
  validators that read them. No new module-level function, no new component.
- **No new configuration** — recorded so a reviewer can confirm it.

### Migration

- Breaking change: a `breaking` changelog fragment and `!` in the commit subject.
- Every old spelling fails at load naming its replacement — `config.yaml`, `AK_EXECUTION__MODE`,
  `AK_EXECUTION__MESSAGE_TYPE`, `terraform plan`, `helm template`. Nothing is silently remapped,
  because remapping a bare `rest_sync` would quietly turn an SSE deployment into a JSON one.
- Docs get an old-pair → new-name migration table and the upgrade order (image first, then stack).
- Surfaces to update, counted at the time of writing: 42 example `config.yaml` with an `execution`
  block (11 setting `message_type`), 21 example `main.tf`, ~35 docs pages, 34 test files.

### Breakage to handle

Found by sweeping the repository for consumers of the old names; each is in scope.

- **CI**: `.github/workflows/chart-test.yaml:78-83` renders with `--set execution.messageType=delta`
  and greps the output for `AK_EXECUTION__MESSAGE_TYPE: "delta"`. It must render
  `execution.mode=websocket_streaming` and assert the mode.
- **Bundled skills ship inside the wheel and teach the old names**:
  `skills/ak-cloud-deploy/SKILL.md` (lines 7, 47-50, 78, 485-705, 817) and
  `skills/ak-add-integration/SKILL.md:70`. An agent reads these and then writes a user's
  `config.yaml` and `main.tf`, so stale skills generate configurations that now fail at load.
- **Three artifacts release separately, and examples pin the published ones**: the wheel, the
  Terraform registry modules and the OCI Helm chart are all at `0.10.2`, and examples pin the module
  version (`examples/aws-containerized/openai-stream/deploy/main.tf:3-4`). In CI this does not
  bite — `scripts/deploy/inject_dependencies.py` rewrites each `yaalalabs/ak-*` source to the
  branch's own `ak-deployment/` path, so integration tests run against the modules this change
  edits, and the examples are updated in the same PR. It bites a **user** who copies an example
  between this merge and the next release: their `main.tf` would send a new name to the published
  `0.10.2` module, which rejects it. The migration docs say to upgrade the module version and the
  package together.
- **Frozen versioned docs keep the old names**: `docs/versioned_docs/version-0.10.1/` is a snapshot
  of that release. Only `docs/docs/` moves.

Checked and **not** affected:

- The mode is never serialized — absent from the queue envelope (`pipeline/envelope.py`) and from
  response store records, so nothing in flight or stored needs migrating.
- Azure's Terraform declares no `execution_mode` or `message_type` (`ak-deployment/ak-azure`).
- Version skew during a rolling deploy fails at container start rather than running degraded.

## Non-goals

- More than one mode per deployment (#985).
- New channels or platform support; Lambda streaming is #894.
- Changing where any mode is allowed, or which startup check owns which rule.
- Changing `StreamChunk`, the queue envelope, or any message attribute.
- Giving the Helm chart the SSE response-store check ECS has as a Terraform `check`
  (`ak-aws/containerized/state.tf:103-109`). The chart never had one and the Python backstop
  (`io_handler.py:239`) catches the same configuration at pod start both before and after this
  change — a pre-existing gap this rename neither creates nor worsens. Worth its own issue.

## Open questions

- None outstanding.
