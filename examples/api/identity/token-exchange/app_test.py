"""End-to-end tests of token exchange: a tool calls a downstream API with a token Keycloak exchanged for it.

The suite starts the Keycloak and the Redis of docker-compose.yaml (Keycloak imports keycloak/realm.json), then
the orders API (orders_api.py) and app.py, and calls the app with tokens taken from the realm's token endpoint.
The oidc provider validates each token, the credential store is Redis, and Keycloak makes each exchange by its
own rules: nothing is mocked. What the store holds is watched as `redis-cli monitor` shows it, from every
command Redis receives during a run.

Skipped when docker is not available. A Keycloak and a Redis already answering on localhost:8180 and
localhost:6379 are used as they are and left running.
"""

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import redis

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests

HERE = Path(__file__).parent
URL = "http://localhost:8000"
ORDERS_API = "http://localhost:8090"
KEYCLOAK = "http://localhost:8180"
REALM = f"{KEYCLOAK}/realms/ak"  # the `issuer` of config.yaml
REDIS_URL = "redis://localhost:6379"

ASK = "Call the list_orders tool and repeat its answer exactly."

# The secrets config.yaml names. AK_AGENT_SECRET is ak-agent's secret in keycloak/realm.json, a development value;
# the key credentials are encrypted with is a new one for each run of the suite.
SECRETS = {
    "AK_AGENT_SECRET": "ak-agent-secret",
    "AK_CREDENTIAL_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
}

# How the store names what it keeps under ak:cred: a run's credential under a random reference, and a token an
# exchanger issued under a digest of whom and what it was issued for.
RUN_CREDENTIAL = re.compile(r"ak:cred:[0-9a-f]{32}")
ISSUED_TOKEN = re.compile(r"ak:cred:cred:issued:[0-9a-f]{64}")


