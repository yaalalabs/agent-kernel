"""Cost management through the LiteLLM proxy in docker-compose.yaml.

The agent runs on ak-mock, a priced fixed reply, so the tests need no provider key: each call is billed to the caller's
own key at gpt-4o-mini's price, the usage route reads it back, budgets go through the rule in budget_rules.py, and an
exhausted budget reaches the caller with the proxy's own status and message.
"""

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

HERE = Path(__file__).parent
URL = "http://localhost:8000"
GATEWAY = "http://localhost:4000"
GATEWAY_READY = f"{GATEWAY}/health/liveliness"
# The credential values of the principals in config.yaml, and the proxy's master key from docker-compose.yaml.
TOKENS = {
    "ALICE_TOKEN": "alice-token",
    "BOB_TOKEN": "bob-token",
    "CAROL_TOKEN": "carol-token",
    "APP_TOKEN": "app-token",
}
ALICE, BOB, CAROL, APP = TOKENS["ALICE_TOKEN"], TOKENS["BOB_TOKEN"], TOKENS["CAROL_TOKEN"], TOKENS["APP_TOKEN"]
# The principals of config.yaml are charged as `static|<subject>`; the app's end users as `end-users|<user>`.
EMMA_ID = "end-users|emma"
ADMIN_KEY = "sk-ak-example"
# LiteLLM 1.105.7 refuses a call over its user's budget with 422 and "ExceededBudget: User=<id> over budget. ...".
REFUSAL_STATUS, REFUSAL_TEXT = 422, "over budget"


