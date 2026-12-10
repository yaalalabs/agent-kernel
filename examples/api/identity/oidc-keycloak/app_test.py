"""End-to-end tests of the oidc provider against a real OpenID Connect issuer.

The suite starts the Keycloak in docker-compose.yaml, which imports the realm in keycloak/realm.json,
then starts app.py and calls it with tokens taken from the realm's own token endpoint. Nothing about
the issuer is mocked: the provider discovers Keycloak's keys and validates each token's signature,
issuer, audience and expiry.

Skipped when docker is not available. A Keycloak that already serves the realm on localhost:8080 is
used as it is and left running.
"""

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

HERE = Path(__file__).parent
URL = "http://localhost:8000"
KEYCLOAK = "http://localhost:8080"
ISSUER = f"{KEYCLOAK}/realms/ak"  # the `issuer` of config.yaml

WHO = "Call the whoami tool and repeat its answer exactly."


def _issuer_answers() -> bool:
    try:
        return httpx.get(f"{ISSUER}/.well-known/openid-configuration", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="session")
def keycloak():
    """The realm of keycloak/realm.json, served on localhost:8080."""
    if _issuer_answers():
        yield  # already running (started by hand, or by a CI service): use it and leave it running
        return
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed or not in PATH")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("the docker daemon is not running")

    subprocess.run(["docker", "compose", "up", "--detach"], cwd=HERE, check=True)
    try:
        deadline = time.monotonic() + 180
        while not _issuer_answers():
            if time.monotonic() > deadline:
                raise TimeoutError(
                    "Keycloak did not serve the realm in time; its log is printed before the containers are removed"
                )
            time.sleep(2)
        yield
    finally:
        # The containers' own log, before `down` removes it: why one would not start, or refused what it was sent.
        subprocess.run(["docker", "compose", "logs", "--no-color"], cwd=HERE, check=False)
        subprocess.run(["docker", "compose", "down", "--volumes"], cwd=HERE, check=False)


def token_for(username, password, client_id="ak-api", realm="ak"):
    """An access token from the realm's token endpoint, as the user (the password grant)."""
    response = httpx.post(
        f"{KEYCLOAK}/realms/{realm}/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": client_id, "username": username, "password": password},
        timeout=30.0,
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def claims_of(token):
    """The token's claims, read without verifying it: for the tests' expectations only."""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def chat(self, prompt, token=None):
        payload = {"prompt": prompt, "session_id": str(uuid.uuid4()), "agent": "assistant"}
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)

    async def whoami(self, token=None):
        response = await self.chat(WHO, token=token)
        assert response.status_code == 200, response.text
        answer = response.json()["result"]
        print(f"\n[whoami] {answer}", flush=True)  # visible with pytest -s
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
async def http_client(keycloak):
    proc = subprocess.Popen([sys.executable, "app.py"], stdout=sys.stdout, stderr=sys.stderr, env={**os.environ})
    try:
        await _wait_until_serving(URL, proc)
        yield APITestClient(URL)
    finally:
        proc.terminate()
        proc.wait()


async def test_a_token_of_the_realm_reaches_the_tool_as_its_user(http_client):
    token = token_for("alice", "alice-password")

    answer = await http_client.whoami(token)

    for fact in (
        f"subject={claims_of(token)['sub']}",
        "provider=oidc",
        f"namespace={ISSUER}",
        "username=alice",
        "email=alice@example.com",
    ):
        assert fact in answer, answer


def _groups(answer):
    """The groups= field of a whoami answer; a failure shows the answer when the model left the field out."""
    match = re.search(r"groups=([^;\n]*)", answer)
    assert match, answer
    return match.group(1)


async def test_realm_roles_arrive_as_groups_and_the_mapper_turns_them_into_roles(http_client):
    alice = await http_client.whoami(token_for("alice", "alice-password"))
    bob = await http_client.whoami(token_for("bob", "bob-password"))

    # `claims.groups: realm_access.roles` reads the nested claim; `role_mapper` maps ops and finance.
    assert "ops" in _groups(alice) and "roles=admin" in alice, alice
    assert "finance" in _groups(bob) and "roles=reader" in bob, bob


async def test_two_users_are_two_principals(http_client):
    alice, bob = token_for("alice", "alice-password"), token_for("bob", "bob-password")
    assert claims_of(alice)["sub"] != claims_of(bob)["sub"]
    assert f"subject={claims_of(bob)['sub']}" in await http_client.whoami(bob)


async def test_a_token_changed_after_it_was_signed_is_a_401(http_client):
    header, payload, signature = token_for("bob", "bob-password").split(".")
    claims = claims_of(f"{header}.{payload}.{signature}")
    claims["realm_access"] = {"roles": ["ops"]}  # bob gives himself alice's role
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")

    response = await http_client.chat(WHO, token=f"{header}.{forged}.{signature}")

    assert response.status_code == 401
    assert response.json()["detail"] == "Unauthorized"  # the reason stays in the server's log


async def test_a_token_of_another_realm_is_a_401(http_client):
    # A valid token of the same Keycloak, signed by another realm's key: the issuer is not the configured one.
    other_realm = token_for("admin", "admin", client_id="admin-cli", realm="master")

    response = await http_client.chat(WHO, token=other_realm)

    assert response.status_code == 401


async def test_a_token_that_was_not_issued_for_this_api_is_a_401(http_client):
    # alice's own token, from the right realm, but taken through a client that does not name ak-api as its audience.
    not_for_us = token_for("alice", "alice-password", client_id="other-app")
    assert "ak-api" not in str(claims_of(not_for_us).get("aud", ""))

    response = await http_client.chat(WHO, token=not_for_us)

    assert response.status_code == 401


async def test_a_request_without_a_token_runs_as_the_anonymous_principal(http_client):
    answer = await http_client.whoami()
    assert "subject=anonymous" in answer and "provider=anonymous" in answer, answer
