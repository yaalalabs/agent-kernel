---
sidebar_position: 4
---

# Scheduled Tasks

Open Agent Kernel (OAK) can **defer and repeat chat execution**: a chat request that carries a `schedule` block is
not run — it is registered as a scheduled task and acknowledged with **HTTP 202**. When an occurrence is
due, the configured provider delivers the stored prompt into the input queue as a plain chat request, and
the normal execution path runs it.

## Overview

| Concern | What it means |
| --- | --- |
| **Enablement** | The presence of a `schedule` block in `config.yaml` enables deferring and the agent tools — no code change. The management routes are a separate opt-in: the app mounts `ScheduleRESTRequestHandler`. |
| **Creation** | Three paths, one implementation: the `schedule` block on a chat request, the `create_schedule` agent tool, or a direct `ScheduleManager` call. There is deliberately **no** `POST /api/v1/schedules`. |
| **Provider** | Owns the timers and fires each occurrence — `local` (in-process thread) or `eventbridge` (AWS EventBridge Scheduler). |
| **Store** | Persists the task records — `in_memory`, `redis`, `valkey`, or `dynamodb`. |
| **Management** | `GET` / `PUT` / `DELETE /api/v1/schedules` for listing, amending, pausing and cancelling. |
| **Ownership** | Every task belongs to the principal that created it, stored under its subject as `user_id`; reads and changes are checked against it, and each occurrence runs as that principal. |

### Key Design Decisions

- **A schedule block means "not now".** The check runs at the top of all four `ChatService` entry points,
  before validation and agent selection, so every chat surface behaves identically. The caller gets an
  acknowledgement carrying the task id, not an agent reply.
- **The owner is the authenticated principal.** A `schedule` block on a request nothing authenticated is
  refused with 403 (`scheduling requires an authenticated principal`), so deferring needs an `identity`
  block in `config.yaml` and a bearer credential on the request. The task is stored under the
  principal's subject, every later read and change is checked against it, and the owner's principal is
  frozen into the task so each occurrence runs as that caller. A `user_id` in the body is a 400.
- **The occurrence is a plain chat request.** The fired trigger carries no `schedule` key — otherwise
  firing a schedule would register another one.
- **Deferred requests create no thread.** `AgentThreadRequestHandler` checks for the `schedule` block
  before recording, so a deferral neither creates a thread nor records messages. The occurrences that
  later fire do.
