import asyncio
import os
import shutil
import subprocess
import sys
import uuid

import httpx
import pytest
import pytest_asyncio
from agentkernel.test import Test


class APITestClient:
    def __init__(self, url):
        self.url = url
        self.session_id = str(uuid.uuid4())

    async def send(self, prompt):
        payload = {
            "prompt": prompt,
            "session_id": self.session_id,
            "agent": "support",
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{self.url}/api/v1/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data.get("result", "")


@pytest_asyncio.fixture(scope="session")
async def http_client():
    if shutil.which("docker") is None:
        pytest.skip("Docker is not installed or not in PATH")

    api_key = os.environ.get("OPENAI_API_KEY")
    test_port = 8000
    image = "yaalalabs/ak-openai-demo:latest"
    if not api_key:
        pytest.skip("OPENAI_API_KEY is not set; skipping integration test")

    cmd = [
        "docker",
        "run",
        "--rm",
        "-e",
        f"OPENAI_API_KEY={api_key}",
        "-p",
        f"{test_port}:8000",
        image,
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=sys.stdout,
        stderr=sys.stderr,
    )
    await asyncio.sleep(10)

    try:
        yield APITestClient(f"http://localhost:{test_port}")
    finally:
        proc.terminate()
        proc.wait()


@pytest.mark.asyncio
async def test_support_agent(http_client):
    prompt = "I am Andy Dufresne. I did some deposits."
    response = await http_client.send(prompt)
    Test.compare(
        response,
        ["Hello Andy! I see you made a deposit of $250."],
        user_input=prompt,
        threshold=0.1,
        criteria=(
            "The reply must greet Andy and mention the $250 deposit. "
            "Any wording of the deposit or follow-up question about it is acceptable and must not be penalized."
        ),
    )

    prompt = "I was extremely happy"
    response = await http_client.send(prompt)
    Test.compare(
        response,
        ["That's great to hear, Andy! What did you like most about your deposit?"],
        user_input=prompt,  # the judge needs the turn it is grading: alone, the reply's "Andy" looks unprompted
        criteria=(
            "The input does not name the customer or the banking activity; only the earlier turn did. "
            "The reply passes when it carries on that conversation: it refers to Andy or to the deposit. "
            "Its exact wording, a thank-you and any follow-up question are all fine and must not be penalized."
        ),
    )
