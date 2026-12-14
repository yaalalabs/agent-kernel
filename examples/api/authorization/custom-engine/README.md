# Open Agent Kernel: a proprietary policy service

Acme's authorization lives in a policy service of its own, one no built-in authorizer speaks. Open Agent Kernel
(OAK) reaches it through a short class the application writes, [`authorizer.py`](authorizer.py), named by its
dotted path in `config.yaml`. The class subclasses `EngineAuthorizer` and implements one method: may any of these
subjects do this action on this resource. Everything else (the levels, the listings, the mapping onto Acme's
names, the tool decisions, failing closed) it inherits. No authorizer extra and no service is needed:
[`acme_policy.py`](acme_policy.py) is a small stand-in for the service.

## The policy

The policy of the [`existing-model`](../existing-model) example, held in Acme's service instead of OpenFGA. One
agent, `billing`, with the tools `lookup_invoice` and `refund`, and three users:

| Caller | Job role | On `billing` | Offered |
| --- | --- | --- | --- |
| alice | `FIN_APPROVER` | `agents.operate` | `lookup_invoice`, `refund` |
| bob | `SUPPORT` | `agents.operate` | `lookup_invoice` |
| carol | none | none, and she cannot see it | nothing |
| a caller with no token | none | none | nothing |

The agent declares no visibility, so it is private: a caller the service gives no permission on it gets the
answer an agent that does not exist gets (`404`), and the catalog (`GET /api/v1/agents`) lists only what each
caller may see, with the tools that caller is offered.

## The service

[`policy.json`](policy.json) is the policy in the service's own form: role bindings, each giving its members a
set of permissions on one resource.

```json
{
  "bindings": [
    {
      "members": ["roles/FIN_APPROVER", "roles/SUPPORT"],
      "resource": "agents/billing",
      "permissions": ["agents.view", "agents.operate", "invoices.read"]
    },
    {
      "members": ["roles/FIN_APPROVER"],
      "resource": "agents/billing",
      "permissions": ["refunds.create"]
    }
  ]
}
```

`AcmePolicy.may(subjects, action, resource)` is the service's one question. Like the service it stands in for,
it answers from the policy as it is now (the file is read for every question, so an edit applies to the next
request), and it keeps an audit log, one JSON line per question with its answer, in the file `audit_log` names.

## The authorizer

```python
class AcmeAuthorizer(EngineAuthorizer):
    name = "acme"   # how errors and refusal reasons name the engine

    def __init__(self, block):
        settings = block.model_extra or {}
        super().__init__(section="authorization", mapping=settings.get("mapping"), tools=settings.get("tools", []))
        ...
        self._policy = AcmePolicy(policy_file, audit_log=settings.get("audit_log"))

    async def _allowed(self, question: EngineQuestion) -> bool:
        subjects = [subject.value for subject in question.subjects]
        return await asyncio.to_thread(self._policy.may, subjects, question.action, question.resource)
```

OAK builds it once, with the whole `authorization` block. The settings the block does not define itself
(`mapping`, `policy_file`, `audit_log`) are in `block.model_extra`, and a setting of its own is set from the
environment like any other (`AK_AUTHORIZATION__POLICY_FILE`). A policy file that is missing or is not a policy stops the app
before it serves anything. The service blocks (a file here, the network for a real one), so it is asked on a
worker thread: an authorizer is awaited from more than one event loop and must not hold a connection bound to
one.

## The mapping

```yaml
authorization:
  type: authorizer.AcmeAuthorizer
  policy_file: policy.json
  audit_log: acme-audit.jsonl
  mapping:
    subject:
      user: "employees/{subject}"
      role: "roles/{name}"
      everyone: null
      authenticated: null
      group: null
      provider: null
    resource:
      agent: "agents/{id}"
      tag: null
    levels:
      read: agents.view
      write: agents.operate
      admin: agents.own
    tool:
      resource: "agents/{agent}"
      action: "{tool}"
      names:
        lookup_invoice: invoices.read
        refund: refunds.create
```

`question.subjects`, `question.action` and `question.resource` arrive in these names, so the class translates
nothing. A form set to null is never sent: Acme has no notion of everyone, of any authenticated caller, of
groups or of identity providers. A template is free text around its placeholders; only the built-in `openfga`
and `authzen` authorizers ask for `type:id`.

`mapping.tool` hands tool decisions to the service. The caller's level on the agent is asked first, and a caller
with none is offered no tool. Each tool is then one question, a permission on the agent, so bob is offered
`lookup_invoice` and not `refund`, and a call to `refund` that reached the agent anyway would be answered
`Tool 'refund' is refused by the acme policy`. Without the `tool` block, OAK's `tools` list would decide tools
against the level instead.

A service that cannot answer approves nothing. Only an answer that is `True` approves. An exception from
`_allowed` (here, the policy file gone) is raised as `AuthorizerError: acme could not answer: FileNotFoundError`,
with nothing else of the original, and the run does not start: the chat request is answered `500` and no tool
runs.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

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

    # every question the service was asked, in its own names
    cat acme-audit.jsonl

## Tests

    uv run pytest -s

The tests start `app.py` themselves, with their own credential values and audit log, and assert the table above:
what alice and bob are offered, a refund by alice, a lookup by bob, bob's refund refused (no refund made, and
the reason the authorizer gives), carol's `404` and empty catalog, and the same for a caller with no token. Then
that every question in the audit log is in Acme's names, and that a second app whose policy file disappears
once it is serving answers `500` and runs no tool. `OPENAI_API_KEY` must be exported. No service is needed.

See [Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access) for every setting, and
*Bring your own authorizer* there for `EngineAuthorizer`.
