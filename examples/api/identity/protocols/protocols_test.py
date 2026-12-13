"""End-to-end tests of one identity provider behind two protocols.

server.py is started as a user would start it. An MCP client and an A2A client then send the same
bearer token, and the agent's whoami tool reports the principal each call ran as. The tests also pin
what each protocol does with a caller that has no token, which is where the two differ.
"""

import asyncio
import os
import subprocess
import sys

import httpx
import pytest
import pytest_asyncio
from a2a.client.errors import AgentCardResolutionError

from client import A2AHttpClient, MCPHttpClient

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

BASE_URL = "http://127.0.0.1:8000"
MCP_URL = f"{BASE_URL}/mcp"
A2A_URL = f"{BASE_URL}/a2a/assistant"

# The credential value of the principal in config.yaml. The static provider resolves it through the
# environment, so server.py is started with this exact value below.
DEMO_TOKEN = "demo-token"

WHO = "Call the whoami tool and repeat its answer exactly."
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


async def _wait_until_serving(proc, timeout=90.0):
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"server.py exited with code {proc.returncode} before it served a request")
            try:
                if (await client.get(f"{BASE_URL}/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    raise TimeoutError("server.py did not start serving in time")


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def server():
    proc = subprocess.Popen(
        [sys.executable, "server.py"],
        stdout=sys.stdout,
        stderr=sys.stderr,
        env={**os.environ, "DEMO_TOKEN": DEMO_TOKEN},
    )
    try:
        await _wait_until_serving(proc)
        yield
    finally:
        proc.terminate()
        proc.wait()


async def test_an_mcp_tool_call_runs_as_the_caller():
    client = MCPHttpClient(MCP_URL, token=DEMO_TOKEN)
    assert await client.tools() == ["assistant"]  # the agent, served as an MCP tool

    answer = await client.send(WHO)
    print(f"\n[mcp] {answer}", flush=True)  # visible with pytest -s
    for fact in ("subject=demo-user", "provider=static", "namespace=static", "groups=ops"):
        assert fact in answer, answer


async def test_an_a2a_message_runs_as_the_caller():
    answer = await A2AHttpClient(A2A_URL, token=DEMO_TOKEN).send(WHO)
    print(f"\n[a2a] {answer}", flush=True)
    for fact in ("subject=demo-user", "provider=static", "namespace=static", "groups=ops"):
        assert fact in answer, answer


async def test_mcp_refuses_a_caller_without_a_token():
    # Once an identity block exists, MCP serves authenticated callers only.
    async with httpx.AsyncClient(follow_redirects=True) as client:
        response = await client.post(MCP_URL, json=INITIALIZE, headers=MCP_HEADERS)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")

    with pytest.raises(Exception):  # and an MCP client cannot open a session at all
        await MCPHttpClient(MCP_URL).tools()


async def test_a2a_runs_a_caller_without_a_token_as_the_anonymous_principal():
    # A2A, like REST chat, lets a caller in without a credential. The run then acts as nobody in
    # particular; an `authorization` block is what decides whether that caller may run the agent.
    answer = await A2AHttpClient(A2A_URL).send(WHO)
    print(f"\n[a2a, no token] {answer}", flush=True)
    assert "subject=anonymous" in answer and "provider=anonymous" in answer, answer


async def test_a_token_the_provider_refuses_is_a_401_on_both_protocols():
    refused = {"Authorization": "Bearer not-a-credential"}
    async with httpx.AsyncClient(follow_redirects=True) as client:
        mcp = await client.post(MCP_URL, json=INITIALIZE, headers={**MCP_HEADERS, **refused})
        a2a = await client.post(f"{A2A_URL}/message:send", json={}, headers={"A2A-Version": "1.0", **refused})
    assert mcp.status_code == 401
    assert a2a.status_code == 401

    # A present credential must validate on every route, the agent card included.
    with pytest.raises(AgentCardResolutionError) as error:
        await A2AHttpClient(A2A_URL, token="not-a-credential").card()
    assert error.value.status_code == 401


async def test_the_agent_card_tells_a_client_to_send_a_bearer_token():
    card = await A2AHttpClient(A2A_URL).card()

    assert len(card.security_schemes) == 1
    name, scheme = next(iter(card.security_schemes.items()))
    assert scheme.http_auth_security_scheme.scheme == "bearer"
    assert [list(requirement.schemes) for requirement in card.security_requirements] == [[name]]
