"""Tests of the deployed Firebase example: a user signs up and in with Firebase Authentication and calls the agent.

Each setting is read from the environment, else from the stack's Terraform outputs (`terraform output` in deploy/,
where deploy.sh leaves the state); the suite is skipped when neither has them:

- AK_TEST_FIREBASE_SERVICE_URL: the edge's Cloud Run URL (output `service_url`). Not the API Gateway URL in
  AK_TEST_ENDPOINT: the gateway replaces the caller's Authorization header with its own (see deploy/main.tf);
- AK_TEST_FIREBASE_PROJECT_ID, AK_TEST_FIREBASE_API_KEY: the project, and its web API key for the Identity
  Toolkit endpoints (outputs `firebase_project_id`, `firebase_api_key`).

Each run signs up a user of its own, `ak-test-<random>@example.com`, and deletes it at the end.
"""

import asyncio
import base64
import json
import os
import secrets
import subprocess
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

DEPLOY = Path(__file__).parent / "deploy"
IDENTITY_TOOLKIT = "https://identitytoolkit.googleapis.com/v1"

ASK = "Call the whoami tool and repeat its answer exactly."

# Each setting: its environment variable, and the Terraform output it is read from otherwise.
SETTINGS = {
    "service_url": ("AK_TEST_FIREBASE_SERVICE_URL", "service_url"),
    "project_id": ("AK_TEST_FIREBASE_PROJECT_ID", "firebase_project_id"),
    "api_key": ("AK_TEST_FIREBASE_API_KEY", "firebase_api_key"),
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


class FirebaseUser:
    """A user of the project's Firebase Authentication, signed up and in through the Identity Toolkit REST API."""

    def __init__(self, api_key: str):
        self._api_key = api_key
        self.email = f"ak-test-{secrets.token_hex(6)}@example.com"
        self._password = secrets.token_urlsafe(24)
        self.uid: str | None = None

    def _post(self, method: str, body: dict) -> dict:
        response = httpx.post(
            f"{IDENTITY_TOOLKIT}/accounts:{method}", params={"key": self._api_key}, json=body, timeout=30.0
        )
        assert response.status_code == 200, f"accounts:{method} answered {response.status_code}: {response.text}"
        return response.json()

    def sign_up(self) -> None:
        body = {"email": self.email, "password": self._password, "returnSecureToken": True}
        self.uid = self._post("signUp", body)["localId"]

    def sign_in(self) -> str:
        """A fresh id token for the user (signInWithPassword)."""
        body = {"email": self.email, "password": self._password, "returnSecureToken": True}
        return self._post("signInWithPassword", body)["idToken"]

    def delete(self) -> None:
        self._post("delete", {"idToken": self.sign_in()})


class APITestClient:
    def __init__(self, service_url: str):
        self.service_url = service_url.rstrip("/")

    async def call(self, method: str, path: str, token: str | None, payload: dict | None = None) -> httpx.Response:
        """Send a request to the edge, with the bearer token unless it is None, retrying cold-start failures."""
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=120.0) as client:
            for attempt in range(3):
                try:
                    resp = await client.request(method, f"{self.service_url}{path}", json=payload, headers=headers)
                except httpx.TimeoutException:
                    if attempt == 2:
                        raise
                    continue
                if resp.status_code < 500 or attempt == 2:
                    return resp
                await asyncio.sleep(5)
        return resp

    async def whoami(self, token: str | None) -> httpx.Response:
        """GET the whoami route app.py adds, served under the custom router prefix."""
        return await self.call("GET", "/custom/whoami", token)

    async def ask(self, token: str | None) -> httpx.Response:
        """Ask the agent to call its whoami tool; the agent runs on the runner, behind Pub/Sub."""
        payload = {"prompt": ASK, "session_id": str(uuid.uuid4()), "agent": "assistant"}
        return await self.call("POST", "/api/v1/chat", token, payload)


@pytest.fixture(scope="session")
def settings():
    outputs = terraform_outputs()
    found = {key: os.getenv(variable) or outputs.get(output) for key, (variable, output) in SETTINGS.items()}
    missing = [SETTINGS[key][0] for key, value in found.items() if not value]
    if missing:
        pytest.skip(f"no deployed stack: set {', '.join(missing)}, or run deploy/deploy.sh first")
    return found


@pytest.fixture(scope="session")
def user(settings):
    user = FirebaseUser(settings["api_key"])
    user.sign_up()
    yield user
    user.delete()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def app(settings):
    yield APITestClient(settings["service_url"])


@pytest.mark.order(1)
async def test_the_route_reports_the_user_who_signed_in(app, user, settings):
    token = user.sign_in()
    claims = claims_of(token)

    resp = await app.whoami(token)

    assert resp.status_code == 200, resp.text
    caller = resp.json()
    # The subject is the user's uid; the namespace the project's issuer.
    assert caller["subject"] == user.uid == claims["sub"]
    assert caller["provider"] == "firebase"
    assert caller["namespace"] == f"https://securetoken.google.com/{settings['project_id']}" == claims["iss"]
    assert caller["email"] == user.email
    assert caller["sign_in_provider"] == "password"


@pytest.mark.order(2)
async def test_the_agent_tool_on_the_runner_sees_the_same_user(app, user):
    # The edge authenticates the request and queues it with the principal; the runner's tool reads it there.
    resp = await app.ask(user.sign_in())

    assert resp.status_code == 200, resp.text
    answer = resp.json()["result"]
    print(f"\n[assistant] {answer}", flush=True)  # visible with pytest -s
    assert f"subject={user.uid}" in answer, answer
    assert f"email={user.email}" in answer, answer


@pytest.mark.order(3)
async def test_a_caller_without_a_token_is_anonymous_and_may_not_run_the_agent(app):
    # The identity provider refuses no request for having no token: it runs as the anonymous principal...
    resp = await app.whoami(None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["subject"] == "anonymous"

    # ...which the authorization block of config.yaml grants nothing: the edge answers that the agent does not
    # exist, before anything is queued.
    resp = await app.ask(None)
    assert resp.status_code == 404, resp.text


@pytest.mark.order(4)
async def test_a_token_changed_after_signing_is_refused(app, user):
    header, payload, signature = user.sign_in().split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["roles"] = ["admin"]  # the custom claim the provider reads groups from
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")

    resp = await app.whoami(f"{header}.{forged}.{signature}")

    assert resp.status_code == 401, resp.text