- **The provider and store are validated as a pair at startup**, not at first use — see
  [Topology Constraints](#topology-constraints).

:::caution Scheduling needs the queue pipeline
Occurrences are delivered *into the input queue*, so scheduling requires the queue-mode execution
pipeline. On a laptop the `in_memory` transport satisfies this inside one process; on AWS it means
`queue_mode = true`.
:::

## Enabling Scheduling

Add a `schedule` block to `config.yaml`. A bare block works — its defaults (`local` provider,
`in_memory` store) are what local development needs:

```yaml
schedule:
  provider:
    type: local           # local | eventbridge, or a dotted path to a ScheduleProvider
  store:
    type: in_memory       # in_memory | redis | valkey | dynamodb, or a dotted path to a ScheduleStore
  # agents: [planner]     # agents the schedule tools attach to; omitted = all agents

execution:
  mode: rest_sync
  queues:
    type: in_memory
```

That block alone is enough to defer chat requests and to give every agent the schedule tools. The
management routes are mounted by the app, the way the Slack and thread handlers are — mounting them is
also what resolves the provider/store pairing, so an unusable combination fails the app build rather
than the first request:

```python
from agentkernel.pipeline import IOHandler
from agentkernel.schedule import ScheduleRESTRequestHandler

if __name__ == "__main__":
    # config.yaml selects the in_memory transport, so this boots the whole single-process pipeline;
    # the passed handlers are mounted alongside the pipeline's own chat route.
    IOHandler.run(handlers=[ScheduleRESTRequestHandler()])
```

An app that mounts nothing still defers and still gets the agent tools — it just serves no
`/api/v1/schedules` routes.

On AWS Lambda the request handler is not FastAPI, so `ScheduleRESTRequestHandler` cannot be mounted.
Serve the same routes with `Lambda.register` handlers that call `ScheduleManager` directly; the task id
arrives as the `{task_id}` path parameter (see the
[AWS serverless guide](../deployment/aws-serverless.md#scheduling-eventbridge-scheduler) and
`examples/aws-serverless/schedule-openai`).

Cron parsing needs the `cron` extra:

```bash
uv add "agentkernel[cron]"
```

## Chat Request Fields

The `schedule` block on any JSON chat request (`POST /api/v1/chat`):

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `at` | string | — | ISO-8601 **local wall-clock** timestamp for a one-time run. No UTC offset; must be in the future. |
| `cron` | string | — | Standard **5-field** cron expression for a recurring run. |
| `timezone` | string | `UTC` | IANA timezone the expression is evaluated in. |
| `session_mode` | `reuse` \| `new` | `reuse` | Continue the originating session, or give each occurrence a fresh one. |

Exactly one of `at` / `cron` must be given.

:::note Multipart requests cannot carry a schedule
The three multipart chat routes take no `schedule` form field. Schedule a chat over the JSON route.
:::

### Deferring a one-time chat

```bash
curl -i -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Send me the daily summary", "session_id": "ses-1",
       "schedule": {"at": "2030-01-31T09:00:00", "timezone": "Asia/Colombo"}}'
```

The acknowledgement comes back as **202**, not 200 — the request was accepted, not executed:

```http
HTTP/1.1 202 Accepted
content-type: application/json

{"result":"{\"status\": \"SCHEDULED\", \"scheduled_task_id\": \"74ca19a5-...\", \"session_id\": \"ses-1\"}","session_id":"ses-1"}
```

The 202 surfaces on every REST surface: direct mode, through the pipeline waiter/poller, and on both
AWS deployments — ECS and Lambda — where the queue runners forward it as a `status_code` attribute.
Streaming surfaces yield the
acknowledgement as a single terminal chunk — deliberately not an error chunk, since deferring was the
requested outcome.

**202 also means "paused for a human"** since [Human in the Loop](human-in-the-loop.md) — a run that
stopped to ask a person something. The `status` key tells them apart: a deferred request carries
`"SCHEDULED"`, a paused one `"PAUSED"`. A request carrying both `schedule` and `resume` is rejected
with a 400.

### Deferring a recurring chat

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Send the weekly report", "session_id": "ses-2",
       "schedule": {"cron": "0 9 * * 1", "timezone": "Asia/Colombo", "session_mode": "new"}}'
```

An unusable schedule is rejected at creation rather than at fire time:

```http
HTTP/1.1 400 Bad Request

{"detail":{"error":"schedule 'at' must be in the future: '2020-01-01T09:00:00' has already passed in UTC","session_id":"ses-1"}}
```

So is a schedule for an agent that does not exist: a request naming one is a `404` (`Agent '<name>' not found`), as it is on a chat request that runs straight away. A request that comes in by the REST API gets the same `404` for an agent whose `surfaces` leaves out `rest`: what a caller cannot run now, it cannot schedule. The task keeps the surface it was created by (`surface` on the record: `rest` for a chat request, `null` for a task an agent created with the schedule tool), and each occurrence is served the agents that request would have been. So a task that names no agent runs the first agent on that surface, and an occurrence whose agent has since been removed, or taken off the surface, is [skipped](#skipped-occurrences). A task with no surface is not governed by `surfaces`.

## Managing Schedules

```bash
# List the caller's schedules, most recently updated first (cursor-paginated)
curl -H "Authorization: Bearer $ALICE_TOKEN" "http://localhost:8000/api/v1/schedules?limit=20"

# Read one (403 when another principal owns it)
curl -H "Authorization: Bearer $ALICE_TOKEN" http://localhost:8000/api/v1/schedules/{task_id}
```

A task record reads back as:

```json
{
  "task_id": "ae9a043b-27f7-480f-8655-5903fbfd200a",
  "user_id": "alice",
  "principal": {"subject": "alice", "kind": "user", "provider": "static", "namespace": "static",
                "groups": [], "roles": [], "claims": {}, "actor": null, "credential_ref": null},
  "prompt": "Send the weekly report",
  "agent": null,
  "session_id": "ses-2",
  "surface": "rest",
  "spec": {"at": null, "cron": "0 9 * * 1", "timezone": "Asia/Colombo", "session_mode": "new"},
  "status": "active",
  "provider_ref": "ae9a043b-27f7-480f-8655-5903fbfd200a",
  "created_at": "2026-08-18T07:04:04.177184+00:00",
  "updated_at": "2026-08-18T07:04:04.178100+00:00",
  "last_triggered_at": null,
  "trigger_count": 0,
  "last_request_id": null,
  "last_error": null
}
```

`status` is one of `active`, `paused`, `completed` (a fired one-time task) or `cancelled`. `principal` is
the owner as the identity provider established it (without the agent actor or the credential handle of the creating run), the
identity every occurrence runs as; `user_id` is its subject.
`trigger_count`, `last_triggered_at` and `last_request_id` track occurrences — `last_request_id`
correlates a task with the run it produced. `last_error` says why the most recent occurrence was not
run, and is `null` when it ran.

### Skipped occurrences

An occurrence runs unattended, as the task's owner, long after the task was created. Before it runs,
OAK asks again what it asked when the task was created: is the task's agent still there, in
the process that runs the occurrence, still served on the task's surface, and, with an
[`authorization`](./identity-and-access.md#authorization) block, does the owner still hold a level on
it. An occurrence that fails the check is not run:

- It is still counted: `trigger_count`, `last_triggered_at` and `last_request_id` advance, and a
  one-time task is completed by it.
- `last_error` holds the reason, for example `Agent 'reports' not found` (also the reason when the
  owner may no longer see the agent) or `Principal 'alice' holds no level on agent 'reports'`. The
  next occurrence that runs sets it back to `null`.
- One warning naming the task is logged, and the occurrence's reply has status 403 and the text
  `scheduled task skipped: the owner no longer holds access to the agent`.

A recurring task stays active, so the next occurrence is checked afresh. A task that names no agent
while the process has none to default to is not skipped: its occurrence fails with
`No agent available`, as any such request does, and `last_error` records that too.

A custom `ScheduleStore` receives the reason as an `error` keyword on `record_trigger`. One written
before the keyword existed keeps recording every occurrence that runs; add the keyword (and pass it
to `ScheduledTask.apply_trigger`) to record the skipped ones.

### Amending

`PUT` replaces the **full amendable state** rather than merging, so send every value including the ones
that are not changing. An omitted occurrence field clears it. `status` covers only the paused/active
switch — a paused schedule keeps its record but stops firing:

```bash
curl -X PUT http://localhost:8000/api/v1/schedules/{task_id} \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Send the weekly report", "cron": "0 8 * * 1", "timezone": "Asia/Colombo",
       "session_mode": "new", "status": "paused"}'
