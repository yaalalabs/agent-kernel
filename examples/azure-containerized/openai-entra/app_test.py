"""Tests of the deployed Entra ID example: a client takes an access token for the API from Entra ID and calls the agent.

Each setting is read from the environment, else from the stack's Terraform outputs (`terraform output` in deploy/,
where deploy.sh leaves the state); the suite is skipped when neither has them:

- AK_TEST_ENDPOINT: the chat route (output `agent_invoke_url`);
- AK_TEST_ENTRA_TENANT_ID, AK_TEST_ENTRA_SCOPE: the tenant, and the scope a token for the API is asked for with
  (outputs `tenant_id`, `api_scope`);
- AK_TEST_ENTRA_CLIENT_ID, AK_TEST_ENTRA_CLIENT_SECRET, AK_TEST_ENTRA_CLIENT_OBJECT_ID: the test client Terraform
  registered, and the object id of its service principal (outputs `test_client_id`, `test_client_secret`,
  `test_client_object_id`).
"""

import asyncio
import base64
import json
import os
import subprocess
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

DEPLOY = Path(__file__).parent / "deploy"

ASK = "Call the whoami tool and repeat its answer exactly."

# Each setting: its environment variable, and the Terraform output it is read from otherwise.
SETTINGS = {
    "endpoint": ("AK_TEST_ENDPOINT", "agent_invoke_url"),
    "tenant_id": ("AK_TEST_ENTRA_TENANT_ID", "tenant_id"),
    "scope": ("AK_TEST_ENTRA_SCOPE", "api_scope"),
    "client_id": ("AK_TEST_ENTRA_CLIENT_ID", "test_client_id"),
    "client_secret": ("AK_TEST_ENTRA_CLIENT_SECRET", "test_client_secret"),
    "client_object_id": ("AK_TEST_ENTRA_CLIENT_OBJECT_ID", "test_client_object_id"),
}


def terraform_outputs() -> dict:
    """The stack's Terraform outputs, or nothing when there is no state to read them from."""
    try:
        result = subprocess.run(["terraform", "output", "-json"], cwd=DEPLOY, capture_output=True, text=True)
    except FileNotFoundError:
        return {}
    if result.returncode != 0:
        return {}
    return {name: output.get("value") for name, output in json.loads(result.stdout or "{}").items()}


def claims_of(token: str) -> dict:
    """The token's claims, read without verifying it: what the tests expect the app to report."""
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class APITestClient:
    def __init__(self, settings: dict):
        self.endpoint = settings["endpoint"]
        self.settings = settings

    def token(self, scope: str | None = None) -> str:
        """An access token for the scope (the API's by default), from Entra ID, as the test client itself."""
        response = httpx.post(
            f"https://login.microsoftonline.com/{self.settings['tenant_id']}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.settings["client_id"],
                "client_secret": self.settings["client_secret"],
                "scope": scope or self.settings["scope"],
            },
            timeout=30.0,
        )
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    async def call(self, method: str, url: str, token: str | None, payload: dict | None = None) -> httpx.Response:
        """Send a request, with the bearer token unless it is None, retrying while the app starts."""
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            for attempt in range(3):
                try:
                    resp = await client.request(method, url, json=payload, headers=headers)
                except httpx.TimeoutException:
                    if attempt == 2:
                        raise
                    continue
                if resp.status_code < 500 or attempt == 2:
                    return resp
                await asyncio.sleep(5)
        return resp

    async def whoami(self, token: str | None) -> httpx.Response:
        """GET the whoami route, beside the chat route (<gateway>/api/v1/whoami)."""
        return await self.call("GET", f"{self.endpoint.rsplit('/', 1)[0]}/whoami", token)

    async def ask(self, token: str | None) -> httpx.Response:
        """Ask the agent to call its whoami tool."""
        payload = {"prompt": ASK, "session_id": str(uuid.uuid4()), "agent": "assistant"}
        return await self.call("POST", self.endpoint, token, payload)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def app():
    outputs = terraform_outputs()
    settings = {key: os.getenv(variable) or outputs.get(output) for key, (variable, output) in SETTINGS.items()}
    missing = [SETTINGS[key][0] for key, value in settings.items() if not value]
    if missing:
        pytest.skip(f"no deployed stack: set {', '.join(missing)}, or run deploy/deploy.sh first")
    yield APITestClient(settings)


@pytest.mark.order(1)
async def test_the_route_reports_the_client_entra_id_issued_the_token_to(app):
    token = app.token()
    claims = claims_of(token)
    # A v2.0 token, which the API's registration asks for (requested_access_token_version = 2 in deploy/main.tf).
    assert claims["ver"] == "2.0"

    resp = await app.whoami(token)

    assert resp.status_code == 200, resp.text
    caller = resp.json()
    # The subject is the token's `oid`: the object id of the test client's service principal.
    assert caller["subject"] == claims["oid"] == app.settings["client_object_id"]
    assert caller["provider"] == "entra"
    assert caller["namespace"] == f"https://login.microsoftonline.com/{app.settings['tenant_id']}/v2.0" == claims["iss"]
    assert caller["tenant"] == app.settings["tenant_id"]
    assert caller["client"] == app.settings["client_id"]


@pytest.mark.order(2)
async def test_the_agent_tool_sees_the_same_caller(app):
    resp = await app.ask(app.token())

    assert resp.status_code == 200, resp.text
    answer = resp.json()["result"]
    print(f"\n[assistant] {answer}", flush=True)  # visible with pytest -s
    assert f"subject={app.settings['client_object_id']}" in answer, answer
    assert f"tenant={app.settings['tenant_id']}" in answer, answer


@pytest.mark.order(3)
async def test_a_caller_without_a_token_is_anonymous_and_may_not_run_the_agent(app):
    # The identity provider refuses no request for having no token: it runs as the anonymous principal...
    resp = await app.whoami(None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["subject"] == "anonymous"

    # ...which the authorization block of config.yaml grants nothing, so the agent is not found for it.
    resp = await app.ask(None)
    assert resp.status_code == 404, resp.text


@pytest.mark.order(4)
async def test_a_token_entra_id_issued_for_another_resource_is_refused(app):
    # The same client, the same tenant, but a token for Microsoft Graph: not for this API.
    token = app.token("https://graph.microsoft.com/.default")

    resp = await app.whoami(token)

    assert resp.status_code == 401, resp.text


@pytest.mark.order(5)
async def test_a_token_changed_after_signing_is_refused(app):
    header, payload, signature = app.token().split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["oid"] = str(uuid.uuid4())
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")

    resp = await app.whoami(f"{header}.{forged}.{signature}")

    assert resp.status_code == 401, resp.text
