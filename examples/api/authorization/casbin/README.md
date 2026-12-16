# Open Agent Kernel: authorization with Casbin

The policy is a [Casbin](https://casbin.apache.org/) policy file, decided inside the application's own
process. Open Agent Kernel (OAK) asks Casbin whether a caller, under each of its names, holds a level on
an agent. It needs the `casbin` extra (`agentkernel[casbin]`).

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

## The files

`policy.csv`, one rule per grant, `p, <subject>, <resource>, <level>`:

```csv
p, group:support, agent:triage, write
p, group:finance, agent:triage, read
p, user:alice, agent:billing, read
```

`model.conf` is a copy of the model OAK packages, named in `config.yaml` to show where a model of your
own goes. Leave `model` out to use the packaged one. Both files are read once, at startup, relative to
the working directory.

```yaml
authorization:
  type: casbin
  casbin:
    model: model.conf
    policy: policy.csv
```


## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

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
caller's `404` and empty catalog, and a refused token's `401`. `OPENAI_API_KEY` must be exported. No service is needed.

See [Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access) for every setting.