class APITestClient:
    def __init__(self, url: str) -> None:
        self.url = url

    async def chat(
        self, token: str, prompt: str = "Say hi", session_id: str | None = None, on_behalf_of: str | None = None
    ) -> httpx.Response:
        payload = {"prompt": prompt, "session_id": session_id or str(uuid.uuid4()), "agent": "assistant"}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=_auth(token, on_behalf_of))

    async def usage(self, token: str, on_behalf_of: str | None = None, **params: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await client.get(f"{self.url}/api/v1/cost/usage", params=params, headers=_auth(token, on_behalf_of))

    async def set_budget(self, token: str, user_id: str, max_budget: float, duration: str = "30d") -> httpx.Response:
        body = {"user_id": user_id, "max_budget": max_budget, "duration": duration}
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await client.put(f"{self.url}/api/v1/cost/budgets", json=body, headers=_auth(token))


def _auth(token: str, on_behalf_of: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if on_behalf_of is not None:
        headers["X-On-Behalf-Of"] = on_behalf_of  # honoured for a caller in the `apps` group only (on_behalf.py)
    return headers


def key_alias(user_id: str) -> str:
    """The alias Agent Kernel gives a user's key at the gateway (LLMGateway.alias_for)."""
    return "ak-" + hashlib.sha256(user_id.encode()).hexdigest()[:32]


async def gateway_user(user_id: str) -> dict[str, Any] | None:
    """What the proxy holds for a user, read on its admin API with the master key; None when it has no such user."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(f"{GATEWAY}/user/info", params={"user_id": user_id}, headers=_auth(ADMIN_KEY))
    if response.status_code == 404:
        return None
    response.raise_for_status()
    body = response.json()
    if not body.get("user_info"):
        return None
    return {
        "keys": sorted(key["key_alias"] for key in body.get("keys", [])),
        "max_budget": body["user_info"]["max_budget"],
    }


def _stop(proc: subprocess.Popen) -> None:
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


async def _wait_for(url: str, timeout: float, proc: subprocess.Popen | None = None) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(f"app.py exited with code {proc.returncode} before it served a request")
            try:
                if (await client.get(url)).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1.0)
    raise TimeoutError(f"{url} did not answer in time")


async def _eventually(check: Any, timeout: float = 60.0) -> Any:
    """Polls ``check`` until it returns something truthy: the proxy writes spend a moment after a call."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        result = await check()
        if result or asyncio.get_running_loop().time() > deadline:
            return result
        await asyncio.sleep(1.0)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client() -> AsyncIterator[APITestClient]:
    if not _docker_running():
        pytest.skip("the docker daemon is not running: this example needs its LiteLLM proxy")
    subprocess.run(["docker", "compose", "up", "-d"], cwd=HERE, check=True)
    proc = None
    try:
        # The first boot runs the proxy's database migrations.
        await _wait_for(GATEWAY_READY, timeout=240.0)
        proc = subprocess.Popen(
            [sys.executable, "app.py"],
            cwd=HERE,
            stdout=sys.stdout,
            stderr=sys.stderr,
            env={**os.environ, **TOKENS, "LLM_GATEWAY_ADMIN_KEY": ADMIN_KEY, "COST_EXAMPLE_MODEL": "ak-mock"},
        )
        await _wait_for(f"{URL}/health", timeout=60.0, proc=proc)
        yield APITestClient(URL)
    finally:
        if proc is not None:
            _stop(proc)
        # The containers' own log, before `down` removes it: why one would not start, or refused what it was sent.
        subprocess.run(["docker", "compose", "logs", "--no-color", "litellm"], cwd=HERE, check=False)
        subprocess.run(["docker", "compose", "down", "-v"], cwd=HERE, check=False)


async def test_a_call_goes_through_the_gateway_as_the_caller(http_client: APITestClient) -> None:
    response = await http_client.chat(BOB)
    assert response.status_code == 200, response.text
    assert response.json()["result"] == "pong"


async def test_the_usage_route_reads_the_callers_own_usage(http_client: APITestClient) -> None:
    assert (await http_client.chat(BOB)).status_code == 200

    async def priced_rows() -> list[dict]:
        report = (await http_client.usage(BOB)).json()
        return [row for row in report["rows"] if row["cost"] is not None and float(row["cost"]) > 0]

    rows = await _eventually(priced_rows)
    assert rows, "the proxy recorded no priced call for bob"
    assert {row["user_id"] for row in rows} == {"static|bob"}

    another = await http_client.usage(BOB, user_id="static|alice")
    assert another.status_code == 403


async def test_an_ops_caller_changes_a_budget(http_client: APITestClient) -> None:
    response = await http_client.set_budget(ALICE, "static|bob", 5)
    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": "static|bob", "max_budget": 5.0, "duration": "30d"}


async def test_a_change_the_rule_refuses_is_403_with_its_reason(http_client: APITestClient) -> None:
    by_bob = await http_client.set_budget(BOB, "static|bob", 5)
    assert (by_bob.status_code, by_bob.json()["detail"]) == (403, "Only the ops group may change budgets")

    over_the_ceiling = await http_client.set_budget(ALICE, "static|bob", 50)
    assert (over_the_ceiling.status_code, over_the_ceiling.json()["detail"]) == (
        403,
        "Budgets above 10 need a finance approval",
    )


async def test_an_admin_creates_emmas_key_and_her_chats_use_it(http_client: APITestClient) -> None:
    """Emma is not in config.yaml: she is one of the support app's own users. The admin creates her key with a budget
    change; Agent Kernel creates it at the gateway and saves it in its key store. When Emma comes to chat, through
    the app (`X-On-Behalf-Of: emma`), her run uses that saved key, and her usage is read back."""
    assert await gateway_user(EMMA_ID) is None

    # Only the admin creates keys: the app may act for its users, not set their budgets.
    by_the_app = await http_client.set_budget(APP, EMMA_ID, 2)
    assert by_the_app.status_code == 403
    assert await gateway_user(EMMA_ID) is None

    # The admin creates Emma's key, with a budget. Agent Kernel keeps the key; neither the admin nor Emma sees it.
    response = await http_client.set_budget(ALICE, EMMA_ID, 2)
    assert response.status_code == 200, response.text
    assert await gateway_user(EMMA_ID) == {"keys": [key_alias(EMMA_ID)], "max_budget": 2.0}

    # Emma comes to chat.
    session_id = str(uuid.uuid4())
    chat = await http_client.chat(APP, session_id=session_id, on_behalf_of="emma")
    assert chat.status_code == 200, chat.text
    assert chat.json()["result"] == "pong"

    async def emmas_priced_rows() -> list[dict]:
        report = (await http_client.usage(APP, on_behalf_of="emma", session_id=session_id)).json()
        return [row for row in report["rows"] if row["cost"] is not None and float(row["cost"]) > 0]

    rows = await _eventually(emmas_priced_rows)
    assert rows, "the gateway recorded no priced call for emma"
    assert {(row["user_id"], row["session_id"]) for row in rows} == {(EMMA_ID, session_id)}
    # Still the one key the admin created: her chat ran on the saved key, and no other was made.
    assert (await gateway_user(EMMA_ID))["keys"] == [key_alias(EMMA_ID)]


async def test_only_an_app_may_act_for_an_end_user(http_client: APITestClient) -> None:
    response = await http_client.chat(BOB, on_behalf_of="emma")
    assert response.status_code == 401


async def test_an_exhausted_budget_reaches_the_caller_with_the_gateways_error(http_client: APITestClient) -> None:
    assert (await http_client.set_budget(ALICE, "static|carol", 0.000001)).status_code == 200

    async def refused() -> httpx.Response | None:
        # The proxy serves the call that crosses the budget and refuses the next one, once the spend is written.
        response = await http_client.chat(CAROL)
        return response if response.status_code != 200 else None

    response = await _eventually(refused)
    assert response is not None, "carol was never refused"
    # The chat route answers every refusal as {"detail": {"error": ..., "session_id": ...}}, here with the proxy's
    # own status and message.
    assert response.status_code == REFUSAL_STATUS, response.text
    assert REFUSAL_TEXT in response.json()["detail"]["error"]
