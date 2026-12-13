"""The same policy, asserted the same way, whichever authorizer holds it.

alice (group support) holds write on `triage` and read on `billing`; bob (group finance) holds read on
`triage`; `refund` is tiered admin. So both are offered `lookup_ticket` and neither `refund`, alice sees
both agents and bob only `triage`, and a caller nobody authenticated sees neither. The app is started as a
user would start it and driven over HTTP: the catalog shows what each caller is offered without the model,
and the runs show the tools answering for the caller the policy admitted.
"""

import asyncio
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from agentkernel.core import Config
from agentkernel.identity import AuthorizerFactory, IdentityProviderFactory

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

HERE = Path(__file__).parent
URL = "http://localhost:8000"

# The credential values of the two principals in config.yaml. The static provider resolves them through
# the environment, so app.py is started with these exact values below.
ALICE_TOKEN = "alice-token"
BOB_TOKEN = "bob-token"
# What else app.py is started with, for the decisions this process asks of the same authorizer: for openfga,
# the store and model ids seed() returns; nothing for the other backends.
SETTINGS: dict[str, str] = {}


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def chat(self, prompt, token=None, agent="triage"):
        payload = {"prompt": prompt, "session_id": str(uuid.uuid4()), "agent": agent}
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)

    async def catalog(self, token=None):
        """The agents this caller may see, each with the tools it is offered: {id: [tool, ...]}."""
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(f"{self.url}/api/v1/agents", headers=headers)
        assert response.status_code == 200, response.text
        return {entry["id"]: sorted(entry["tools"]) for entry in response.json()["agents"]}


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


async def _serve_app(extra_env=None):
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        cwd=HERE,
        stdout=sys.stdout,
        stderr=sys.stderr,
        env={
            **os.environ,
            "ALICE_TOKEN": ALICE_TOKEN,
            "BOB_TOKEN": BOB_TOKEN,
            **(extra_env or {}),
        },
    )
    try:
        await _wait_until_serving(URL, proc)
    except BaseException:
        _stop(proc)
        raise
    return proc


async def _tool_decisions(token, agent, tools):
    """The decisions the app's tool gate holds for this caller's runs on the agent: asked, in this process, of the
    identity provider and the authorizer config.yaml builds, with the environment app.py was started with."""
    saved = dict(os.environ)
    os.environ.update({"ALICE_TOKEN": ALICE_TOKEN, "BOB_TOKEN": BOB_TOKEN, **SETTINGS})
    try:
        config = Config.get()
        principal = await IdentityProviderFactory.create(config.identity).authenticate(token)
        return await AuthorizerFactory.create(config.authorization).check_tools(principal, agent, tools)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()  # bounded wait + kill fallback so a hung server can't hang the session
        proc.wait()


def _docker_running() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


async def _wait_for(url, timeout=90.0):
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            try:
                if (await client.get(url)).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1.0)
    raise TimeoutError(f"{url} did not answer in time")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client():
    if not _docker_running():
        pytest.skip("the docker daemon is not running: this example needs its OpenFGA container")
    subprocess.run(["docker", "compose", "up", "-d"], cwd=HERE, check=True)
    proc = None
    try:
        await _wait_for("http://localhost:8089/healthz")
        from seed import seed

        settings = seed()
        SETTINGS.update(settings)
        proc = await _serve_app(settings)
        yield APITestClient(URL)
    finally:
        if proc is not None:
            _stop(proc)
        # The containers' own log, before `down` removes it: why one would not start, or refused what it was sent.
        subprocess.run(["docker", "compose", "logs", "--no-color"], cwd=HERE, check=False)
        subprocess.run(["docker", "compose", "down", "-v"], cwd=HERE, check=False)


async def test_alice_is_offered_lookup_ticket_and_not_refund_and_sees_both_agents(
    http_client,
):
    assert await http_client.catalog(ALICE_TOKEN) == {
        "billing": ["invoice_total"],
        "triage": ["lookup_ticket"],
    }


async def test_alice_runs_triage_and_its_tool_answers_for_her(http_client):
    response = await http_client.chat("Call the lookup_ticket tool and repeat its answer exactly.", token=ALICE_TOKEN)
    assert response.status_code == 200, response.text
    assert "looked-up-for=alice" in response.json()["result"]


async def test_refund_never_runs_for_a_caller_below_admin(http_client):
    # Not offered to the model, so the run answers and no refund is made.
    response = await http_client.chat("Call the refund tool and repeat its answer exactly.", token=ALICE_TOKEN)
    assert response.status_code == 200, response.text
    assert "refunded=" not in response.json()["result"]
    # And a call that reached it anyway would be refused with this reason: the tier is Open Agent Kernel's tool
    # policy, applied to the level the authorizer answers for alice on triage.
    decisions = await _tool_decisions(ALICE_TOKEN, "triage", ["lookup_ticket", "refund"])
    assert decisions["lookup_ticket"].allowed
    assert not decisions["refund"].allowed
    assert decisions["refund"].reason == "Tool 'refund' requires level admin; the current principal has write"


async def test_bob_sees_triage_only_and_billing_is_unknown_to_him(http_client):
    assert await http_client.catalog(BOB_TOKEN) == {"triage": ["lookup_ticket"]}
    # The answer an agent that does not exist gets: nothing confirms billing is there.
    response = await http_client.chat("Call the invoice_total tool.", token=BOB_TOKEN, agent="billing")
    assert response.status_code == 404, response.text
    assert "Agent 'billing' not found" in response.text


async def test_a_caller_nobody_authenticated_is_refused_and_sees_nothing(http_client):
    assert await http_client.catalog() == {}
    response = await http_client.chat("Call the lookup_ticket tool.")
    assert response.status_code == 404, response.text


async def test_a_refused_credential_never_reaches_the_agent(http_client):
    response = await http_client.chat("Call the lookup_ticket tool.", token="not-a-credential")
    assert response.status_code == 401, response.text