```

There is no partial amendment over this route: `ScheduleAmendment` defaults `timezone` and
`session_mode`, so a body always carries occurrence fields, and one naming neither `at` nor `cron`
fails the one-of rule with a **400**. A prompt-only or pause-only change therefore still has to
resend the occurrence rule — read the task first with `GET` if you do not already hold it. The
`update_schedule` agent tool has the same contract.

:::note Partial amendments are a `ScheduleManager` affordance, not a route one
`ScheduleManager.update(task_id, {"prompt": ...})` — an amendment dict naming none of
`at`/`cron`/`timezone`/`session_mode` — does leave the occurrence rule untouched. That path is open
to code holding the manager directly, not to `PUT`, whose body is a full representation by design.
:::

### Cancelling

```bash
curl -X DELETE -H "Authorization: Bearer $ALICE_TOKEN" http://localhost:8000/api/v1/schedules/{task_id}
```

The record survives as the audit trail, so the response is the task with `"status": "cancelled"`.

## Agent Tools

When the block is present, OAK injects five system tools and their guidance into the agent's
system prompt, so an agent can defer work when a user asks it to — agent authors never describe these
tools themselves:

`create_schedule` · `list_schedules` · `get_schedule` · `update_schedule` · `delete_schedule`

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -d '{"prompt": "Every weekday at 8am in Asia/Colombo, remind me to review the overnight alerts.",
       "session_id": "ses-3"}'
```

Every tool acts as the **run's principal** (what `Session.get_principal()` returns inside the run), so an
agent can never reach another user's schedules. An anonymous run gets the error result
`scheduling requires an authenticated principal` rather than an anonymous create. Scope the tools to
specific agents with `schedule.agents`:

```yaml
schedule:
  agents: [planner]   # omitted = all agents
```

## Authentication and Ownership

The management routes serve authenticated callers only, and authentication is configuration: the
`identity` block in `config.yaml` names the provider that validates the `Authorization: Bearer
<credential>` header, and `ScheduleRESTRequestHandler()` refuses to start without that block.

```python
from agentkernel.pipeline import IOHandler
from agentkernel.schedule import ScheduleRESTRequestHandler


if __name__ == "__main__":
    IOHandler.run(handlers=[ScheduleRESTRequestHandler()])
```

