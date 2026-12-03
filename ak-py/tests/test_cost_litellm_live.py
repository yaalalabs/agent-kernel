"""LiteLLMGateway against a REAL database-backed LiteLLM proxy (spec #954, Testing).

`test_cost_gateway_litellm.py` runs the gateway over a fake transport. That proves the request
shapes and the row mapping, but not what the design rests on: that the proxy logs a call where
`/spend/logs/v2` can read it, in `startTime` order with unique request ids, and refuses a customer
over budget with an error the gateway recognises. A fake cannot be wrong about that; a proxy can.

Skipped unless the env var points at a proxy, so the normal unit run is unaffected. The stack of
examples/api/cost-litellm serves one, with a mock model that needs no provider key:

    docker compose -f examples/api/cost-litellm/docker-compose.yaml up -d --wait
    (cd ak-py && AK_TEST_LITELLM_URL=http://localhost:4000 uv run pytest tests/test_cost_litellm_live.py)

`AK_TEST_LITELLM_KEY` is a key that may read spend logs and write budgets and customers (the stack's
master key by default); `AK_TEST_LITELLM_MODEL` is the model called (its `ak-mock` by default).
The stack writes spend every second (`proxy_batch_write_at: 1`); a proxy on the default interval
still passes, more slowly. Every test bills a fresh user id, so reruns never read each other's rows.
"""

import asyncio
import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from agentkernel.core.config import _CostGatewayConfig

PROXY_URL = os.getenv("AK_TEST_LITELLM_URL")
PROXY_KEY = os.getenv("AK_TEST_LITELLM_KEY", "sk-ak-example")
MODEL = f"openai/{os.getenv('AK_TEST_LITELLM_MODEL', 'ak-mock')}"
ROW_WAIT_SECONDS = 120  # well inside SETTLE_LAG, the bound the ledger relies on

pytestmark = [
    pytest.mark.skipif(not PROXY_URL, reason="AK_TEST_LITELLM_URL not set: the live gateway test needs a LiteLLM proxy"),
    pytest.mark.asyncio,
]


@pytest_asyncio.fixture
async def gateway():
    from agentkernel.cost.gateway.litellm import LiteLLMGateway
    from agentkernel.secret import SecretManager

    gw = LiteLLMGateway(_CostGatewayConfig(type="litellm", base_url=PROXY_URL, api_key=PROXY_KEY), SecretManager.current())
    yield gw
    await gw.close()


def _user() -> str:
    return f"ak-live-{uuid.uuid4().hex[:12]}"


async def _call(gateway, user_id: str, request_id: str | None = None):
    from agentkernel.cost import Attribution
    from agentkernel.cost.client import GatewayLiteLLM

    attribution = Attribution(user_id=user_id, agent_id="live-agent", session_id="live-session", request_id=request_id or uuid.uuid4().hex)
    return await GatewayLiteLLM(gateway).acompletion(model=MODEL, messages=[{"role": "user", "content": "Say pong."}], attribution=attribution)


async def _rows(gateway, user_id: str, count: int, since: datetime):
    """The user's rows once ``count`` of them are visible; fails after ``ROW_WAIT_SECONDS``."""
    from agentkernel.cost import UsageQuery

    deadline = time.monotonic() + ROW_WAIT_SECONDS
    while True:
        rows = (await gateway.fetch_usage(UsageQuery(user_id=user_id, start=since, end=datetime.now(UTC) + timedelta(seconds=1)))).rows
        if len(rows) >= count or time.monotonic() > deadline:
            assert len(rows) >= count, f"{len(rows)} of {count} rows visible after {ROW_WAIT_SECONDS} s"
            return rows
        await asyncio.sleep(1)


async def test_a_call_becomes_a_row_with_its_attribution(gateway):
    user, request_id, since = _user(), uuid.uuid4().hex, datetime.now(UTC) - timedelta(seconds=5)

    await _call(gateway, user, request_id)
    [row] = await _rows(gateway, user, 1, since)

    assert row.user_id == user
    assert (row.agent_id, row.session_id, row.request_id) == ("live-agent", "live-session", request_id)
    assert row.input_tokens > 0 and row.output_tokens > 0
    assert row.provider_cost is not None and row.provider_cost > 0
    assert row.currency == "USD"


async def test_rows_come_back_in_start_time_order_with_unique_ids(gateway):
    user, since = _user(), datetime.now(UTC) - timedelta(seconds=5)
    request_ids = [uuid.uuid4().hex for _ in range(3)]

    for request_id in request_ids:
        await _call(gateway, user, request_id)
    rows = await _rows(gateway, user, 3, since)

    assert [row.timestamp for row in rows] == sorted(row.timestamp for row in rows)
    assert len({row.row_id for row in rows}) == 3
    assert {row.request_id for row in rows} == set(request_ids)


async def test_a_customer_over_a_synced_budget_is_refused_as_a_budget_error(gateway):
    from agentkernel.cost import BudgetLimit, BudgetPeriod

    user = _user()
    limit = BudgetLimit(amount="0.000001", period=BudgetPeriod.MONTHLY)
    # Twice, as every process start does: the second round takes the proxy's "already exists" path to the update.
    for _ in range(2):
        await gateway.sync_budget_definitions([limit])
        await gateway.sync_budgets({user: limit})

    await _call(gateway, user)  # spend 0 is under the limit; this call takes the user over it
    deadline = time.monotonic() + ROW_WAIT_SECONDS
    while True:
        await asyncio.sleep(2)  # the proxy's spend counter catches up with the logged call
        try:
            await _call(gateway, user)
        except Exception as error:  # noqa: BLE001 - whatever the client raises, the gateway must recognise it
            assert gateway.is_budget_refusal(error), f"refused, but not as a budget error: {error!r}"
            return
        assert time.monotonic() < deadline, f"no refusal within {ROW_WAIT_SECONDS} s"
