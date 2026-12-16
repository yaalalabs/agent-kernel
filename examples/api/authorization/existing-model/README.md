# Open Agent Kernel: an existing OpenFGA model, in its own names

Acme already runs OpenFGA. Its IAM team wrote the model, [`model.fga`](model.fga), before any agent was hosted:
employees, job roles and AI agents, with relations of their own. Open Agent Kernel (OAK) is plugged into that
store as it is. A `mapping` in `config.yaml` says which of Acme's names OAK asks about, so nobody writes a second
policy in OAK's names, and OpenFGA decides each tool call as well as who may use the agent. It needs the `openfga`
extra (`agentkernel[openfga]`) and an OpenFGA server, 1.8 or later, which `docker-compose.yaml` runs.

## The policy

One agent, `billing`, with the tools `lookup_invoice` and `refund`, and three users:

| Caller | Job role | On `billing` | Offered |
| --- | --- | --- | --- |
| alice | `FIN_APPROVER` | `operator` | `lookup_invoice`, `refund` |
| bob | `SUPPORT` | `operator` | `lookup_invoice` |
| carol | none | none, and she cannot see it | nothing |
| a caller with no token | none | none | nothing |

The agent declares no visibility, so it is private: a caller who holds no relation on it gets the answer an
agent that does not exist gets (`404`), and the catalog (`GET /api/v1/agents`) lists only what each caller may
see, with the tools that caller is offered.

## The store

The model has three types. `ai_agent` has three levels, each implying the one after it (`owner`, `operator`,
`viewer`), and one relation per permission the agent's tools need:

```
type ai_agent
  relations
    define owner: [employee, job_role#member]
    define operator: [employee, job_role#member] or owner
    define viewer: [employee, job_role#member] or operator
    define can_view_invoices: [employee, job_role#member]
    define can_refund: [employee, job_role#member]
```

`seed.py` stands in for the store Acme already has: it creates one, writes the model ([`model.json`](model.json),
the same model as the API takes it) and Acme's grants:

| User | Relation | Object |
| --- | --- | --- |
| `job_role:FIN_APPROVER#member` | `operator` | `ai_agent:billing` |
| `job_role:SUPPORT#member` | `operator` | `ai_agent:billing` |
| `job_role:FIN_APPROVER#member` | `can_view_invoices` | `ai_agent:billing` |
| `job_role:SUPPORT#member` | `can_view_invoices` | `ai_agent:billing` |
| `job_role:FIN_APPROVER#member` | `can_refund` | `ai_agent:billing` |

Nothing in the store is in OAK's default names (`user:`, `group:`, `agent:`, `read`, ...), so the table above
holding is the mapping at work. Who holds which job role is not written: OAK sends the caller's roles with
each check as contextual tuples (`employee:alice member job_role:FIN_APPROVER`), taken from the request. A store
that already holds those memberships keeps them, and OpenFGA reads both.

## The mapping

```yaml
authorization:
  type: openfga
  openfga:
    api_url: http://localhost:8089
    mapping:
      subject:
        user: "employee:{subject}"
        role: "job_role:{name}"
        group: null
        provider: null
        authenticated: null
      resource:
        agent: "ai_agent:{id}"
        tag: null
      levels:
        read: viewer
        write: operator
        admin: owner
      tool:
        resource: "ai_agent:{agent}"
        action: "{tool}"
        names:
          lookup_invoice: can_view_invoices
          refund: can_refund
```

| OAK asks about | OAK's default name | Acme's name |
| --- | --- | --- |
| the caller | `user:{subject}` | `employee:{subject}` |
| each role the caller holds | `role:{name}` | `job_role:{name}` |
| its groups, its identity provider, that it is authenticated | `group:{name}`, `provider:{name}`, `access:authenticated` | null: the model has no such type, so they are never sent |
| the agent | `agent:{id}` | `ai_agent:{id}` |
| a tag the agent carries | `tag:{name}` | null: the model holds nothing about tags |
| the `read`, `write` and `admin` levels | `read`, `write`, `admin` | `viewer`, `operator`, `owner` |
| a tool call | relation `call` on `tool:{agent}/{tool}` | the tool's own relation on `ai_agent:{agent}` |

OpenFGA refuses a check that names a type or a relation its model does not have, and OAK treats a refused check
as a failure, never as a no. That is why each form the model has no type for is set to null: left at its
default, `access:authenticated` would fail every request from an authenticated caller.

`mapping.tool` hands tool decisions to OpenFGA. The caller's level on the agent is asked first, and a caller
with none is offered no tool. Each tool is then one check, so bob is offered `lookup_invoice` and not `refund`,
and a call to `refund` that reached the agent anyway would be answered
`Tool 'refund' is refused by the openfga policy`. Without the `tool` block, OAK's `tools` list would decide tools
against the level instead, and both job roles, being operators, would be offered both tools.

Here the static provider issues the job roles directly. In production they come from the identity provider: an
`oidc` provider with `identity.role_mapper.pass_through` set to the claim that carries them keeps the directory's
names as they are.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start OpenFGA and seed it:

    docker compose up -d
    eval "$(uv run python seed.py)"

Start the app with a credential for each user:

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export ALICE_TOKEN=alice-secret BOB_TOKEN=bob-secret CAROL_TOKEN=carol-secret
    python app.py

Then, from another shell:

    # what bob may see and is offered
    curl -s localhost:8000/api/v1/agents -H 'Authorization: Bearer bob-secret'

    # alice refunds
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer alice-secret' \
      -d '{"prompt": "Call the refund tool.", "session_id": "s1", "agent": "billing"}'

    # carol holds no job role: 404, as for an agent that does not exist
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer carol-secret' \
      -d '{"prompt": "Call the lookup_invoice tool.", "session_id": "s2", "agent": "billing"}'

## Tests

    uv run pytest -s

The tests start `app.py` themselves, with their own credential values, and assert the table above: what alice
and bob are offered, a refund by alice, a lookup by bob, bob's refund refused (no refund made, and the reason
the authorizer gives, asked of the same store), carol's `404` and empty catalog, and the same for a caller with
no token. `OPENAI_API_KEY` must be exported. Docker must be running: the tests start the compose stack, seed a
store and stop the stack again, and skip when there is no docker daemon.

The [`custom-engine`](../custom-engine) example holds the same policy in a proprietary policy service, reached
through a class of the application's own. See
[Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access) for every setting.
