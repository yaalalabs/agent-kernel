import asyncio
import logging
import os
import subprocess
import sys

import pytest
import pytest_asyncio
from agentkernel.test import Test

from client import MCPHttpClient

log = logging.getLogger("ak.awscontainerized.mcptest")


@pytest_asyncio.fixture(scope="session")
async def mcp_client():
    proc = subprocess.Popen(
        ["python3", "server.py"],
        stdout=sys.stdout,
        stderr=sys.stderr,
    )
    await asyncio.sleep(10)
    test_endpoint = os.getenv("AK_TEST_ENDPOINT")
    log.info(f"Test endpoint: {test_endpoint}")

    if test_endpoint and "/api/v1/chat" in test_endpoint:
        mcp_endpoint = test_endpoint.replace("/api/v1/chat", "/api/v1/mcp")
    else:
        mcp_endpoint = test_endpoint
    log.info(f"MCP endpoint: {mcp_endpoint}")
    client = MCPHttpClient(server_url=mcp_endpoint)
    await client.init()
    try:
        yield client
    finally:
        proc.terminate()
        proc.wait()


@pytest.mark.asyncio
async def test_call_api(mcp_client: MCPHttpClient):
    prompt = "Who won the 1996 cricket world cup?, answer with only the country name"
    response = await mcp_client.send(prompt)
    Test.compare(response, ["Sri Lanka"], user_input=prompt)

    prompt = "Who captained that team? Answer with only the captain's name."
    response = await mcp_client.send(prompt)
    Test.compare(response, ["Arjuna Ranatunga"], user_input=prompt)

    prompt = "What protocols are supported by Agent Kernel?"
    response = await mcp_client.send(prompt, tool="agent_kernel_knowledge")
    Test.compare(response, ["Agent Kernel supports both MCP and A2A"], user_input=prompt)