def _realm_answers() -> bool:
    try:
        return httpx.get(f"{REALM}/.well-known/openid-configuration", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False


def _redis_answers() -> bool:
    try:
        return bool(redis.Redis.from_url(REDIS_URL, socket_connect_timeout=2).ping())
    except redis.RedisError:
        return False


@pytest.fixture(scope="session")
def services():
    """The realm of keycloak/realm.json on localhost:8180, and Redis on localhost:6379."""
    if _realm_answers() and _redis_answers():
        yield  # already running (started by hand, or by a CI service): use them and leave them running
        return
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed or not in PATH")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("the docker daemon is not running")

    subprocess.run(["docker", "compose", "up", "--detach"], cwd=HERE, check=True)
    try:
        deadline = time.monotonic() + 180
        while not (_realm_answers() and _redis_answers()):
            if time.monotonic() > deadline:
                raise TimeoutError(
                    "Keycloak or Redis did not answer in time; their logs are printed before the containers are removed"
                )
            time.sleep(2)
        yield
    finally:
        # The containers' own log, before `down` removes it: why one would not start, or refused what it was sent.
        subprocess.run(["docker", "compose", "logs", "--no-color"], cwd=HERE, check=False)
        subprocess.run(["docker", "compose", "down", "--volumes"], cwd=HERE, check=False)


def sign_in(username, password, client_id="ak-api"):
    """An access token from the realm's token endpoint, as the user (the password grant)."""
    response = httpx.post(
        f"{REALM}/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": client_id, "username": username, "password": password},
        timeout=30.0,
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def audiences(token):
    """The token's `aud` claim as a list, read without verifying the token: for the tests' expectations only."""
    payload = token.split(".")[1]
    audience = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("aud", [])
    return [audience] if isinstance(audience, str) else audience


class StoreWatch:
    """The commands Redis receives on keys under ak:cred: while the block runs, as `redis-cli monitor` prints them.

    Each command is a list of its arguments as Redis prints them (a value that is not text escaped, `\\x8f`): the
    command, the key, and the rest.
    """

    _ARGUMENT = re.compile(r'"((?:[^"\\]|\\.)*)"')  # one quoted argument of a MONITOR line

    def __init__(self):
        self._client = redis.Redis.from_url(REDIS_URL)
        self._end = f"store-watch-end-{uuid.uuid4().hex}"
        self.commands = []

    def __enter__(self):
        self._monitor = self._client.monitor().__enter__()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        return self

    def __exit__(self, *exc):
        self._client.echo(self._end)  # Redis runs commands in order: everything before it has been seen
        self._reader.join(timeout=10)
        self._monitor.__exit__(*exc)

    def _read(self):
        while True:
            line = self._monitor.connection.read_response()
            arguments = self._ARGUMENT.findall(line.decode() if isinstance(line, bytes) else line)
            if arguments and arguments[0].upper() == "ECHO" and arguments[1:] == [self._end]:
                return
            if len(arguments) > 1 and arguments[1].startswith("ak:cred:"):
                self.commands.append([arguments[0].upper(), *arguments[1:]])

    def written(self, pattern):
        """The SET commands on keys the pattern matches: [SET, key, value, PX, milliseconds]."""
        return [command for command in self.commands if command[0] == "SET" and pattern.fullmatch(command[1])]

    def done_on(self, key):
        """The commands, in order, that were run on one key."""
        return [command[0] for command in self.commands if command[1] == key]


class APITestClient:
    def __init__(self, url):
        self.url = url

    async def ask(self, token=None):
        """The agent's answer to a question that makes it call list_orders, for the caller the token names."""
        payload = {"prompt": ASK, "session_id": str(uuid.uuid4()), "agent": "orders"}
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(f"{self.url}/api/v1/chat", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        answer = response.json()["result"]
        print(f"\n[orders] {answer}", flush=True)  # visible with pytest -s
        return answer


async def _wait_until_serving(url, proc, name, timeout=60.0):
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while asyncio.get_running_loop().time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"{name} exited with code {proc.returncode} before it served a request")
            try:
                if (await client.get(f"{url}/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    raise TimeoutError(f"{name} did not start serving in time")


async def _serve(script, url, env):
    proc = subprocess.Popen([sys.executable, script], cwd=HERE, stdout=sys.stdout, stderr=sys.stderr, env=env)
    try:
        await _wait_until_serving(url, proc, script)
    except BaseException:
        _stop(proc)
        raise
    return proc


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()  # bounded wait + kill fallback so a hung server can't hang the session
        proc.wait()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def orders_api(services):
    proc = await _serve("orders_api.py", ORDERS_API, {**os.environ})
    yield ORDERS_API
    _stop(proc)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def app(orders_api):
    proc = await _serve("app.py", URL, {**os.environ, **SECRETS})
    yield APITestClient(URL)
    _stop(proc)


async def test_the_tool_reaches_the_orders_api_with_a_token_exchanged_for_it(app):
    answer = await app.ask(sign_in("alice", "alice-password"))

    # The orders API accepted the token: it names alice, and Keycloak issued it to the agent's client.
    for fact in ("orders=ORD-1001,ORD-1002", "customer=alice", "requested-by=ak-agent"):
        assert fact in answer, answer


async def test_the_orders_api_refuses_the_token_the_user_signed_in_with(orders_api):
    # So what reached it in the test above was not alice's own token.
    token = sign_in("alice", "alice-password")
    assert "ak-api" in audiences(token) and "orders-api" not in audiences(token)

    response = httpx.get(f"{orders_api}/orders", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "token refused: InvalidAudienceError"


async def test_the_callers_token_is_kept_encrypted_for_the_run_and_deleted_when_it_ends(app):
    token = sign_in("bob", "bob-password")

    with StoreWatch() as store:
        answer = await app.ask(token)

    assert "customer=bob" in answer, answer
    [[_, reference, value, px, milliseconds]] = store.written(RUN_CREDENTIAL)
    # Encrypted: neither the token nor any part of a token (each part of a JWT starts eyJ) is what Redis holds.
    assert token[:24] not in value and "eyJ" not in value
    # Kept no longer than inbound_ttl (300 seconds by default), and only while the run lasted: written when the
    # request was authenticated, read when the tool asked for a token, and deleted when the run ended. The route
    # deletes it again as it answers, which finds nothing; nothing writes it back.
    assert px.upper() == "PX" and 0 < int(milliseconds) <= 300_000
    # One write first; a read each time the tool asked for a token (once, unless the model called it again); then
    # only deletes.
    done = store.done_on(reference)
    assert "DEL" in done, done
    first_delete = done.index("DEL")
    assert done[0] == "SET" and done[1:first_delete] and set(done[1:first_delete]) == {"GET"}, done
    assert set(done[first_delete:]) == {"DEL"}, done
    assert not redis.Redis.from_url(REDIS_URL).exists(reference)


async def test_the_exchanged_token_is_kept_encrypted_until_it_expires_and_served_again(app):
    token = sign_in("alice", "alice-password")  # a sign-in of its own, so no earlier exchange is cached for it

    with StoreWatch() as first:
        await app.ask(token)

    [[_, key, value, _, milliseconds]] = first.written(ISSUED_TOKEN)
    assert "eyJ" not in value and "access_token" not in value
    # Kept as long as the token lives (accessTokenLifespan in keycloak/realm.json, 300 seconds), after the run.
    assert 0 < int(milliseconds) <= 300_000
    assert 0 < redis.Redis.from_url(REDIS_URL).pttl(key) <= 300_000

    with StoreWatch() as second:
        answer = await app.ask(token)

    # A second run with the same token is served the cached one: read (once per tool call), and no new token written.
    assert "customer=alice" in answer, answer
    assert second.done_on(key) and set(second.done_on(key)) == {"GET"}, second.done_on(key)
    assert second.written(ISSUED_TOKEN) == []


async def test_keycloak_refuses_to_exchange_a_token_that_does_not_name_the_agent(app):
    # Signed in through ak-console, alice's token names the API (so the app accepts it) but not ak-agent, and
    # Keycloak exchanges a token only for a client its audience names. The tool gets the refusal's error code.
    token = sign_in("alice", "alice-password", client_id="ak-console")
    assert "ak-api" in audiences(token) and "ak-agent" not in audiences(token)

    answer = await app.ask(token)

    # The model words the rest of the answer as it likes; the error code is what the tool reported.
    assert "access_denied" in answer, answer


async def test_an_anonymous_run_has_no_credential_and_the_tool_reports_it(app):
    # A request without a token runs as the anonymous principal: nothing is kept, so there is nothing to exchange.
    answer = await app.ask()

    assert "no inbound credential" in answer, answer
