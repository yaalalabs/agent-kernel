import pytest
import pytest_asyncio
from agentkernel.test import Test

pytestmark = pytest.mark.asyncio(loop_scope="session")  # uses a single session for all tests


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def test_client():
    test = Test("demo.py")
    await test.start()
    try:
        yield test
    finally:
        await test.stop()


@pytest.mark.order(1)
async def test_sandbox_executes_code_in_micro_vm(test_client):
    await test_client.send("Run Python code in the sandbox to compute 6 * 7. Reply with only the number.")
    await test_client.expect(["42"])


@pytest.mark.order(2)
async def test_workspace_persists_across_turns(test_client):
    await test_client.send("Write a file named notes.txt in the sandbox containing exactly this text: hello sandbox")
    await test_client.send("Read notes.txt from the sandbox and reply with only its contents.")
    await test_client.expect(["hello sandbox"])


@pytest.mark.order(3)
async def test_package_install_in_micro_vm(test_client):
    # install_packages is a pip install exec'd in the machine; the package is tiny and the
    # converted value is exact, so the assertion stays deterministic.
    await test_client.send(
        "Install the 'roman' package in the sandbox, then use it to convert 42 to a Roman numeral. "
        "Reply with only the numeral."
    )
    await test_client.expect(["XLII"])


@pytest.mark.order(4)
async def test_offline_profile_blocks_network(test_client):
    # The offline profile's network_egress: deny becomes the egress allowlist `none`, so the
    # request genuinely fails inside the machine. Starting a FRESH session on the offline profile
    # forces a real offline machine to be provisioned, so this exercises the enforced network
    # block, not the manager's profile-binding guard. The sentinel keeps the assertion deterministic.
    await test_client.send(
        "Start a new sandbox session named 'net-check' on the offline profile. In that session, "
        "run Python code that fetches https://example.com with a 5 second timeout and prints the "
        "HTTP status code. If the request fails for any reason, reply with only the single word: OFFLINE"
    )
    await test_client.expect(["OFFLINE"])


@pytest.mark.order(5)
async def test_pinned_profile_blocks_unlisted_hosts(test_client):
    # The pinned profile admits only the PyPI hosts: pypi.org answers, while example.com is not on
    # the machine's egress allowlist, so that request fails. Asking for both tells an allowlist
    # apart from a machine with no network at all. The sentinels keep the assertion deterministic.
    await test_client.send(
        "Start a new sandbox session named 'pin-check' on the pinned profile. In that session, "
        "run Python code that fetches https://pypi.org/simple/requests/ and then https://example.com, each "
        "with a 5 second timeout, and prints one word per request: OK if it returned an HTTP status, "
        "BLOCKED if it failed for any reason. Reply with only the two words, separated by a space."
    )
    await test_client.expect(["OK BLOCKED"])
