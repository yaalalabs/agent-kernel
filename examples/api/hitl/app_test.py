import asyncio
import os
import subprocess
import sys
import time
import uuid

import httpx
import pytest
import pytest_asyncio
from agentkernel.test import Test

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests


class APITestClient:
    """Drives the three-step human-in-the-loop exchange: ask, approve or deny, read the answer."""

    def __init__(self, url):
        self.url = url
        self.session_id = str(uuid.uuid4())

    async def _post(self, payload):
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{self.url}/api/v1/chat", json=payload)
            # A pause answers 202, not 200 — the run has not finished, so this is not an error.
            assert resp.status_code in (200, 202), f"{resp.status_code}: {resp.text}"
            return resp.json()

    async def ask(self, prompt, agent="support"):
        """Send a prompt. Returns the whole body, so the caller can branch on `status`."""
        return await self._post({"prompt": prompt, "session_id": self.session_id, "agent": agent})

    async def decide(self, interruption_id, status, message=None):
        """Answer one pending interruption. No prompt: this turn is the decision, not a new question."""
        decision = {"id": interruption_id, "status": status}
        if message:
            decision["message"] = message
        return await self._post(
            {"session_id": self.session_id, "agent": "support", "resume": {"decisions": [decision]}}
        )

    async def answer(self, *answers, agent="planner"):
        """Answer one or more questions in a single resume, as (interruption_id, value) pairs."""
        return await self._post(
            {
                "session_id": self.session_id,
                "agent": agent,
                "resume": {
                    "decisions": [{"id": interruption_id, "payload": value} for interruption_id, value in answers]
                },
            }
        )


HOST, PORT = "localhost", 8000
STARTUP_TIMEOUT = 90


async def _wait_until_serving(proc):
    """Block until the app accepts a connection, or explain why it never will.

    Uvicorn binds the port only after application startup has finished, so a successful connection
    means the app is ready to answer — there is nothing further to poll for.

    :param proc: The running `app.py` process, watched so a startup crash is reported as itself.
    :raises RuntimeError: If the process exits first, or nothing is serving within the timeout.
    """
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"app.py exited with code {proc.returncode} before it began serving")
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), timeout=1)
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(0.25)
            continue
        writer.close()
        await writer.wait_closed()
        return
    raise RuntimeError(f"app.py did not serve {HOST}:{PORT} within {STARTUP_TIMEOUT}s")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def app_server():
    """Run the demo app for the whole session, starting the tests only once it is serving.

    Startup is not a fixed cost: this example imports both framework adapters plus AG-UI, and a cold
    CI runner spends several times longer on those imports than a warm laptop does. A sleep long
    enough locally is therefore short enough in CI for the first requests to be refused outright,
    which is why the wait polls rather than guesses.
    """
    # The identity block in config.yaml names the DEMO_TOKEN credential; the static provider must
    # resolve it at startup even though these tests use the REST route without a token.
    env = {**os.environ, "DEMO_TOKEN": "demo-token"}
    proc = subprocess.Popen([sys.executable, "app.py"], stdout=sys.stdout, stderr=sys.stderr, env=env)
    try:
        await _wait_until_serving(proc)
        yield f"http://{HOST}:{PORT}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.fixture
def http_client(app_server):
    """Give each test a session of its own, against the one shared app process.

    Two of these tests assert that a run pauses and then deliberately leave that pause unanswered —
    that is the whole assertion. On a shared session the record, and the turn that asked for it,
    stay in the conversation: the next resume continues the earlier unfinished request instead of
    the one being approved, and pauses all over again. Whether the model does that varies per run,
    which is how this passed locally and failed in CI. A session per test removes the question.
    """
    return APITestClient(app_server)


@pytest.mark.asyncio
@pytest.mark.order(1)
async def test_the_gated_tool_pauses_instead_of_running(http_client):
    """The agent stops before `issue_refund` and reports what it wants to do."""
    body = await http_client.ask("Please refund order ORD-1001.")

    assert body["status"] == "PAUSED", body
    assert body["agent"] == "support"
    assert body["run_id"]

    interruption = body["interruptions"][0]
    assert interruption["kind"] == "tool_call"
    assert interruption["tool_name"] == "issue_refund"
    # The arguments are what a human needs in order to judge the call.
    assert "ORD-1001" in (interruption["arguments"] or "")


