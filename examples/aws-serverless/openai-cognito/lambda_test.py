"""Tests of the deployed Cognito example: a user signs in to the user pool and calls the agent with the access token.

Each setting is read from the environment, else from the stack's Terraform outputs (`terraform output` in deploy/,
where deploy.sh leaves the state); the suite is skipped when neither has them:

- AK_TEST_ENDPOINT: the chat route (output `agent_invoke_url`);
- AK_TEST_COGNITO_REGION, AK_TEST_COGNITO_CLIENT_ID: the pool's region and app client id (outputs `cognito_region`,
  `cognito_client_id`);
- AK_TEST_COGNITO_USERNAME, AK_TEST_COGNITO_PASSWORD: the test user Terraform created in the group `ops` (outputs
  `test_username`, `test_password`).
"""

import asyncio
import base64
import json
import os
import subprocess
import uuid
from pathlib import Path

import boto3
import httpx
import pytest
import pytest_asyncio
from botocore import UNSIGNED
from botocore.config import Config

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

DEPLOY = Path(__file__).parent / "deploy"

ASK = "Call the whoami tool and repeat its answer exactly."

# Each setting: its environment variable, and the Terraform output it is read from otherwise.
SETTINGS = {
    "endpoint": ("AK_TEST_ENDPOINT", "agent_invoke_url"),
    "region": ("AK_TEST_COGNITO_REGION", "cognito_region"),
    "client_id": ("AK_TEST_COGNITO_CLIENT_ID", "cognito_client_id"),
    "username": ("AK_TEST_COGNITO_USERNAME", "test_username"),
    "password": ("AK_TEST_COGNITO_PASSWORD", "test_password"),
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

    def sign_in(self) -> dict:
        """The test user's tokens from the user pool (InitiateAuth, USER_PASSWORD_AUTH): AccessToken, IdToken, ...

        InitiateAuth takes no AWS credentials: the app client is public, and the user's password is the proof.
        """
        client = boto3.client(
            "cognito-idp", region_name=self.settings["region"], config=Config(signature_version=UNSIGNED)
        )
        result = client.initiate_auth(
            AuthFlow="USER_PASSWORD_AUTH",
            ClientId=self.settings["client_id"],
            AuthParameters={"USERNAME": self.settings["username"], "PASSWORD": self.settings["password"]},
        )
        return result["AuthenticationResult"]

    async def call(self, method: str, url: str, token: str | None, payload: dict | None = None) -> httpx.Response:
        """Send a request, with the bearer token unless it is None, retrying cold-start failures."""
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            for attempt in range(3):  # serverless cold starts can exceed the gateway timeout
                try:
                    resp = await client.request(method, url, json=payload, headers=headers)
                except httpx.TimeoutException:
                    if attempt == 2:
                        raise
                    continue
                # A cold start can outlast the response-store wait: the router then answers 200 with no result, so retry that too
                missed_reply = resp.status_code == 200 and "result" not in resp.json()
                if (resp.status_code < 500 and not missed_reply) or attempt == 2:
                    return resp
                await asyncio.sleep(5)
        return resp

    async def whoami(self, token: str | None) -> httpx.Response:
        """GET the whoami route, beside the chat route (<api>/api/v1/whoami)."""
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
async def test_the_route_reports_the_user_who_signed_in(app):
    token = app.sign_in()["AccessToken"]
    claims = claims_of(token)

    resp = await app.whoami(token)

    assert resp.status_code == 200, resp.text
    caller = resp.json()
    # The subject is the user's `sub`; the namespace the pool's issuer, so one user is one identity everywhere.
    assert caller["subject"] == claims["sub"]
    assert caller["provider"] == "cognito"
    assert caller["namespace"] == claims["iss"]
    assert caller["groups"] == ["ops"]  # from cognito:groups
    assert caller["username"] == app.settings["username"]
    assert caller["client_id"] == app.settings["client_id"]


@pytest.mark.order(2)
async def test_the_agent_tool_sees_the_same_user(app):
    token = app.sign_in()["AccessToken"]

    resp = await app.ask(token)

    assert resp.status_code == 200, resp.text
    answer = resp.json()["result"]
    print(f"\n[assistant] {answer}", flush=True)  # visible with pytest -s
    assert f"subject={claims_of(token)['sub']}" in answer, answer
    assert "groups=ops" in answer, answer


@pytest.mark.order(3)
async def test_a_request_without_a_token_is_rejected(app):
    resp = await app.whoami(None)

    assert resp.status_code in (401, 403), resp.text


@pytest.mark.order(4)
async def test_an_id_token_is_refused(app):
    # The pool issues an id token beside the access token, for the same user and signed with the same key. The
    # provider accepts the token_use config.yaml names, `access`, and the authorizer answers 401 for anything else.
    tokens = app.sign_in()
    assert claims_of(tokens["IdToken"])["token_use"] == "id"

    resp = await app.whoami(tokens["IdToken"])

    assert resp.status_code == 401, resp.text


@pytest.mark.order(5)
async def test_a_token_changed_after_signing_is_refused(app):
    header, payload, signature = app.sign_in()["AccessToken"].split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["cognito:groups"] = ["ops", "admin"]
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")

    resp = await app.whoami(f"{header}.{forged}.{signature}")

    assert resp.status_code == 401, resp.text
