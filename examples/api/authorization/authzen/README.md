# Open Agent Kernel: authorization with AuthZEN and Cerbos

The policy is held by a policy decision point that speaks the
[OpenID Authorization API](https://openid.net/specs/authorization-api-1_0.html) (AuthZEN), here
[Cerbos](https://www.cerbos.dev/), which `docker-compose.yaml` runs. Open Agent Kernel (OAK) asks it one
batch of evaluations per decision. It needs the `auth` extra (`agentkernel[auth]`).

## The policy

Two agents, two users, one policy:

| Caller | `triage` (tools `lookup_ticket`, `refund`) | `billing` (tool `invoice_total`) |
| --- | --- | --- |
| alice, group `support` | `write`: offered `lookup_ticket` | `read`: offered `invoice_total` |
| bob, group `finance` | `read`: offered `lookup_ticket` | none, and he cannot see it |
| a caller with no token | none | none |

`refund` is tiered `admin`, so neither user is offered it. Neither agent declares a visibility, so both
are private: an agent a caller holds no level on is answered as one that does not exist (`404`), and the
catalog (`GET /api/v1/agents`) lists only the agents each caller may see, each with the tools that caller
is offered. The tool policy is Open Agent Kernel's own, the same `tools` list under every authorizer:

```yaml
    tools:
      - agent: triage
        tiers: {refund: admin}
```

The same agents, users, policy and tests run on four authorizers: [`static`](../static),
[`casbin`](../casbin), [`openfga`](../openfga) and [`authzen`](../authzen). Only `config.yaml` and the
policy's own files differ.

## The Cerbos policy

`policies/agent.yaml` is a Cerbos resource policy for the resource kind `agent`. An AuthZEN question
from OAK names the caller as the subject (type `user`), the agent as the resource (type `agent`) and the
level as the action (`read`, `write` or `admin`). Cerbos gives every such caller the role `user` and
reads the subject's properties as `P.attr`, among them `subjects`, every name the caller goes by. So the
rules match the same names the static grants use:

```yaml
    - actions: [read, write]
      effect: EFFECT_ALLOW
      roles: [user]
      condition:
        match:
          all:
            of:
              - expr: R.id == "triage"
              - expr: '"group:support" in P.attr.subjects'
```

A rule that grants `write` also grants `read`, since each level is asked about as itself.
`policies/agent_test.yaml` is Cerbos's own test of the policy, the table above:
`cerbos compile policies` runs it with no server.


## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Start Cerbos:

    docker compose up -d

Start the app with a credential for each user:

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export ALICE_TOKEN=alice-secret BOB_TOKEN=bob-secret
    python app.py

Then, from another shell:

    # what alice may see and is offered
    curl -s localhost:8000/api/v1/agents -H 'Authorization: Bearer alice-secret'

    # alice runs triage
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer alice-secret' \
      -d '{"prompt": "Call the lookup_ticket tool.", "session_id": "s1", "agent": "triage"}'

    # bob asks for billing, which he may not see: 404, as for an agent that does not exist
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer bob-secret' \
      -d '{"prompt": "Call the invoice_total tool.", "session_id": "s2", "agent": "billing"}'

## Tests

    uv run pytest -s

The tests start `app.py` themselves, with their own credential values, and assert the table above: the
catalog for each caller, a run by alice, `refund` never running, bob's `404` for `billing`, the anonymous
caller's `404` and empty catalog, and a refused token's `401`. `OPENAI_API_KEY` must be exported. Docker must be running: the tests start the compose stack and stop it again, and skip when there is
no docker daemon.

See [Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access) for every setting.