```yaml
identity:
  provider:
    type: static            # demos; oidc (Auth0, Keycloak, Okta, ...), cognito, entra, firebase, or a dotted path
    static:
      principals:
        ALICE_TOKEN:        # a secret key, resolved through the secret capability (the environment by default)
          subject: alice
```

- A request without a credential gets 401 `Authentication required`; one with a credential the provider
  refuses gets 401 `Unauthorized` (the provider's reason goes to the logs, not the response).
- Listings are always the caller's own, and reading or changing another principal's task is a 403.
- The same block authenticates the chat routes, where a request's `schedule` block is accepted or
  refused (403 for a request nothing authenticated).
- A task from before the deployment had an `identity` block carries no principal and cannot be
  amended (400): cancel it and create it again.

See [Identity and Access](./identity-and-access.md) for the providers (Auth0 and the other OIDC
issuers, Cognito, Entra ID, Firebase, static, bring-your-own) and the role mapper.

## Providers

| Provider | Durability | Transport | Use for |
| --- | --- | --- | --- |
| `local` | Armed occurrences are lost on restart | `in_memory` only | Local development, single-process demos |
| `eventbridge` | AWS owns the timers; any process with the same config can amend or cancel | `sqs` only | Production on AWS |

The `local` provider runs one daemon thread per process over a heap of armed occurrences. The
`eventbridge` provider registers one EventBridge Scheduler schedule per task named `ak-<task_id>`,
translating `at` to an `at(...)` expression and 5-field cron to the 6-field AWS flavour. A fired one-time
schedule is retired by AWS (`ActionAfterCompletion: DELETE`); the store record remains the audit trail.

```yaml
schedule:
  provider:
    type: eventbridge
  store:
    type: dynamodb

execution:
  queues:
    type: sqs             # what tells every component it is on SQS; the URLs are injected per component
```

:::note AWS cron accepts only one day field
EventBridge rejects a schedule constraining both day-of-month and day-of-week. A 5-field cron that
constrains both is refused at creation with a 400.
:::

## Storage Backends

```yaml
# Redis
schedule:
  store:
    type: redis
    redis:
      url: redis://localhost:6379
      prefix: "ak:schedule:"
      ttl: 0                     # 0 disables expiry (the default)

# Valkey (Redis-protocol compatible; requires the `valkey` extra)
schedule:
  store:
    type: valkey
    valkey:
      url: valkey://localhost:6379

# DynamoDB — table needs partition key `task_id` (S), no sort key
schedule:
  store:
    type: dynamodb
    dynamodb:
      table_name: ak-agent-schedules
```

:::note TTL defaults to 0, unlike threads
A task that silently expired would stop firing with no audit trail, so schedule records never expire
unless you set a TTL explicitly.
:::

## Topology Constraints

`ScheduleManager` validates the pairing at startup and fails the boot rather than the first request:

| Combination | Rejected because |
| --- | --- |
| `local` provider + a broker transport (`sqs`/`kafka`/`nats`/`pubsub`) | The heap of armed occurrences is reachable only from its own process, so the management routes would amend timers a different process owns — a cancellation would report success while the timer kept firing. |
| `local` provider + a shared store | Same split: the records and the timers must live together. |
| `in_memory` store + a broker transport | The records themselves would be split across the runner and IO-handler processes. |
| `eventbridge` provider + a non-`sqs` transport | Delivery is baked into the schedule registration as an SQS target. |
| `eventbridge` provider with `group_name`, `role_arn` or `queue_arn` missing | Nothing to register schedules against. |

## Deploying Scheduling

Deploying scheduling takes **two** steps, the same split as session and thread storage — your
application declares *which* backends, Terraform provisions them and supplies *where* they live:

1. Declare the backends in `config.yaml`: `schedule: {provider: {type: eventbridge}, store: {type: dynamodb}}`.
2. Set the matching Terraform flags, which provision the backends and inject their coordinates:

| Cloud | Flag | Provisions | Injects |
|---|---|---|---|
| AWS serverless + containerized | `enable_scheduling` | An EventBridge Scheduler schedule group, the execution role Scheduler assumes to deliver triggers to the input queue, and `scheduler:*Schedule` + `iam:PassRole` on both roles | `AK_SCHEDULE__PROVIDER__EVENTBRIDGE__GROUP_NAME`, `__ROLE_ARN`, `__QUEUE_ARN` |
| AWS serverless + containerized | `create_dynamodb_schedule_table` | A DynamoDB table (partition `task_id`, no sort key, no GSI, TTL on `expiry_time`) | `AK_SCHEDULE__STORE__DYNAMODB__TABLE_NAME` |

```hcl
queue_mode                     = true
enable_scheduling              = true
create_dynamodb_schedule_table = true
```

You do not need to set the group, role or table names yourself — Terraform generates them and passes
them in.

:::warning Setting the flags without declaring the backends runs scheduling locally
`AKConfig.schedule` is absent until something populates it, and any `AK_SCHEDULE__*` variable is enough
to populate it — but `provider.type` and `store.type` then fall back to their `local` / `in_memory`
defaults. So the Terraform flags *without* a `schedule:` block in `config.yaml` give you an in-process
scheduler whose timers die with the container, while the provisioned group and table sit unused, with no
error. Declare both types and this cannot happen.

The reverse mistake is safe: declaring the types *without* setting the flags fails loudly at startup —
`AKConfigError` on the missing `group_name` / `role_arn` / `queue_arn` — because no coordinates were
injected.
:::

:::note `enable_scheduling` flips the input queue to content-based deduplication
EventBridge Scheduler cannot set a `MessageDeduplicationId`, so without content-based dedup two
occurrences carrying an otherwise identical body would collapse into one inside the 5-minute window.
This is an in-place update on an existing queue and does not affect application senders, which always
send an explicit `MessageDeduplicationId` — that takes precedence. The output queue is untouched.
:::

## Trigger Contract

Each occurrence arrives on the input queue as a plain chat request. The manager freezes one body per
task at create/amend time and the provider substitutes the occurrence placeholders when it fires:

```json
{"prompt": "...", "agent": null,
 "principal": {"subject": "alice", "kind": "user", "provider": "static", "namespace": "static",
               "groups": [], "roles": [], "claims": {}, "actor": null, "credential_ref": null},
 "session_id": "ses-2",
 "scheduled_task_id": "<task_id>",
 "request_id": "<per-occurrence id>",
 "scheduled_time": "<occurrence time>"}
```

- With `session_mode: new`, `session_id` becomes `ak-sched-<task_id>-<occurrence_time>`.
- **No `schedule` key** — the occurrence runs, it does not register another schedule.
- **The occurrence runs as the owner.** `principal` is the owner's principal as stored on the task; the
  runner publishes it for the run, so tools and hooks see the caller who scheduled it, and takes the
  queue's routing `user_id` from its subject.
- **Metadata travels in the body, not in message attributes.** EventBridge Scheduler cannot set SQS
  message attributes, and the local provider deliberately matches that, so both exercise the runners'
  body-fallback path for `request_id` and the routing `user_id` (read from `principal.subject`).
- `schedule`, `scheduled_task_id` and `scheduled_time` never reach the agent as unknown context.
- Only a provider sets `scheduled_task_id` and `scheduled_time`: every public chat route rejects a
  client request carrying a value for either — a 422 on the FastAPI chat routes (direct, queue pipeline
  and ECS REST), a 400 on Azure Functions, an invalid-request message on the pipeline WebSocket, and a
  generic HTTP 500 on the AWS Lambda REST router. The AWS WebSocket backends (Lambda and ECS) also return
  that 500 to API Gateway, but the default deployment configures no route response, so the client gets
  no reply.

## Examples

- [`examples/api/schedule-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/api/schedule-openai) —
  a runnable REST API with the `local` provider and `in_memory` store, showing deferral, the management
  routes, and an agent that schedules work itself.
- [`examples/aws-containerized/openai-schedule`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-containerized/openai-schedule) —
  the same capability on AWS ECS with the `eventbridge` provider and a DynamoDB store: a REST-service
  task serving the management routes, an agent-runner task consuming the Input Queue, and Terraform
  provisioning the schedule group, execution role and schedule table.
- [`examples/aws-serverless/schedule-openai`](https://github.com/open-agent-kernel/agent-kernel/tree/develop/examples/aws-serverless/schedule-openai) —
  the AWS Lambda equivalent: request-handler, agent-runner and response-handler Lambdas with the
  `eventbridge` provider and a DynamoDB store. The request handler serves the management routes on
  the same paths (`GET /schedules`, `GET` / `PUT` / `DELETE /schedules/{task_id}`) through
  `Lambda.register`.

See the [AWS containerized](../deployment/aws-containerized.md#scheduling-eventbridge-scheduler) and
[AWS serverless](../deployment/aws-serverless.md#scheduling-eventbridge-scheduler) deployment guides for
the `enable_scheduling` / `create_dynamodb_schedule_table` Terraform variables.
