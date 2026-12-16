# Sandbox: running code as the authenticated caller, with no identity code

See [../README.md](../README.md) for the full set of sandbox examples.

A single deployed agent serves many users, and each user's code should run as that user. This
example gets there with configuration alone. The request carries a bearer token, the `identity`
block in [`config.yaml`](config.yaml) authenticates it, and sandboxed code runs under the caller's
identity. The `authorization` block keeps each session, and the sandbox in it, with the caller who
opened it. [`app.py`](app.py) has no pre-hook, no principal resolver and no token handling.

[`../identity`](../identity) reaches the same result with code of its own (a pre-hook that
authenticates and a custom resolver). Use that path when you need to map a caller onto provider
credentials, such as a role to assume. Use this one otherwise.

## The flow

1. A client calls `POST /api/v1/chat` with `Authorization: Bearer <token>`.
2. The configured identity provider turns the token into the run's principal. Here it is the
   `static` provider with two users; an `oidc`, `cognito`, `entra` or `firebase` block works the
   same way.
3. The `authorization` block checks the session: it belongs to the first authenticated caller that
   ran in it, and anyone else is refused (see [One session, one caller](#one-session-one-caller)).
4. The agent runs and calls a sandbox tool.
5. The sandbox asks its principal resolver who the execution runs as. None is configured, so the
   default one answers: an authenticated run resolves to a **user-mode** principal carrying the
   caller's subject and groups.
6. That principal is handed to the sandbox provider's `create()`, where a real backend would assume
   a role or set impersonation. The [demo provider](sandbox_provider.py) exposes it to the code as
   `SANDBOX_PRINCIPAL` and `SANDBOX_GROUPS` instead, so you can watch the flow with no cloud.

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN: {subject: alice, groups: [engineering]}
        BOB_TOKEN: {subject: bob, groups: [analytics]}

authorization:
  type: static
  static:
    grants:
      - {subjects: ["*"], agents: [coder], level: write}

sandbox:
  enabled: true
  default_profile: secure
  profiles:
    secure:
      type: sandbox_provider.DemoIdentitySandboxProvider
      scope: per_session
      identity:
        mode: user
```

## Fail-closed

The `secure` profile sets `identity.mode: user`. A request nobody authenticated still reaches the
agent, as the anonymous principal, but the default resolver gives it the agent's identity, not a
user's, and the sandbox refuses to run a user-mode profile without a user:

    profile 'secure' requires user identity, but the resolver returned an agent-mode principal

So a user-scoped execution never falls back to the agent's identity. It is refused, and no code
runs. A messaging or realtime sender is treated the same way, since its subject is a platform id.

## One session, one caller

The `secure` profile is `per_session`: the first execution in a session creates its sandbox under
that caller's identity, and later executions in the session reuse it, working directory included.
So the session itself must stay with that caller, and the `authorization` block does that. With
it, a session belongs to the first authenticated caller that ran in it, and anyone else who sends
its `session_id`, an anonymous caller included, gets a `403` before the agent runs:

    Session '<id>' belongs to another principal

Without the block, a caller who learns another's session id continues that conversation and
reaches the sandbox created for its owner. A `per_call` profile would give every execution a
sandbox of its own, but would still leave the conversation open to anyone holding its id. The
block's one grant gives everyone, the anonymous caller included, the `write` level the sandbox
tools need, so it changes nothing else here. Narrow it to the callers who may use the agent; see
[Identity and access](https://openagentkernel.ai/docs/advanced/identity-and-access#sessions).

## Why a demo provider

Real user-identity providers need cloud infrastructure. To keep this runnable, the example wires a
bring-your-own provider (a dotted path in `config.yaml`) that declares `principal_user` support and
runs code locally with the caller's identity in its environment. Like `local_subprocess`, it gives
**no isolation** and is for demonstration only. Only the profile's `type` changes for production.

## Run

    ./build.sh                 # or ./build.sh local
    export OPENAI_API_KEY=sk-...
    export ALICE_TOKEN=alice-secret BOB_TOKEN=bob-secret
    uv run app.py

Then, from another shell:

    # alice's code runs as alice
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer alice-secret' -d '{
      "prompt": "Run python that prints the SANDBOX_PRINCIPAL and SANDBOX_GROUPS env vars, then tell me only what it printed.",
      "session_id": "s-alice", "agent": "coder"}'

    # bob's identical request runs as bob
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer bob-secret' -d '{
      "prompt": "Run python that prints the SANDBOX_PRINCIPAL and SANDBOX_GROUPS env vars, then tell me only what it printed.",
      "session_id": "s-bob", "agent": "coder"}'

    # bob sending alice's session id: 403, the session belongs to alice
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' \
      -H 'Authorization: Bearer bob-secret' -d '{
      "prompt": "Run python that prints the SANDBOX_PRINCIPAL env var.", "session_id": "s-alice", "agent": "coder"}'

    # no token: the sandbox refuses, and no code runs
    curl -s localhost:8000/api/v1/chat -H 'content-type: application/json' -d '{
      "prompt": "Run python that prints the SANDBOX_PRINCIPAL env var.", "session_id": "s-x", "agent": "coder"}'

## Tests

    uv run pytest -s

The tests start `app.py` themselves and drive it over HTTP. They assert that alice's and bob's code
runs as each of them with their groups, that an unauthenticated caller runs no code, that a
refused token never reaches the agent, and that neither bob nor an anonymous caller can continue
alice's session while she still can. Running them requires `OPENAI_API_KEY`.
