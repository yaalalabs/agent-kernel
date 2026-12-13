# Open Agent Kernel: an authenticated CLI session (OpenAI Agents SDK)

This demo runs the CLI as a signed-in caller. The CLI takes a credential, authenticates it once
through the `identity` block in `config.yaml` before the first prompt, and every prompt of the
session then runs as that principal. The agent's `whoami` tool reports it.

The CLI goes through the same identity provider as every other surface of Open Agent Kernel (OAK),
so a tool that reads `ToolContext.get().principal` behaves the same in a terminal as behind the REST
API.

## Passing the credential

    export AK_CLI_TOKEN=<credential>    # preferred: keeps it out of `ps` and the shell history
    python demo.py

    python demo.py --token <credential> # also works

| Started with | The session |
| --- | --- |
| A credential the provider accepts | Runs as that principal |
| No credential | Runs as the anonymous principal |
| A credential the provider refuses | Exits with `Authentication failed` before any prompt |

`config.yaml` uses the `static` provider, which maps one credential to one principal:

```yaml
identity:
  provider:
    type: static
    static:
      principals:
        DEMO_TOKEN:
          subject: demo-user
          groups: [ops]
```

`DEMO_TOKEN` names a secret, not a value: the credential is read from the environment when the CLI
starts. Swap `static` for `oidc`, `cognito`, `entra` or `firebase` to sign in with a real token.

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Run this demo using the following.

    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export DEMO_TOKEN=demo-secret       # the credential the static provider accepts
    export AK_CLI_TOKEN=demo-secret     # the credential this CLI session presents
    python demo.py

Then ask `Who am I?`.

## Tests

To run tests (the tests set `DEMO_TOKEN` and `AK_CLI_TOKEN` themselves; `OPENAI_API_KEY` must be
exported):

    uv run pytest -s
