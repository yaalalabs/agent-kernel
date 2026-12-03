"""The usage route (spec §14), over the real REST wiring: ``RESTAPI.build_app`` installs the identity dependency, and a
``static`` provider resolving two tokens stands in for alice and bob. The cost manager is a stub whose view records
the query it is asked."""

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from agentkernel.api.http import RESTAPI
from agentkernel.core.config import AKConfig
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import CostManager, UsageReport, UsageRESTRequestHandler, UsageWindow
from agentkernel.cost.errors import UnsupportedCapabilityError, UsageRetrievalError, UsageTruncatedError
from agentkernel.identity import IdentityProviderFactory
from agentkernel.secret import SecretManager

USAGE = "/api/v1/usage"
ALICE = {"Authorization": "Bearer alice-secret"}

IDENTITY_YAML = """
identity:
  provider:
    type: static
    static:
      principals:
        ALICE_TOKEN:
          subject: alice
        BOB_TOKEN:
          subject: bob
"""


def _report(query) -> UsageReport:
    return UsageReport(
        user_id=query.user_id,
        currency="USD",
        window=UsageWindow(start=query.start, end=query.end),
        total_cost=Decimal("0.25"),
        total_provider_cost=Decimal("0.2"),
        total_input_tokens=10,
        total_output_tokens=5,
        total_cached_input_tokens=0,
        unpriced_requests=0,
        agents=[],
    )


@pytest.fixture
def identity(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(IDENTITY_YAML)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    monkeypatch.setenv("ALICE_TOKEN", "alice-secret")
    monkeypatch.setenv("BOB_TOKEN", "bob-secret")
    AKConfig._reset()
    SecretManager.reset()
    IdentityProviderFactory.reset()
    yield
    IdentityProviderFactory.reset()
    SecretManager.reset()
    AKConfig._reset()


@pytest.fixture
def manager(monkeypatch, identity):
    """A stub cost manager: billed as the principal's subject, with a view that answers with a report of the query."""
    report = AsyncMock(side_effect=lambda query, principal: _report(query))
    stub = SimpleNamespace(ready=True, user_id_for=lambda principal: principal.subject, view=SimpleNamespace(report=report))
    monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: stub))
    return stub


@pytest.fixture
def client(manager):
    return TestClient(RESTAPI.build_app(handlers=[UsageRESTRequestHandler()]), raise_server_exceptions=False)


def _query(manager):
    return manager.view.report.call_args.args[0]


def test_the_caller_reads_their_own_usage(client, manager):
    response = client.get(USAGE, params={"start": "2026-11-01T00:00:00Z", "end": "2026-11-15T00:00:00Z", "agent_id": "support"}, headers=ALICE)

    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == "alice" and body["total_cost"] == "0.25"
    query = _query(manager)
    assert (query.user_id, query.agent_id) == ("alice", "support")
    assert manager.view.report.call_args.args[1].subject == "alice"


def test_the_default_window_runs_from_the_start_of_the_month_to_now(client, manager):
    before = datetime.now(UTC)
    assert client.get(USAGE, headers=ALICE).status_code == 200

    query = _query(manager)
    assert query.start == before.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    assert before <= query.end <= datetime.now(UTC)


@pytest.mark.parametrize("end", ["2026-11-15T00:00:00Z", "2026-12-01T00:00:00Z", "2026-12-01T01:00:00+02:00"])
def test_an_end_alone_starts_the_window_at_the_start_of_its_month(client, manager, end):
    # An end exactly on a month's start closes the month before it.
    assert client.get(USAGE, params={"end": end}, headers=ALICE).status_code == 200

    assert _query(manager).start == datetime(2026, 11, 1, tzinfo=UTC)


def test_an_end_that_overflows_utc_is_a_400(client):
    params = {"start": "9999-01-01T00:00:00Z", "end": "9999-12-31T23:30:00-01:00"}

    assert client.get(USAGE, params=params, headers=ALICE).status_code == 400


def test_a_naive_timestamp_is_utc(client, manager):
    client.get(USAGE, params={"start": "2026-11-01T00:00:00", "end": "2026-11-02T00:00:00"}, headers=ALICE)

    assert _query(manager).start == datetime(2026, 11, 1, tzinfo=UTC)


def test_an_anonymous_caller_is_refused(client):
    assert client.get(USAGE).status_code == 401


def test_without_a_cost_block_the_route_says_so(identity, monkeypatch):
    stub = SimpleNamespace(ready=True)
    monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: stub))
    client = TestClient(RESTAPI.build_app(handlers=[UsageRESTRequestHandler()]), raise_server_exceptions=False)
    monkeypatch.setattr(CostManager, "get", classmethod(lambda cls: None))

    response = client.get(USAGE, headers=ALICE)

    assert (response.status_code, response.json()["detail"]) == (404, "Cost management is not configured")


def test_a_gateway_that_has_not_answered_its_probe_is_a_bad_gateway(client, manager):
    manager.ready = False

    assert client.get(USAGE, headers=ALICE).status_code == 502
    manager.view.report.assert_not_called()


def test_another_user_s_usage_is_forbidden(client, manager):
    assert client.get(USAGE, params={"user_id": "bob"}, headers=ALICE).status_code == 403
    assert client.get(USAGE, params={"user_id": "alice"}, headers=ALICE).status_code == 200


@pytest.mark.parametrize(
    "params, detail",
    [
        ({"start": "yesterday"}, "start is not an ISO 8601 timestamp"),
        ({"end": "2026-13-01"}, "end is not an ISO 8601 timestamp"),
        ({"start": "2026-11-02T00:00:00Z", "end": "2026-11-01T00:00:00Z"}, "start must be before end"),
        ({"start": "2026-01-01T00:00:00Z", "end": "2026-04-05T00:00:00Z"}, "window exceeds 93 days"),
    ],
)
def test_a_bad_window_is_a_bad_request(client, manager, params, detail):
    response = client.get(USAGE, params=params, headers=ALICE)

    assert (response.status_code, response.json()["detail"]) == (400, detail)
    manager.view.report.assert_not_called()


def test_a_93_day_window_is_allowed(client):
    end = datetime(2026, 11, 1, tzinfo=UTC)
    params = {"start": (end - timedelta(days=93)).isoformat(), "end": end.isoformat()}

    assert client.get(USAGE, params=params, headers=ALICE).status_code == 200


@pytest.mark.parametrize(
    "error, status",
    [
        (UnsupportedCapabilityError("fake", "session"), 400),
        (PermissionError("not yours"), 403),
        (UsageTruncatedError("row cap"), 422),
        (UsageRetrievalError("gateway down", status=503, detail="secret upstream text"), 502),
    ],
)
def test_view_errors_map_to_statuses(client, manager, error, status):
    manager.view.report.side_effect = error

    response = client.get(USAGE, headers=ALICE)

    assert response.status_code == status
    assert "secret upstream text" not in response.text


def test_an_unexpected_error_is_a_server_error(client, manager):
    manager.view.report.side_effect = RuntimeError("boom")

    assert client.get(USAGE, headers=ALICE).status_code == 500


def test_the_handler_needs_an_identity_block(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    AKConfig._reset()
    IdentityProviderFactory.reset()
    try:
        with pytest.raises(AKConfigError, match="identity"):
            UsageRESTRequestHandler()
    finally:
        IdentityProviderFactory.reset()
        AKConfig._reset()


def test_importing_the_package_loads_no_fastapi():
    code = "import sys\nimport agentkernel.cost\nassert 'fastapi' not in sys.modules"
    env = {**os.environ, "AK_CONFIG_PATH_OVERRIDE": "/nonexistent/config.yaml"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=120)
