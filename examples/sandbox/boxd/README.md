# Sandbox: boxd Provider

See [../README.md](../README.md) for the full set of sandbox examples. This one is the
`basic` example switched to a **micro-VM** cloud provider: the `boxd` provider from the `boxd`
extra. The agent's code runs in its own boxd machine, a
full Ubuntu VM, not on your machine and with no local daemon.

## How the provider works

Each sandbox is one boxd machine, created `isolated`: it never joins your account's private
network and holds no boxd credentials. Executions run as the interpreter argv from
`boxd.language_runtimes` (default `python -c`) through the native async SDK, files travel
through the machine's filesystem, and `install_packages` runs the installer configured in
`boxd.package_installers` (default `pip install --user --break-system-packages`, because
Ubuntu's system Python refuses a plain `pip install`) on a profile whose policy permits it
(`policy.package_install`; installs are denied by default). Each execution is a fresh
interpreter process (`stateful=False`), but files and background processes stay on the
machine across turns.

Closing a session leaves the machine so it can be reattached; destroying the session deletes
it. A session idle for longer than the profile's `idle_timeout` is reset on its next use, as
with every provider. The same `idle_timeout` becomes the machine's `auto_suspend_timeout`, so a
machine whose session is never destroyed (for example when the CLI exits) goes to standby and
uses no compute, and twice it becomes the machine's `auto_destroy_timeout`, so boxd deletes that
machine after twice `idle_timeout` without use. A stopped machine is started again on the next
turn while the session has not expired; after `idle_timeout` the session is reset and gets a new
machine instead.

Because each sandbox is its own VM, policy is **actually enforced**, not merely declared
([../policy/](../policy/) explores the policy envelope and the fail-closed `strict` model in
depth):

| Policy | boxd mapping |
|---|---|
| `network_egress: deny` | egress allowlist `none` |
| `network_egress: allowlist` | the machine's egress allowlist (hostnames, public IPv4 addresses and CIDRs) |
| `cpu` / `memory_mb` | the smallest machine size covering both (1 vCPU/4 GiB, 2/8, 4/16, 8/32); under `strict` only a size's own values pass |

The `config.yaml` defines three profiles: `default` (a per-session workspace that permits
`python` package installs and sets an `APP_ENV` variable for every execution), `offline`
(`network_egress: deny`, so outbound requests genuinely fail), and `pinned` (an egress
allowlist, so only the PyPI hosts are reachable).

## Prerequisites

A boxd account and API key (sign up at https://boxd.sh, then
`boxd auth keys create agent-kernel`). Export it before running:

    export BOXD_API_KEY=bxd_...

(The variable name is configurable per profile via `boxd.api_key_env`. `boxd.region` and
`boxd.org` pick the region and organization the machines are created in.)

## Run

Install dependencies using:

    ./build.sh

Install local dependencies in development mode using:

    ./build.sh local

Set your OpenAI and boxd keys, then run the demo:

    export OPENAI_API_KEY=sk-...
    export BOXD_API_KEY=bxd_...
    uv run demo.py

Things to try in the CLI:

    Run a command in the sandbox to show which OS it is running on.
    Compute the 30th Fibonacci number by running Python code.
    Write a file called notes.txt containing "hello", then read it back.
    Install the requests package and print the HTTP status of https://example.com.
    Try the same fetch using the offline profile.        # fails: egress blocked on that machine

## Tests

    uv run pytest -s

The tests require a boxd API key (`BOXD_API_KEY`) and `OPENAI_API_KEY`. They use score mode
with normalized exact matching (`test-config.yaml`): the sandbox executes real code and the
prompts pin sentinel replies, so every expected answer is exact ("42", "hello sandbox",
"XLII", "OFFLINE", "OK BLOCKED") and no LLM judge is involved. The two network tests assert the
enforced side of the policy story: the `offline` profile's request fails, and the `pinned`
profile reaches PyPI but not a host that is not on its allowlist.
