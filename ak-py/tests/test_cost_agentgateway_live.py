"""``LLMGatewayContract`` against a REAL Agentgateway (#954, plan.md 5.3).

``test_cost_gateway_agentgateway.py`` runs the same contract over a fake of the admin API. This one checks the fake
against the real thing: runtime keys in hybrid storage, a re-sent key converged on one record, revoking one key value, a
budget refusal as the SDK raises it, and usage paging over ``/api/logs/search``.

Skipped unless the env vars point at a running gateway, so the normal unit run is unaffected. The example's stack has the
priced ``ak-mock`` model these tests call, so no provider key is needed:

    docker compose -f examples/api/cost-agentgateway/docker-compose.yaml up -d --wait
    AK_TEST_AGENTGATEWAY_URL=http://localhost:4000 AK_TEST_AGENTGATEWAY_ADMIN_URL=http://localhost:15000 \\
        uv run pytest tests/test_cost_agentgateway_live.py

Every user is unique to the run (``contract|<uuid>``), and its keys are revoked afterwards.
"""

import os
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

litellm = pytest.importorskip("litellm")

from agentkernel.core.config import _CostGatewayConfig  # noqa: E402
from agentkernel.cost.gateway.agentgateway import AgentgatewayGateway  # noqa: E402
from agentkernel.cost.model import Budget, UsageQuery  # noqa: E402
from agentkernel.cost.testing import LLMGatewayContract  # noqa: E402

URL = os.getenv("AK_TEST_AGENTGATEWAY_URL")
ADMIN_URL = os.getenv("AK_TEST_AGENTGATEWAY_ADMIN_URL")
MODEL = "ak-mock"  # a priced fixed reply (examples/api/cost-agentgateway/agentgateway.yaml)

pytestmark = pytest.mark.skipif(
    not (URL and ADMIN_URL), reason="AK_TEST_AGENTGATEWAY_URL / AK_TEST_AGENTGATEWAY_ADMIN_URL not set: needs a running gateway"
)


def _gateway(admin_url: str | None = None) -> AgentgatewayGateway:
    return AgentgatewayGateway(_CostGatewayConfig(type="agentgateway", base_url=URL, admin_url=admin_url or ADMIN_URL))


def _user() -> tuple[str, str]:
    """A user id unique to the run, and a key value of its own."""
    return f"contract|{uuid.uuid4().hex}", f"sk-ak-contract-{uuid.uuid4().hex}"


def _call(gateway: AgentgatewayGateway, key: str) -> None:
    """One model call on ``key``, as Agent Kernel sends it: the gateway's route and API base."""
    model, api_base = gateway.route(MODEL)
    litellm.completion(model=model, api_base=api_base, api_key=key, messages=[{"role": "user", "content": "hi"}], num_retries=0)


def _raw_call(gateway: AgentgatewayGateway, key: str) -> httpx.Response:
    """The same call without the SDK: the gateway's own status and body."""
    _, api_base = gateway.route(MODEL)
    body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]}
    return httpx.post(f"{api_base.rstrip('/')}/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"}, timeout=30.0)


class TestAgentgatewayContractLive(LLMGatewayContract):
    @pytest.fixture
    def gateway(self) -> Iterator[AgentgatewayGateway]:
        gateway = _gateway()
        yield gateway
        gateway.close()

    @pytest.fixture
    def refusal(self, gateway: AgentgatewayGateway) -> Iterator[tuple[BaseException, int, str]]:
        user_id, key = _user()
        gateway.create_user_key(user_id, Budget(max_budget=0.000001, duration="720h"), key)
        try:
            # The gateway serves the call that crosses the budget and refuses the next, once the spend is counted.
            deadline = time.monotonic() + 60
            while (raw := _raw_call(gateway, key)).status_code == 200:
                assert time.monotonic() < deadline, "the gateway never refused the call"
                time.sleep(1.0)
            with pytest.raises(Exception) as raised:
                _call(gateway, key)
            yield raised.value, raw.status_code, raw.json()["error"]["message"]
        finally:
            gateway.revoke_user_key(user_id)

    @pytest.fixture
    def usage_query(self, gateway: AgentgatewayGateway) -> Iterator[UsageQuery]:
        user_id, key = _user()
        start = datetime.now(UTC) - timedelta(minutes=5)
        gateway.create_user_key(user_id, None, key)
        try:
            for _ in range(3):
                _call(gateway, key)
            query = UsageQuery(user_id=user_id, start=start, end=datetime.now(UTC) + timedelta(minutes=10), limit=1)
            # The request log is written a moment after each call.
            deadline = time.monotonic() + 60
            while gateway.fetch_usage(query).next_cursor is None:
                assert time.monotonic() < deadline, "the gateway logged fewer than two calls"
                time.sleep(1.0)
            yield query
        finally:
            gateway.revoke_user_key(user_id)

    @pytest.fixture
    def failing_gateway(self) -> Iterator[AgentgatewayGateway]:
        # An admin port nothing listens on: every usage read fails.
        gateway = _gateway(admin_url="http://127.0.0.1:9")
        yield gateway
        gateway.close()

    def live_keys(self, gateway: AgentgatewayGateway, user_id: str) -> int:
        response = httpx.get(f"{ADMIN_URL}/api/config/resources/llm.apiKey", timeout=10.0)
        response.raise_for_status()
        return sum(1 for record in response.json()["resources"] if record["value"]["metadata"].get("user") == user_id)