@pytest.mark.asyncio
@pytest.mark.order(2)
async def test_approving_it_runs_the_tool(http_client):
    """The second turn carries only the decision, and the refund actually happens."""
    prompt = "Please refund order ORD-1002."
    paused = await http_client.ask(prompt)
    interruption_id = paused["interruptions"][0]["id"]

    body = await http_client.decide(interruption_id, "approved")

    assert body.get("status") != "PAUSED", body
    Test.compare(body["result"], ["the refund of $980.00 for ORD-1002 was issued"], threshold=0.3, user_input=prompt)


@pytest.mark.asyncio
@pytest.mark.order(3)
async def test_denying_it_does_not_run_the_tool(http_client):
    """A denial must not come back as a success: the human's reason reaches the model."""
    prompt = "Please refund order ORD-1001."
    paused = await http_client.ask(prompt)
    interruption_id = paused["interruptions"][0]["id"]

    body = await http_client.decide(interruption_id, "denied", message="Outside the 30-day refund window.")

    assert body.get("status") != "PAUSED", body
    Test.compare(
        body["result"],
        ["the refund was not issued because it is outside the refund window"],
        threshold=0.3,
        user_input=prompt,
    )


@pytest.mark.asyncio
@pytest.mark.order(4)
async def test_an_ungated_tool_still_answers_in_one_turn(http_client):
    """`lookup_order` needs no approval, so nothing pauses."""
    prompt = "How much is order ORD-1001 refundable for?"
    body = await http_client.ask(prompt)

    assert body.get("status") != "PAUSED", body
    Test.compare(body["result"], ["ORD-1001 is refundable for $42.50"], threshold=0.3, user_input=prompt)


# --- LangGraph: the questions OpenAI cannot ask ------------------------------------------------
#
# The OpenAI SDK records an approval as a boolean, so a gated tool can only be approved or denied.
# Asking someone to *choose* or to *type* needs a framework whose pause carries a value back.


@pytest.mark.asyncio
@pytest.mark.order(5)
async def test_both_questions_arrive_in_one_pause(http_client):
    """Two nodes interrupting in the same superstep, so the human is asked once, not twice."""
    body = await http_client.ask("Plan the refund for ORD-1001.", agent="planner")

    assert body["status"] == "PAUSED", body
    # `input_required`, not `tool_call`: the agent wants a value, not permission.
    assert [i["kind"] for i in body["interruptions"]] == ["input_required", "input_required"]

    choice = next(i for i in body["interruptions"] if "options" in i["payload"])
    free_text = next(i for i in body["interruptions"] if "options" not in i["payload"])
    assert choice["payload"]["options"] == ["Original card", "Store credit", "Bank transfer"]
    assert "tell the customer" in free_text["payload"]["question"]


@pytest.mark.asyncio
@pytest.mark.order(6)
async def test_answering_only_one_question_re_asks_the_other(http_client):
    """LangGraph drops an unanswered question and asks it again — a fresh pause, the same id."""
    paused = await http_client.ask("Plan the refund for ORD-1002.", agent="planner")
    choice = next(i for i in paused["interruptions"] if "options" in i["payload"])
    free_text = next(i for i in paused["interruptions"] if "options" not in i["payload"])

    body = await http_client.answer((choice["id"], "Store credit"))

    assert body["status"] == "PAUSED", body
    assert len(body["interruptions"]) == 1
    assert "tell the customer" in body["interruptions"][0]["payload"]["question"]
    assert body["interruptions"][0]["id"] == free_text["id"]


@pytest.mark.asyncio
@pytest.mark.order(7)
async def test_both_answers_reach_the_model(http_client):
    """Both questions answered in one resume, and both land in the confirmation the model writes."""
    prompt = "Plan the refund for ORD-1001."
    paused = await http_client.ask(prompt, agent="planner")
    choice = next(i for i in paused["interruptions"] if "options" in i["payload"])
    free_text = next(i for i in paused["interruptions"] if "options" not in i["payload"])

    body = await http_client.answer((choice["id"], "Bank transfer"), (free_text["id"], "Apologise for the delay."))

    assert body.get("status") != "PAUSED", body
    Test.compare(
        body["result"],
        ["the refund will be returned by bank transfer, with an apology for the delay"],
        threshold=0.3,
        user_input=prompt,
    )
