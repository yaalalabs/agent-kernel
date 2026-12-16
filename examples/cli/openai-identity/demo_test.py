"""Tests of a CLI session authenticated through the identity provider.

The `Test` harness starts demo.py as a subprocess, which inherits this process's environment. So the
token reaches the CLI the way the README recommends: through AK_CLI_TOKEN, never on the command line.
"""

import asyncio
import os
import sys

import pytest
import pytest_asyncio
from agentkernel.test import Test

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

# The credential value of the principal in config.yaml. The static provider resolves it through the
# environment (DEMO_TOKEN), and the CLI is handed the same value as its token (AK_CLI_TOKEN).
DEMO_TOKEN = "demo-token"

WHO = "Call the whoami tool and repeat its answer exactly."


async def _session(token):
    """Start demo.py with the token in AK_CLI_TOKEN, or with no token at all."""
    os.environ["DEMO_TOKEN"] = DEMO_TOKEN
    if token is None:
        os.environ.pop("AK_CLI_TOKEN", None)
    else:
        os.environ["AK_CLI_TOKEN"] = token
    test = Test("demo.py")
    await test.start()
    return test


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def signed_in():
    test = await _session(DEMO_TOKEN)
    try:
        yield test
    finally:
        await test.stop()
        os.environ.pop("AK_CLI_TOKEN", None)


@pytest.mark.order(1)
async def test_the_session_runs_as_the_principal_the_token_authenticates(signed_in):
    answer = await signed_in.send(WHO)
    for fact in ("subject=demo-user", "provider=static", "namespace=static", "groups=ops"):
        assert fact in answer, answer


@pytest.mark.order(2)
async def test_every_prompt_of_the_session_runs_as_the_same_principal(signed_in):
    # The token is authenticated once, when the CLI starts, not once per prompt.
    assert "subject=demo-user" in await signed_in.send(WHO)


@pytest.mark.order(3)
async def test_without_a_token_the_session_is_anonymous():
    test = await _session(None)
    try:
        answer = await test.send(WHO)
    finally:
        await test.stop()
    assert "subject=anonymous" in answer and "provider=anonymous" in answer, answer


@pytest.mark.order(4)
async def test_a_token_the_provider_refuses_ends_the_cli_before_the_first_prompt():
    env = {**os.environ, "DEMO_TOKEN": DEMO_TOKEN}
    env.pop("AK_CLI_TOKEN", None)
    # --token is the other way to pass the credential. AK_CLI_TOKEN is preferred outside a test.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "demo.py",
        "--token",
        "not-a-credential",
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)

    assert proc.returncode != 0
    assert "Authentication failed" in stderr.decode()
    assert "(assistant) >>" not in stdout.decode()  # no prompt was ever offered
