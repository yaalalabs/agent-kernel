# Open Agent Kernel: the caller in tools and hooks

This demo shows what code inside a run can know about who is calling. One `identity` block in
`config.yaml` authenticates every request, and Open Agent Kernel (OAK) publishes the result, a
`Principal`, for the run. Tools and hooks read it; nothing in `app.py` handles a credential.

It runs on the `static` provider, with no container and no external service.

## What it shows

| Reading | Where | What it gives |
| --- | --- | --- |
| `ToolContext.get().principal` | the `whoami` tool | The caller: `subject`, `kind`, `provider`, `namespace`, `groups`, `roles`, `claims` |
| `principal.actor` | the `who_is_acting` tool | The agent acting for the caller (`kind: agent`, `provider: agentkernel`), which the runtime attaches |
| `ToolContext.get().session.get_owner()` | the `session_owner` tool | The first authenticated caller that ran in the session |
| `session.get_principal()` | the `SupportGroupOnly` pre-hook | The same principal, before the agent runs: the hook answers callers outside the `support` group itself, and the model is never called |

Two agents share the tools. `assistant` is open to everyone. `support-desk` has the hook in front
of it.

`config.yaml` gives two users a group each, and a `role_mapper` that derives their roles:

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN: {subject: alice, groups: [support], claims: {email: alice@example.com}}
        BOB_TOKEN: {subject: bob, groups: [finance], claims: {email: bob@example.com}}
  role_mapper:
    type: mapping
    mapping:
      support: [agent-user]
      finance: [reader]
```

`ALICE_TOKEN` and `BOB_TOKEN` name secrets, not values: the credential each user sends is read from
the environment when the app starts, so no credential is written in the file.

A request without a token is not refused. It runs as the anonymous principal
(`subject=anonymous`), with the agent still attached as its actor and no session owner recorded. A
token the provider does not accept is a `401`. Deciding which callers may run which agent is the
job of an `authorization` block, which this demo does not configure; see
[Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access).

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

    # alice, through the open agent
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer alice-secret' \
      -d '{"prompt": "Call the whoami tool.", "session_id": "s1", "agent": "assistant"}'

    # bob, through the agent whose hook serves the support group only
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer bob-secret' \
      -d '{"prompt": "Call the whoami tool.", "session_id": "s2", "agent": "support-desk"}'

    # nobody: the anonymous principal
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -d '{"prompt": "Call the whoami tool.", "session_id": "s3", "agent": "assistant"}'

## Tests

    uv run pytest -s

The tests start `app.py` themselves, with their own credential values, and assert on what each tool
and the hook read. `OPENAI_API_KEY` must be exported.
