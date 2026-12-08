"""Tests of the bring-your-own provider, at two levels.

`TestApiKeyProviderContract` runs the provider through `IdentityProviderContract`, the suite Open Agent
Kernel ships for any provider implementation: no app, no model. The tests after it start the app as a
user would and send keys over HTTP, where the same provider authenticates every request.
"""

import asyncio
import os
import subprocess
import sys
import uuid

import httpx
import pytest
import pytest_asyncio
from agentkernel.core import Config
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import IdentityProviderFactory
from agentkernel.identity.provider.testing import IdentityProviderContract
from agentkernel.secret import SecretManager

from provider import ApiKeyProvider

URL = "http://localhost:8000"

# The signing secret the app and the provider under contract are given. A real deployment keeps it
# in a secret store; here it is an environment variable the test sets.
SIGNING_SECRET = "a-signing-secret-for-the-tests"
REPORTING_KEY = ApiKeyProvider.mint("reporting", SIGNING_SECRET)
NIGHTLY_KEY = ApiKeyProvider.mint("nightly-sync", SIGNING_SECRET)


@pytest.fixture
def signing_secret(monkeypatch):
    monkeypatch.setenv("API_KEY_SIGNING_SECRET", SIGNING_SECRET)
    SecretManager.reset()
    yield
    SecretManager.reset()


class TestApiKeyProviderContract(IdentityProviderContract):
    """What every identity provider must do, asserted for this one."""

    @pytest.fixture
    def provider(self, signing_secret):
        # The provider exactly as the app builds it: from the `identity.provider` block of config.yaml.
        return ApiKeyProvider(Config.get().identity.provider)

    @pytest.fixture
    def valid_credential(self):
        expected = {
            "subject": "reporting",
            "kind": "service",
            "namespace": "acme-keys",
            "claims": {"key_id": "reporting", "tier": "gold"},
        }
        return REPORTING_KEY, expected

    @pytest.fixture
    def invalid_credentials(self):
        return [
            "",
            "not-an-api-key",
            "ak_reporting_",  # no signature
            "ak_reporting_" + "0" * 64,  # a forged signature
            ApiKeyProvider.mint("reporting", "another-secret"),  # signed by someone else
            ApiKeyProvider.mint("retired-job", SIGNING_SECRET),  # signed here, but its key id is not listed any more
            REPORTING_KEY.replace("ak_", "AK_"),
        ]


def test_the_configured_role_mapper_turns_the_tier_into_roles(signing_secret):
    # The factory wraps the provider with the `role_mapper` of config.yaml, as it does when the app starts.
    provider = IdentityProviderFactory.create(Config.get().identity)

    assert asyncio.run(provider.authenticate(REPORTING_KEY)).roles == ["priority"]
    assert asyncio.run(provider.authenticate(NIGHTLY_KEY)).roles == ["batch"]


def test_a_missing_signing_secret_stops_the_app_before_it_serves_anything(monkeypatch):
    monkeypatch.delenv("API_KEY_SIGNING_SECRET", raising=False)
    SecretManager.reset()
    try:
        with pytest.raises(AKConfigError, match="API_KEY_SIGNING_SECRET"):
            IdentityProviderFactory.create(Config.get().identity)
    finally:
        SecretManager.reset()


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def chat(self, prompt, key=None):
        payload = {"prompt": prompt, "session_id": str(uuid.uuid4()), "agent": "assistant"}
        # An API key travels where every credential does: as the bearer token of the request.
        headers = {"Authorization": f"Bearer {key}"} if key is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)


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


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def http_client():
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        stdout=sys.stdout,
        stderr=sys.stderr,
        env={**os.environ, "API_KEY_SIGNING_SECRET": SIGNING_SECRET},
    )
    try:
        await _wait_until_serving(URL, proc)
        yield APITestClient(URL)
    finally:
        proc.terminate()
        proc.wait()


@pytest.mark.asyncio(loop_scope="module")
async def test_a_signed_key_reaches_the_tool_as_a_service_principal(http_client):
    response = await http_client.chat("Call the whoami tool and repeat its answer exactly.", key=REPORTING_KEY)
    assert response.status_code == 200, response.text
    answer = response.json()["result"]
    print(f"\n[whoami] {answer}", flush=True)  # visible with pytest -s
    for fact in (
        "subject=reporting",
        "kind=service",
        "provider=api_key",
        "namespace=acme-keys",
        "key_id=reporting",
        "tier=gold",
    ):
        assert fact in answer, answer
    assert "roles=priority" in answer, answer  # derived by the role mapper from the tier


@pytest.mark.asyncio(loop_scope="module")
async def test_each_key_is_its_own_principal(http_client):
    response = await http_client.chat("Call the whoami tool and repeat its answer exactly.", key=NIGHTLY_KEY)
    assert response.status_code == 200, response.text
    answer = response.json()["result"]
    assert "subject=nightly-sync" in answer and "roles=batch" in answer, answer


@pytest.mark.asyncio(loop_scope="module")
async def test_a_forged_key_is_a_401(http_client):
    response = await http_client.chat("Call the whoami tool.", key="ak_reporting_" + "0" * 64)
    assert response.status_code == 401
    assert response.json()["detail"] == "Unauthorized"  # why it was refused stays in the server's log


@pytest.mark.asyncio(loop_scope="module")
async def test_a_key_whose_id_is_no_longer_listed_is_a_401(http_client):
    retired = ApiKeyProvider.mint("retired-job", SIGNING_SECRET)  # correctly signed, but not in config.yaml
    response = await http_client.chat("Call the whoami tool.", key=retired)
    assert response.status_code == 401
