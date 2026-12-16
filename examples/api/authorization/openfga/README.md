# Open Agent Kernel: authorization with OpenFGA

The policy is held as relationship tuples in an [OpenFGA](https://openfga.dev/) store, and Open Agent
Kernel (OAK) asks it over HTTP, one batch check per decision. It needs the `openfga` extra
(`agentkernel[openfga]`) and an OpenFGA server, 1.8 or later, which `docker-compose.yaml` runs.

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

## The store

`seed.py` creates a store, writes the model OAK packages to it (`OpenFGAAuthorizer.PACKAGED_MODEL`, as
JSON) and writes one tuple per grant:

| User | Relation | Object |
| --- | --- | --- |
| `group:support#member` | `write` | `agent:triage` |
| `group:finance#member` | `read` | `agent:triage` |
| `user:alice` | `read` | `agent:billing` |

The callers' groups are not written: each check carries them as contextual tuples, taken from the
request. Names are written as `OpenFGAAuthorizer.encode` gives them, which escapes the characters
OpenFGA cannot take (`group:eng:platform` is `group:eng%3Aplatform`). `seed.py` prints the store's id and
the model's id as the two environment variables `config.yaml` leaves out.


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
caller's `404` and empty catalog, and a refused token's `401`. `OPENAI_API_KEY` must be exported. Docker must be running: the tests start the compose stack, seed a store and stop the stack again, and
skip when there is no docker daemon.

See [Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access) for every setting.
