"""A proprietary policy service, reached through an `EngineAuthorizer` subclass of the application's own.

Acme's service (acme_policy.py, a stand-in) answers from policy.json in its own names, and AcmeAuthorizer
(authorizer.py) asks it through the mapping in config.yaml. The policy is the one the `existing-model` example
holds in OpenFGA: alice (job role FIN_APPROVER) operates `billing` and may view invoices and refund; bob (SUPPORT)
operates it and may view invoices; carol holds no job role. The app is started as a user would start it and
driven over HTTP. The service's audit log shows every question was asked in Acme's names, and a service that
cannot answer stops the run: an engine that cannot answer never approves.
"""

import asyncio
import json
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

# Every name Acme's policy uses: what each recorded question must be written in.
ACME_PERMISSIONS = {"agents.view", "agents.operate", "agents.own", "invoices.read", "refunds.create"}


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


async def _serve_app(url=URL, extra_env=None):
    # The app inherits the environment the fixture prepared: the credentials and where the audit log goes.
    env = {**os.environ, **(extra_env or {})}
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=HERE, stdout=sys.stdout, stderr=sys.stderr, env=env)
    try:
        await _wait_until_serving(url, proc)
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


@pytest.fixture(scope="session")
def audit_log(tmp_path_factory):
    """The service's audit log for this run, in place of config.yaml's: one JSON line per question."""
    return tmp_path_factory.mktemp("acme") / "acme-audit.jsonl"


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client(audit_log):
    saved = dict(os.environ)
    # A setting of the block's own is overridden from the environment like any other: AK_AUTHORIZATION__<NAME>.
    os.environ.update({**TOKENS, "AK_AUTHORIZATION__AUDIT_LOG": str(audit_log)})
    proc = None
    try:
        proc = await _serve_app()
        yield APITestClient(URL)
    finally:
        if proc is not None:
            _stop(proc)
        os.environ.clear()
        os.environ.update(saved)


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


async def test_a_refund_by_bob_is_refused_by_the_acme_policy(http_client):
    # Not offered to the model, so a run makes no refund.
    response = await http_client.chat("Call the refund tool and repeat its answer exactly.", token=BOB_TOKEN)
    assert response.status_code == 200, response.text
    assert "refunded=" not in response.json()["result"]
    # And a call that reached it anyway would be answered with this reason: the decisions the app's tool gate
    # holds for bob's runs, asked by the same authorizer config.yaml builds.
    bob = await IdentityProviderFactory.create(Config.get().identity).authenticate(BOB_TOKEN)
    authorizer = AuthorizerFactory.create(Config.get().authorization)
    decisions = await authorizer.check_tools(bob, "billing", ["lookup_invoice", "refund"])
    assert decisions["lookup_invoice"].allowed
    assert not decisions["refund"].allowed
    assert decisions["refund"].reason == "Tool 'refund' is refused by the acme policy"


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


async def test_every_question_was_asked_in_acmes_names(http_client, audit_log):
    # Run after the tests above, so the log holds every question their requests led to.
    questions = [json.loads(line) for line in audit_log.read_text().splitlines()]
    assert questions
    for question in questions:
        assert all(subject.startswith(("employees/", "roles/")) for subject in question["subjects"]), question
        assert question["action"] in ACME_PERMISSIONS, question
        assert question["resource"] == "agents/billing", question
    # Both kinds of question were asked: levels, and the tools the service decides.
    assert {"agents.operate", "refunds.create"} <= {question["action"] for question in questions}


async def test_a_policy_service_that_cannot_answer_stops_the_run(http_client, tmp_path):
    # A second app whose service loses its policy once it is serving: the file is there at startup, so the app
    # starts, and gone when the first question comes.
    policy = tmp_path / "policy.json"
    shutil.copy(HERE / "policy.json", policy)
    url = "http://localhost:8001"
    proc = await _serve_app(url, {"AK_API__PORT": "8001", "AK_AUTHORIZATION__POLICY_FILE": str(policy)})
    try:
        policy.unlink()
        response = await APITestClient(url).chat(
            "Call the refund tool and repeat its answer exactly.", token=ALICE_TOKEN
        )
    finally:
        _stop(proc)
    # The run never starts, so no tool runs: the error names the engine and the kind of failure, and nothing else.
    assert response.status_code == 500, response.text
    assert "acme could not answer: FileNotFoundError" in response.text
    assert "refunded=" not in response.text
