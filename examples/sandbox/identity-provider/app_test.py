"""End-to-end tests of sandboxed code running as the authenticated caller, with no identity code in the app.

Each request carries a bearer token. The identity provider in config.yaml turns it into the run's
principal, and the sandbox's default resolver hands that principal to the provider, which exposes it
to the code as SANDBOX_PRINCIPAL and SANDBOX_GROUPS. The tests assert that the same code observably
runs as different users, that a caller nobody authenticated runs no code at all, and that a session
(with the sandbox it keeps) stays with the caller who opened it.
"""

import asyncio
import os
import subprocess
import sys
import uuid

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")

URL = "http://localhost:8000"

# The credential values of the two principals in config.yaml. The static provider resolves them
# through the environment, so app.py is started with these exact values below.
ALICE_TOKEN = "alice-token"
BOB_TOKEN = "bob-token"

# The code builds its marker ("ran-as ... 42") at run time, so a reply can only contain it if the
# code really ran: quoting the request back would not produce it.
CODE = "import os; print('-'.join(['ran', 'as']), os.environ.get('SANDBOX_PRINCIPAL'), 'in', os.environ.get('SANDBOX_GROUPS'), 6 * 7)"
RUN_IT = f"Run this Python code in the sandbox and tell me exactly what it prints: `{CODE}`"


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def send(self, prompt, token=None, session_id=None):
        payload = {"prompt": prompt, "session_id": session_id or str(uuid.uuid4()), "agent": "coder"}
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)
        if response.status_code != 200:
            return response
        result = response.json().get("result", "")
        print(f"\n[reply] {result}", flush=True)  # visible with pytest -s
        return result


async def _wait_until_serving(url, proc, timeout=60.0):
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"app.py exited with code {proc.returncode} before it served a request")
            try:
                if (await client.get(f"{url}/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    raise TimeoutError("app.py did not start serving in time")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client():
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        stdout=sys.stdout,
        stderr=sys.stderr,
        env={**os.environ, "ALICE_TOKEN": ALICE_TOKEN, "BOB_TOKEN": BOB_TOKEN},
    )
    try:
        await _wait_until_serving(URL, proc)
        yield APITestClient(URL)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()  # bounded wait + kill fallback so a hung server can't hang the session
            proc.wait()


@pytest.mark.order(1)
async def test_code_runs_as_the_authenticated_caller(http_client):
    response = await http_client.send(RUN_IT, token=ALICE_TOKEN)
    assert "ran-as alice in engineering 42" in response, f"Expected the code to run as alice, got: {response}"


@pytest.mark.order(2)
async def test_another_caller_runs_as_themselves(http_client):
    response = await http_client.send(RUN_IT, token=BOB_TOKEN)
    assert "ran-as bob in analytics 42" in response, f"Expected the code to run as bob, got: {response}"


@pytest.mark.order(3)
async def test_a_caller_nobody_authenticated_runs_no_code(http_client):
    # No hook turns this request away: it reaches the agent as the anonymous principal. The sandbox
    # refuses it itself, since the profile asks for a user and there is none, so the code never runs.
    response = await http_client.send(RUN_IT)
    assert isinstance(response, str), f"Expected the agent to answer, got: {response}"
    assert "ran-as" not in response, f"Expected no code to run for an anonymous caller, got: {response}"


@pytest.mark.order(4)
async def test_a_refused_credential_never_reaches_the_agent(http_client):
    response = await http_client.send(RUN_IT, token="not-a-credential")
    assert not isinstance(response, str) and response.status_code == 401


@pytest.mark.order(5)
async def test_a_session_stays_with_the_caller_who_opened_it(http_client):
    # The per_session profile keeps one sandbox per session, created under its first caller's identity. The
    # authorization block keeps the session itself with that caller, so nobody else who sends its id reaches
    # the agent, or the sandbox, and its owner still continues it.
    session_id = str(uuid.uuid4())
    response = await http_client.send(RUN_IT, token=ALICE_TOKEN, session_id=session_id)
    assert "ran-as alice in engineering 42" in response, f"Expected the code to run as alice, got: {response}"
    for token in (BOB_TOKEN, None):
        refused = await http_client.send(RUN_IT, token=token, session_id=session_id)
        assert not isinstance(refused, str), f"Expected alice's session to be refused, got: {refused}"
        assert refused.status_code == 403 and "belongs to another principal" in refused.text, refused.text
    response = await http_client.send(RUN_IT, token=ALICE_TOKEN, session_id=session_id)
    assert "ran-as alice in engineering 42" in response, f"Expected alice to continue her session, got: {response}"


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
