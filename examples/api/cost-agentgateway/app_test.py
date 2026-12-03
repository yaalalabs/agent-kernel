"""End-to-end test of cost management against a real Agentgateway.

The gateway and its Postgres come from docker-compose.yaml; app.py is started the way you would start
it by hand. bob makes one call and reads it back from /api/v1/usage; alice, whose budget is tiny, is
refused once one call has taken her over it.

Skipped when Docker or an OpenAI key is unavailable.
"""

import asyncio
import os
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

HERE = Path(__file__).parent
API_URL = "http://localhost:8000"
# Agentgateway's readiness probe; the image has no shell, so compose cannot health-check it.
GATEWAY_READY_URL = "http://localhost:15021/healthz/ready"
# The credential values of the two principals in config.yaml, and the read-only role init.sql creates.
# app.py is started with these exact values below.
ALICE_TOKEN = "alice-token"
BOB_TOKEN = "bob-token"
DATABASE_URL = "postgresql://ak_reader:ak_reader@localhost:5433/agentgateway"
GATEWAY_KEY = "not-checked"  # this example's gateway authenticates no client

# Agentgateway has no per-user budgets, so alice's refusal is always Agent Kernel's own, as a normal reply
# (the default message, as config.yaml sets none).
AK_REFUSAL = "Your usage budget for this period has been reached."
UNVERIFIED = "Your usage budget could not be verified. Please try again later."


class APITestClient:
    def __init__(self, url: str) -> None:
        self.url = url

    async def chat(self, prompt: str, token: str | None) -> httpx.Response:
        payload = {"prompt": prompt, "session_id": str(uuid.uuid4()), "agent": "assistant"}
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.post(f"{self.url}/api/v1/chat", json=payload, headers=self._headers(token))

    async def usage(self, token: str | None) -> httpx.Response:
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await client.get(f"{self.url}/api/v1/usage", headers=self._headers(token))

    @staticmethod
    def _headers(token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"} if token is not None else {}


def _compose(*args: str) -> None:
    subprocess.run(["docker", "compose", "-f", str(HERE / "docker-compose.yaml"), *args], check=True)


def _wait_for(url: str, what: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=2.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise TimeoutError(f"{what} never became ready")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def http_client() -> AsyncIterator[APITestClient]:
    if shutil.which("docker") is None:
        pytest.skip("Docker is not installed or not in PATH")
    if not os.environ.get("OPENAI_API_KEY"):
        pytest.skip("OPENAI_API_KEY is not set; skipping integration test")

    proc = None
    try:
        # Inside the try, so a stack that only partly started is still taken down.
        _compose("up", "-d", "--wait")
        # The app checks the gateway's request-log schema at startup, which the gateway creates before it is ready.
        _wait_for(GATEWAY_READY_URL, "agentgateway")
        proc = subprocess.Popen(
            [sys.executable, "app.py"],
            cwd=HERE,
            stdout=sys.stdout,
            stderr=sys.stderr,
            env={
                **os.environ,
                "ALICE_TOKEN": ALICE_TOKEN,
                "BOB_TOKEN": BOB_TOKEN,
                "AGW_DB_URL": DATABASE_URL,
                "COST_GATEWAY_API_KEY": GATEWAY_KEY,
            },
        )
        _wait_for(f"{API_URL}/health", "the app")
        yield APITestClient(API_URL)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=30)  # uvicorn waits for open requests; do not let one hold the stack up
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        _compose("down", "-v")


async def test_usage_requires_a_credential(http_client: APITestClient) -> None:
    resp = await http_client.usage(token=None)
    assert resp.status_code == 401


async def test_a_call_shows_up_in_the_callers_usage(http_client: APITestClient) -> None:
    resp = await http_client.chat("What is the capital of France?", token=BOB_TOKEN)
    assert resp.status_code == 200
    reply = resp.json()["result"]
    assert "paris" in reply.lower(), f"unexpected reply: {reply!r}"

    deadline = time.monotonic() + 30  # the gateway writes its request log asynchronously
    while True:
        resp = await http_client.usage(token=BOB_TOKEN)
        assert resp.status_code == 200, resp.text
        report = resp.json()
        if sum(agent["requests"] for agent in report["agents"]) >= 1:
            break
        assert time.monotonic() < deadline, f"the call never showed up in the usage report: {report}"
        await asyncio.sleep(1)

    assert report["user_id"] == "bob"
    assert [agent["agent_id"] for agent in report["agents"]] == ["assistant"]
    assert float(report["total_cost"]) > 0
    assert report["total_input_tokens"] > 0 and report["total_output_tokens"] > 0


async def test_a_tiny_budget_is_exceeded(http_client: APITestClient) -> None:
    # Her spend starts at 0, under the limit: the first call must go through, or a check that refuses
    # everyone would pass this test.
    resp = await http_client.chat("Say hello.", token=ALICE_TOKEN)
    assert resp.status_code == 200, resp.text
    first = resp.json()["result"]
    assert first not in (AK_REFUSAL, UNVERIFIED), f"alice's first call was refused: {first!r}"

    deadline = time.monotonic() + 60
    reply = None
    while time.monotonic() < deadline:
        resp = await http_client.chat("Say hello.", token=ALICE_TOKEN)
        assert resp.status_code == 200, resp.text
        reply = resp.json()["result"]
        assert reply != UNVERIFIED, "the budget check could not read alice's spend from the gateway's database"
        if reply == AK_REFUSAL:
            return
        await asyncio.sleep(2)  # each attempt is a billed call: give the gateway's log time to land
    pytest.fail(f"alice was never refused; last reply: {reply!r}")
