"""An OpenFGA model that already exists, asked in its own names through the mapping in config.yaml.

The store holds Acme's model (model.fga) and Acme's grants (seed.GRANTS), and nothing in Open Agent Kernel's
default names, so every answer below is the mapping at work. alice (job role FIN_APPROVER) operates `billing` and
may view invoices and refund; bob (SUPPORT) operates it and may view invoices; carol holds no job role. Tools are
OpenFGA's to decide (`mapping.tool`), one relation each. The app is started as a user would start it and driven
over HTTP: the catalog shows what each caller is offered without the model, and the runs show the tools answering
for the caller the policy admitted.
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

# The credential values of the three principals in config.yaml. The static provider resolves them through the
# environment, so app.py, and the provider this test builds, are given these exact values.
TOKENS = {"ALICE_TOKEN": "alice-token", "BOB_TOKEN": "bob-token", "CAROL_TOKEN": "carol-token"}
ALICE_TOKEN, BOB_TOKEN, CAROL_TOKEN = TOKENS.values()


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def chat(self, prompt, token=None, agent="billing"):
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


async def _serve_app():
    # The app inherits the environment the fixture prepared: the credentials and the store's ids.
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=HERE, stdout=sys.stdout, stderr=sys.stderr, env=os.environ.copy()
    )
    try:
        await _wait_until_serving(URL, proc)
    except BaseException:
        _stop(proc)
        raise
    return proc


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
    saved = dict(os.environ)
    proc = None
    try:
        await _wait_for("http://localhost:8089/healthz")
        from seed import seed

        os.environ.update({**TOKENS, **seed()})
        proc = await _serve_app()
        yield APITestClient(URL)
    finally:
        if proc is not None:
            _stop(proc)
        os.environ.clear()
        os.environ.update(saved)
        # The containers' own log, before `down` removes it: why one would not start, or refused what it was sent.
        subprocess.run(["docker", "compose", "logs", "--no-color"], cwd=HERE, check=False)
        subprocess.run(["docker", "compose", "down", "-v"], cwd=HERE, check=False)


async def test_alice_is_offered_both_tools(http_client):
    assert await http_client.catalog(ALICE_TOKEN) == {"billing": ["lookup_invoice", "refund"]}


async def test_alice_refunds_and_the_tool_answers_for_her(http_client):
    response = await http_client.chat("Call the refund tool and repeat its answer exactly.", token=ALICE_TOKEN)
    assert response.status_code == 200, response.text
    assert "refunded-for=alice" in response.json()["result"]


async def test_bob_is_offered_lookup_invoice_alone_and_runs_it(http_client):
    assert await http_client.catalog(BOB_TOKEN) == {"billing": ["lookup_invoice"]}
    response = await http_client.chat("Call the lookup_invoice tool and repeat its answer exactly.", token=BOB_TOKEN)
    assert response.status_code == 200, response.text
    assert "looked-up-for=bob" in response.json()["result"]


async def test_a_refund_by_bob_is_refused_by_the_openfga_policy(http_client):
    # Not offered to the model, so a run makes no refund.
    response = await http_client.chat("Call the refund tool and repeat its answer exactly.", token=BOB_TOKEN)
    assert response.status_code == 200, response.text
    assert "refunded=" not in response.json()["result"]
    # And a call that reached it anyway would be answered with this reason: the decisions the app's tool gate
    # holds for bob's runs, asked of the same store by the same authorizer config.yaml builds.
    bob = await IdentityProviderFactory.create(Config.get().identity).authenticate(BOB_TOKEN)
    authorizer = AuthorizerFactory.create(Config.get().authorization)
    decisions = await authorizer.check_tools(bob, "billing", ["lookup_invoice", "refund"])
    assert decisions["lookup_invoice"].allowed
    assert not decisions["refund"].allowed
    assert decisions["refund"].reason == "Tool 'refund' is refused by the openfga policy"


async def test_carol_holds_no_job_role_and_billing_is_unknown_to_her(http_client):
    assert await http_client.catalog(CAROL_TOKEN) == {}
    # The answer an agent that does not exist gets: nothing confirms billing is there.
    response = await http_client.chat("Call the lookup_invoice tool.", token=CAROL_TOKEN)
    assert response.status_code == 404, response.text
    assert "Agent 'billing' not found" in response.text


async def test_a_caller_nobody_authenticated_sees_nothing(http_client):
    assert await http_client.catalog() == {}
    response = await http_client.chat("Call the lookup_invoice tool.")
    assert response.status_code == 404, response.text
