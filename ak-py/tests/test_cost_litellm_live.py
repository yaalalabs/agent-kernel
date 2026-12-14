"""``LLMGatewayContract`` against a REAL LiteLLM proxy (#954, plan.md 5.3).

``test_cost_gateway_litellm.py`` runs the same contract over a fake of the proxy's routes. This one checks the fake
against the real thing: users and custom keys, a re-sent key, revoking one key value, a budget refusal as the SDK raises
it, and usage paging over ``/spend/logs/v2``.

Skipped unless the env vars point at a running proxy, so the normal unit run is unaffected. The example's stack has the
priced ``ak-mock`` model these tests call, so no provider key is needed:

    docker compose -f examples/api/cost-litellm/docker-compose.yaml up -d --wait
    AK_TEST_LITELLM_URL=http://localhost:4000 AK_TEST_LITELLM_ADMIN_KEY=sk-ak-example \\
        uv run pytest tests/test_cost_litellm_live.py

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
from agentkernel.cost.gateway.litellm import LiteLLMGateway  # noqa: E402
from agentkernel.cost.model import Budget, UsageQuery  # noqa: E402
from agentkernel.cost.testing import LLMGatewayContract  # noqa: E402

URL = os.getenv("AK_TEST_LITELLM_URL")
ADMIN_KEY = os.getenv("AK_TEST_LITELLM_ADMIN_KEY")
MODEL = "ak-mock"  # a priced fixed reply (examples/api/cost-litellm/litellm_config.yaml)

pytestmark = pytest.mark.skipif(not (URL and ADMIN_KEY), reason="AK_TEST_LITELLM_URL / AK_TEST_LITELLM_ADMIN_KEY not set: needs a running proxy")


def _gateway(admin_key: str | None = None) -> LiteLLMGateway:
    return LiteLLMGateway(_CostGatewayConfig(type="litellm", base_url=URL, admin_key=admin_key or ADMIN_KEY))


def _user() -> tuple[str, str]:
    """A user id unique to the run, and a key value the proxy accepts (16 characters or more)."""
    return f"contract|{uuid.uuid4().hex}", f"sk-ak-contract-{uuid.uuid4().hex}"


def _call(gateway: LiteLLMGateway, key: str) -> None:
    """One model call on ``key``, as Agent Kernel sends it: the gateway's route and API base."""
    model, api_base = gateway.route(MODEL)
    litellm.completion(model=model, api_base=api_base, api_key=key, messages=[{"role": "user", "content": "hi"}], num_retries=0)


def _raw_call(gateway: LiteLLMGateway, key: str) -> httpx.Response:
    """The same call without the SDK: the proxy's own status and body."""
    _, api_base = gateway.route(MODEL)
    body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]}
    return httpx.post(f"{api_base.rstrip('/')}/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"}, timeout=30.0)


class TestLiteLLMContractLive(LLMGatewayContract):
    @pytest.fixture
    def gateway(self) -> Iterator[LiteLLMGateway]:
        gateway = _gateway()
        yield gateway
        gateway.close()

    @pytest.fixture
    def refusal(self, gateway: LiteLLMGateway) -> Iterator[tuple[BaseException, int, str]]:
        user_id, key = _user()
        gateway.create_user_key(user_id, Budget(max_budget=0.000001, duration="30d"), key)
        try:
            # The proxy serves the call that crosses the budget and refuses the next, once the spend is written.
            deadline = time.monotonic() + 60
            while (raw := _raw_call(gateway, key)).status_code == 200:
                assert time.monotonic() < deadline, "the proxy never refused the call"
                time.sleep(1.0)
            with pytest.raises(Exception) as raised:
                _call(gateway, key)
            yield raised.value, raw.status_code, raw.json()["error"]["message"]
        finally:
            gateway.revoke_user_key(user_id)

    @pytest.fixture
    def usage_query(self, gateway: LiteLLMGateway) -> Iterator[UsageQuery]:
        user_id, key = _user()
        start = datetime.now(UTC) - timedelta(minutes=5)
        gateway.create_user_key(user_id, None, key)
        try:
            for _ in range(3):
                _call(gateway, key)
            query = UsageQuery(user_id=user_id, start=start, end=datetime.now(UTC) + timedelta(minutes=10), limit=1)
            # The spend rows are written a moment after each call.
            deadline = time.monotonic() + 60
            while gateway.fetch_usage(query).next_cursor is None:
                assert time.monotonic() < deadline, "the proxy logged fewer than two calls"
                time.sleep(1.0)
            yield query
        finally:
            gateway.revoke_user_key(user_id)

    @pytest.fixture
    def failing_gateway(self) -> Iterator[LiteLLMGateway]:
        # The real proxy refusing the admin key: every usage read fails.
        gateway = _gateway(admin_key="sk-ak-not-the-master-key")
        yield gateway
        gateway.close()

    def live_keys(self, gateway: LiteLLMGateway, user_id: str) -> int:
        response = httpx.get(f"{URL}/user/info", params={"user_id": user_id}, headers={"Authorization": f"Bearer {ADMIN_KEY}"}, timeout=10.0)
        if response.status_code == 404:
            return 0
        response.raise_for_status()
        return len(response.json().get("keys") or [])
