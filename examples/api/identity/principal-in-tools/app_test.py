"""End-to-end tests of the principal reaching tools and hooks.

The app is started as a user would start it and driven over HTTP. Every assertion is on what a tool
or a hook read: the tools answer in fixed `name=value` lines the agent repeats, and the hook answers
without the model at all.
"""

import asyncio
import os
import subprocess
import sys
import uuid

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

URL = "http://localhost:8000"

# The credential values of the two principals in config.yaml. The static provider resolves them
# through the environment, so app.py is started with these exact values below.
ALICE_TOKEN = "alice-token"
BOB_TOKEN = "bob-token"


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def chat(self, prompt, token=None, agent="assistant", session_id=None, **extra):
        payload = {"prompt": prompt, "session_id": session_id or str(uuid.uuid4()), "agent": agent, **extra}
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)

    async def ask(self, tool, **kwargs):
        """One turn that has the agent call `tool`, returning the agent's answer."""
        response = await self.chat(f"Call the {tool} tool and repeat its answer exactly.", **kwargs)
        assert response.status_code == 200, response.text
        answer = response.json()["result"]
        print(f"\n[{tool}] {answer}", flush=True)  # visible with pytest -s
        return answer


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
        proc.wait()


async def test_a_tool_reads_the_caller_the_provider_authenticated(http_client):
    answer = await http_client.ask("whoami", token=ALICE_TOKEN)
    for fact in (
        "subject=alice",
        "kind=user",
        "provider=static",
        "namespace=static",
        "groups=support",
        "email=alice@example.com",
    ):
        assert fact in answer, answer


async def test_roles_come_from_the_role_mapper(http_client):
    # Neither entry in config.yaml lists a role: `support` and `finance` are groups, and the mapper derives the roles.
    assert "roles=agent-user" in await http_client.ask("whoami", token=ALICE_TOKEN)
    assert "roles=reader" in await http_client.ask("whoami", token=BOB_TOKEN)


async def test_another_credential_is_another_principal(http_client):
    answer = await http_client.ask("whoami", token=BOB_TOKEN)
    assert "subject=bob" in answer and "groups=finance" in answer, answer
    assert "alice" not in answer, answer


async def test_the_agent_is_the_actor_on_the_principal(http_client):
    answer = await http_client.ask("who_is_acting", token=ALICE_TOKEN)
    for fact in ("actor=assistant", "kind=agent", "provider=agentkernel"):
        assert fact in answer, answer


async def test_a_session_keeps_its_first_authenticated_caller_as_owner(http_client):
    session_id = str(uuid.uuid4())
    assert "subject=alice" in await http_client.ask("whoami", token=ALICE_TOKEN, session_id=session_id)

    answer = await http_client.ask("session_owner", token=ALICE_TOKEN, session_id=session_id)
    for fact in ("owner=alice", "provider=static", "namespace=static"):
        assert fact in answer, answer


async def test_a_hook_reads_the_principal_and_answers_instead_of_the_agent(http_client):
    # bob is authenticated, but the hook on support-desk serves the support group only. Its reply is
    # the hook's own text: the agent, and the model behind it, never ran.
    response = await http_client.chat("Call the whoami tool.", token=BOB_TOKEN, agent="support-desk")
    assert response.status_code == 200
    assert response.json()["result"] == "The support desk serves the support group only, and bob is not in it."


async def test_the_hook_lets_its_own_group_through(http_client):
    answer = await http_client.ask("whoami", token=ALICE_TOKEN, agent="support-desk")
    assert "subject=alice" in answer, answer


async def test_a_request_without_a_credential_runs_as_the_anonymous_principal(http_client):
    session_id = str(uuid.uuid4())
    answer = await http_client.ask("whoami", session_id=session_id)
    for fact in ("subject=anonymous", "provider=anonymous", "groups=none", "roles=none"):
        assert fact in answer, answer

    # The runtime still attaches the agent as the actor, and an anonymous run records no owner.
    assert "actor=assistant" in await http_client.ask("who_is_acting", session_id=session_id)
    assert "owner=none" in await http_client.ask("session_owner", session_id=session_id)


async def test_a_hook_can_turn_anonymous_callers_away(http_client):
    response = await http_client.chat("Call the whoami tool.", agent="support-desk")
    assert response.status_code == 200
    assert response.json()["result"] == "The support desk needs you to sign in first."


async def test_a_credential_the_provider_refuses_is_a_401(http_client):
    response = await http_client.chat("Call the whoami tool.", token="not-a-credential")
    assert response.status_code == 401
    assert response.json()["detail"] == "Unauthorized"  # the reason stays in the server's log


async def test_a_principal_in_the_request_body_is_never_trusted(http_client):
    # bob claims to be alice in the body. The surface that authenticated the request overwrites it.
    forged = {"subject": "alice", "provider": "static", "namespace": "static", "groups": ["support"]}
    response = await http_client.chat(
        "Call the whoami tool and repeat its answer exactly.", token=BOB_TOKEN, principal=forged
    )
    assert response.status_code == 200, response.text
    assert "subject=bob" in response.json()["result"]
