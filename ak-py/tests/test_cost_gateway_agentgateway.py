"""AgentgatewayGateway (#954, spec.md "AgentgatewayGateway") over a mock admin API replaying the v1.8.1 shapes
recorded in the verification run (research/gateway-verification.md 7-12 and 14)."""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from agentkernel.core.config import _CostConfig, _CostGatewayConfig
from agentkernel.core.util.error_util import GatewayAdminError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import (
    AgentgatewayGateway,
    Attribution,
    Budget,
    LLMGatewayFactory,
    UnsupportedCapabilityError,
    UsageCursor,
    UsageQuery,
    UsageRetrievalError,
)
from agentkernel.cost.testing import LLMGatewayContract

litellm = pytest.importorskip("litellm")

KEY = "sk-ak-alice-key-value"
ALICE, BOB = "https://issuer.example|alice", "https://issuer.example|bob"
KEYS = "/api/config/resources/llm.apiKey"
START = datetime(2026, 12, 1, tzinfo=UTC)
END = START + timedelta(days=7)
CREATED = datetime(2026, 12, 8, 9, 10, 13, tzinfo=UTC)


def _text(status: int, text: str) -> httpx.Response:
    return httpx.Response(status, text=text, headers={"content-type": "text/plain"})


def _stamp(at: datetime) -> str:
    """RFC 3339 as Agentgateway writes it: nanoseconds, trailing zeros trimmed."""
    fraction = f"{at.microsecond:06d}000".rstrip("0")
    return at.strftime("%Y-%m-%dT%H:%M:%S") + (f".{fraction}" if fraction else "") + "Z"


class _FakeAgentgateway:
    """The admin port of Agentgateway 1.8.1, as the verification run saw it answer."""

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.logs: list[dict] = []
        self.requests: list[httpx.Request] = []
        self.created = 0
        self.no_key_policy = self.no_log_store = self.reject_fields = self.fail_logs = self.unreachable = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        if path == KEYS and method == "GET":
            if self.no_key_policy:
                return _text(409, "DB-backed API keys require llm.policies.apiKey")
            return httpx.Response(200, json={"resources": self.records})
        if path == KEYS and method == "PUT":
            # The collection PUT matches on nothing: every resource is a new record (gateway-verification.md 8).
            return httpx.Response(200, json={"resources": [self.add(r["value"]) | {"result": "created"} for r in body["resources"]]})
        if path.startswith(f"{KEYS}/"):
            record_id = path.removeprefix(f"{KEYS}/")
            record = next((r for r in self.records if r["id"] == record_id), None)
            if record is None:
                return _text(404, f"config resource not found: llm.apiKey/{record_id}")
            if method == "DELETE":
                self.records.remove(record)
                return httpx.Response(200, json={})
            record["value"] = body["value"]
            return httpx.Response(200, json=record | {"result": "updated"})
        if path == "/api/logs/search" and method == "POST":
            return self.search(body)
        return _text(404, "not found")

    def add(self, value: dict, created: datetime | None = None) -> dict:
        record_id = str(uuid.uuid4())
        created = created or CREATED + timedelta(milliseconds=50 * self.created)
        self.created += 1
        value = value | {"metadata": value["metadata"] | {"agentgateway.dev/id": record_id}}
        record = {"kind": "llm.apiKey", "id": record_id, "value": value, "source": "database", "revision": 1, "createdAt": _stamp(created)}
        self.records.append(record)
        return record

    def search(self, body: dict) -> httpx.Response:
        if self.reject_fields:
            return _text(422, "Failed to deserialize the JSON body into the target type: bogus: unknown field `bogus`")
        if self.no_log_store:
            return _text(503, "request log storage is not running (disabled, or no database configured)")
        if self.fail_logs:
            return _text(500, "database is locked")
        wanted = (body.get("filters") or {}).get("attributes") or {}
        window = body.get("timeRange")
        rows = [log for log in self.logs if all(log["attributes"].get(k) == v for k, v in wanted.items())]
        if window:
            start, end = datetime.fromisoformat(window["from"]), datetime.fromisoformat(window["to"])
            rows = [log for log in rows if start <= datetime.fromisoformat(log["completedAt"]) < end]
        rows.sort(key=lambda log: log["completedAt"], reverse=True)  # newest first
        if "cursor" in body:
            rows = rows[[f"{log['completedAt']}|{log['id']}" for log in rows].index(body["cursor"]) + 1 :]
        page = rows[: body.get("limit", 100)]
        more = len(rows) > len(page)
        return httpx.Response(200, json={"logs": page, "nextCursor": f"{page[-1]['completedAt']}|{page[-1]['id']}" if more else None})

    def seed(self, count: int, user: str = ALICE, session: str = "s1") -> None:
        for i in range(count):
            at = (START + timedelta(minutes=i)).isoformat()
            self.logs.append(
                {
                    "id": f"01a254eb-{i:04d}",
                    "startedAt": at,
                    "completedAt": at,
                    "httpStatus": 200,
                    "genAi": {"operationName": "chat", "providerName": "openai", "requestModel": "gpt-4o-mini", "responseModel": "gpt-4o-mini"},
                    "usage": {"inputTokens": 10, "outputTokens": 20, "totalTokens": 30},
                    "cost": 0.0000135,
                    "attributes": {
                        "agentgateway.user": user,
                        "agentgateway.session": session,
                        "agentgateway.group": "assistant",
                        "ak.request_id": f"req-{i}",
                        "agw.api_key.name": "ak-…",
                    },
                }
            )

    def keys_for(self, alias: str) -> list[dict]:
        return [r for r in self.records if r["value"]["metadata"]["name"] == alias]

    def sent(self, method: str, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == path]


def _gateway(fake: _FakeAgentgateway | Callable[[httpx.Request], httpx.Response]) -> AgentgatewayGateway:
    config = _CostGatewayConfig(type="agentgateway", base_url="http://agentgateway.localhost:4000/", admin_url="http://agentgateway.localhost:15000")
    return AgentgatewayGateway(config, transport=httpx.MockTransport(fake))


def _refusal(body: dict | None = None) -> Exception:
    body = {"message": "budget exceeded", "type": "rate_limit_error", "code": "budget_exceeded"} if body is None else body
    return litellm.RateLimitError(message="OpenAIException - budget exceeded", model="gpt-4o-mini", llm_provider="openai", body=body)


@pytest.fixture
def fake() -> _FakeAgentgateway:
    return _FakeAgentgateway()


@pytest.fixture
def gateway(fake: _FakeAgentgateway) -> AgentgatewayGateway:
    return _gateway(fake)


class TestAgentgatewayContract(LLMGatewayContract):
    @pytest.fixture
    def gateway(self, fake: _FakeAgentgateway) -> AgentgatewayGateway:
        gateway = _gateway(fake)
        gateway.fake = fake  # what live_keys reads
        return gateway

    @pytest.fixture
    def refusal(self) -> tuple[BaseException, int, str]:
        return _refusal(), 429, "budget exceeded"

    @pytest.fixture
    def usage_query(self, fake: _FakeAgentgateway) -> UsageQuery:
        fake.seed(5)
        return UsageQuery(user_id=ALICE, start=START, end=END, limit=2)

    @pytest.fixture
    def usage_request_ids(self) -> list[str]:
        return [f"req-{i}" for i in reversed(range(5))]  # newest first

    @pytest.fixture
    def failing_gateway(self) -> AgentgatewayGateway:
        fake = _FakeAgentgateway()
        fake.fail_logs = True
        return _gateway(fake)

    def live_keys(self, gateway: AgentgatewayGateway, user_id: str) -> int:
        return len(gateway.fake.keys_for(gateway.alias_for(user_id)))


class TestCreateUserKey:
    def test_the_record_carries_the_alias_user_and_budget(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), KEY)
        (sent,) = fake.sent("PUT", KEYS)
        assert json.loads(sent.content) == {
            "resources": [
                {
                    "value": {
                        "key": KEY,
                        "metadata": {"name": gateway.alias_for(ALICE), "user": ALICE},
                        "budgets": [
                            {"name": "ak-budget", "limit": {"unit": "USD", "amount": 10}, "window": {"rolling": "720h"}, "onBudgetExceeded": "Block"}
                        ],
                    }
                }
            ]
        }

    def test_without_a_budget_none_is_sent(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        assert "budgets" not in json.loads(fake.sent("PUT", KEYS)[0].content)["resources"][0]["value"]

    def test_the_create_is_skipped_when_the_alias_has_a_record(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        gateway.create_user_key(ALICE, None, KEY)
        assert len(fake.sent("PUT", KEYS)) == 1 and len(fake.keys_for(gateway.alias_for(ALICE))) == 1

    def test_another_key_under_the_alias_raises_without_the_key(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, None, "sk-ak-the-first-value")
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        assert "different key" in raised.value.detail and KEY not in raised.value.detail


class TestConverge:
    def _duplicates(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, *keys: str, stamps: list[datetime] | None = None) -> None:
        value = {"metadata": {"name": gateway.alias_for(ALICE), "user": ALICE}}
        for i, key in enumerate(keys):
            fake.add(value | {"key": key}, created=stamps[i] if stamps else None)

    def test_duplicates_converge_on_the_oldest(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        # .15 s was written after .1 s: compared as strings, "…13.15Z" sorts before "…13.1Z".
        stamps = [CREATED + timedelta(milliseconds=150), CREATED + timedelta(milliseconds=100), CREATED + timedelta(milliseconds=200)]
        self._duplicates(gateway, fake, KEY, KEY, KEY, stamps=stamps)
        oldest = fake.records[1]["id"]
        assert fake.records[1]["createdAt"].endswith("13.1Z") and fake.records[0]["createdAt"].endswith("13.15Z")
        gateway.converge_user_key(ALICE, KEY)
        assert [r["id"] for r in fake.records] == [oldest]

    def test_a_duplicate_another_sender_deleted_is_success(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        self._duplicates(gateway, fake, KEY, KEY)
        original = fake.__call__

        def racing(request: httpx.Request) -> httpx.Response:
            if request.method == "DELETE":
                original(request)  # the other sender's delete lands first
            return original(request)

        gateway = AgentgatewayGateway(gateway._config, transport=httpx.MockTransport(racing))
        gateway.converge_user_key(ALICE, KEY)
        assert len(fake.records) == 1

    def test_a_kept_record_with_another_key_raises_and_deletes_nothing(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        self._duplicates(gateway, fake, "sk-ak-the-first-value", KEY)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.converge_user_key(ALICE, KEY)
        assert raised.value.operation == "converge user key" and KEY not in raised.value.detail
        assert len(fake.records) == 2 and not fake.sent("DELETE", f"{KEYS}/{fake.records[1]['id']}")

    def test_a_duplicate_holding_another_key_is_left_for_revoke(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        self._duplicates(gateway, fake, KEY, "sk-ak-another-value", KEY)
        gateway.converge_user_key(ALICE, KEY)
        assert [r["value"]["key"] for r in fake.records] == [KEY, "sk-ak-another-value"]

    def test_no_record_raises(self, gateway: AgentgatewayGateway) -> None:
        with pytest.raises(GatewayAdminError, match="Internal server error") as raised:
            gateway.converge_user_key(ALICE, KEY)
        assert "no key record" in raised.value.detail


class TestBudgets:
    def test_update_rewrites_the_whole_record_by_id(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), KEY)
        record_id = fake.records[0]["id"]
        gateway.update_budget(ALICE, Budget(max_budget=20, duration="720h"), KEY)
        (sent,) = fake.sent("PUT", f"{KEYS}/{record_id}")
        value = json.loads(sent.content)["value"]
        assert (value["key"], value["metadata"]["user"], value["budgets"][0]["name"], value["budgets"][0]["limit"]["amount"]) == (
            KEY,
            ALICE,
            "ak-budget",
            20,
        )

    def test_update_with_a_key_rotated_since_it_was_read_raises_and_keeps_the_record(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway
    ) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), "sk-ak-new-value")
        before = json.dumps(fake.records, sort_keys=True)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.update_budget(ALICE, Budget(max_budget=20, duration="720h"), KEY)
        assert "different key" in raised.value.detail
        assert json.dumps(fake.records, sort_keys=True) == before and not fake.sent("PUT", f"{KEYS}/{fake.records[0]['id']}")

    def test_update_without_a_record_raises(self, gateway: AgentgatewayGateway) -> None:
        with pytest.raises(GatewayAdminError):
            gateway.update_budget(ALICE, Budget(max_budget=20, duration="720h"), KEY)

    def test_current_budget_reads_the_record(self, gateway: AgentgatewayGateway) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), KEY)
        assert gateway.current_budget(ALICE, KEY) == Budget(max_budget=10, duration="720h")

    def test_no_budget_or_no_record_is_none(self, gateway: AgentgatewayGateway) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        assert gateway.current_budget(ALICE, KEY) is None and gateway.current_budget(BOB, KEY) is None

    def test_a_budget_entry_without_a_limit_is_the_gateways_failure(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), KEY)
        del fake.records[0]["value"]["budgets"][0]["limit"]
        with pytest.raises(GatewayAdminError) as raised:
            gateway.current_budget(ALICE, KEY)
        assert raised.value.operation == "read budget" and raised.value.detail.startswith("unreadable answer: KeyError")

    @pytest.mark.parametrize("budgets", [[1], [{"name": "ak-budget", "window": "720h"}]])
    def test_a_budget_of_another_shape_is_the_gateways_failure(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, budgets: list[Any]
    ) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=10, duration="720h"), KEY)
        fake.records[0]["value"]["budgets"] = budgets
        with pytest.raises(GatewayAdminError) as raised:
            gateway.current_budget(ALICE, KEY)
        assert raised.value.detail.startswith("unreadable answer: AttributeError")


class TestKeyList:
    @pytest.mark.parametrize("answer", [httpx.Response(200, text="<html>login</html>"), httpx.Response(200, json=[{"id": "1"}])])
    def test_a_list_that_does_not_parse_is_the_gateways_failure(self, answer: httpx.Response) -> None:
        gateway = _gateway(lambda request: answer if request.method == "GET" else httpx.Response(200, json={}))
        gateway._checked = True
        with pytest.raises(GatewayAdminError) as raised:
            gateway.revoke_user_key(ALICE)
        assert (raised.value.operation, raised.value.status_code) == ("list user keys", 200)


class TestRevoke:
    def test_every_record_for_the_alias_is_deleted(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        gateway.create_user_key(BOB, None, "sk-ak-bob-value")
        gateway.revoke_user_key(ALICE)
        assert [r["value"]["metadata"]["user"] for r in fake.records] == [BOB]

    def test_no_record_is_fine(self, gateway: AgentgatewayGateway) -> None:
        gateway.revoke_user_key(ALICE)

    def test_by_value_only_the_records_holding_that_key_are_deleted(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        fake.add({"key": "sk-ak-other-value", "metadata": {"name": gateway.alias_for(ALICE), "user": ALICE}})
        gateway.revoke_key_value(ALICE, KEY)
        assert [r["value"]["key"] for r in fake.records] == ["sk-ak-other-value"]


class TestFetchUsage:
    def _searches(self, fake: _FakeAgentgateway) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in fake.sent("POST", "/api/logs/search") if json.loads(r.content) != {"limit": 1}]

    def test_the_search_body(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.fetch_usage(UsageQuery(user_id=ALICE, session_id="s1", request_id="req-1", start=START, end=END, limit=7))
        assert self._searches(fake) == [
            {
                "timeRange": {"from": "2026-12-01T00:00:00+00:00", "to": "2026-12-08T00:00:00+00:00"},
                "filters": {"attributes": {"agentgateway.user": ALICE, "agentgateway.session": "s1", "ak.request_id": "req-1"}},
                "includeAttributes": True,
                "limit": 7,
            }
        ]

    def test_the_cursor_is_passed_through_one_page_per_call(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        fake.seed(3)
        first = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END, limit=2))
        position = UsageCursor.decode(first.next_cursor).position
        second = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END, limit=2, position=position))
        assert ([r.request_id for r in first.rows], [r.request_id for r in second.rows], second.next_cursor) == (["req-2", "req-1"], ["req-0"], None)
        assert self._searches(fake)[1]["cursor"] == position

    def test_the_row_mapping(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        fake.seed(1)
        (row,) = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END)).rows
        assert row.model_dump() == {
            "user_id": ALICE,
            "session_id": "s1",
            "agent_id": "assistant",
            "request_id": "req-0",
            "model": "gpt-4o-mini",
            "input_tokens": 10,
            "output_tokens": 20,
            "cached_input_tokens": None,
            "cost": Decimal("0.0000135"),
            "currency": "USD",
            "timestamp": START,
        }

    def test_a_refused_call_is_unpriced(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        fake.seed(1)
        fake.logs[0] |= {"httpStatus": 429, "cost": None, "usage": {"inputTokens": None, "outputTokens": None, "totalTokens": None}}
        report = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert (report.rows[0].cost, report.unpriced_requests) == (None, 1)

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(200, text="<html>login</html>"),
            httpx.Response(200, json={"logs": [{"attributes": {}, "usage": {}}]}),
            httpx.Response(200, json=["not", "an", "object"]),
            httpx.Response(200, json={}),
            httpx.Response(200, json={"logs": [{"completedAt": "2026-12-01T00:00:00Z", "cost": "abc"}]}),
            httpx.Response(200, json={"logs": [], "nextCursor": {"position": "x"}}),
            httpx.Response(200, json={"logs": [], "nextCursor": 0}),
        ],
    )
    def test_an_answer_that_does_not_parse_is_a_usage_retrieval_error(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, answer: httpx.Response
    ) -> None:
        gateway.startup_check()
        fake.search = lambda body: answer
        with pytest.raises(UsageRetrievalError) as raised:
            gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert (raised.value.status_code, raised.value.detail.startswith("unreadable answer")) == (200, True)

    def test_an_unknown_field_names_the_tested_version(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.startup_check()
        fake.reject_fields = True
        with pytest.raises(UsageRetrievalError) as raised:
            gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert raised.value.status_code == 422
        assert "unknown field" in raised.value.detail and "Agentgateway 1.8.1" in raised.value.detail


class TestStartupCheck:
    def test_a_healthy_gateway_passes(self, gateway: AgentgatewayGateway) -> None:
        gateway.startup_check()
        assert gateway.instance_capabilities == AgentgatewayGateway.capabilities

    def test_no_api_key_policy_is_a_config_error(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        fake.no_key_policy = True
        with pytest.raises(AKConfigError, match="llm.policies.apiKey"):
            gateway.startup_check()

    def test_no_log_store_narrows_usage_and_warns_once(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake.no_log_store = True
        with caplog.at_level(logging.WARNING, logger="ak.cost.gateway"):
            gateway.startup_check()
            gateway.revoke_user_key(ALICE)
        assert gateway.instance_capabilities.usage_filters == frozenset()
        assert len([r for r in caplog.records if "no request log store" in r.getMessage()]) == 1
        with pytest.raises(UnsupportedCapabilityError):
            gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))

    def test_another_usage_store_answer_does_not_stop_keys(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake.fail_logs = True
        with caplog.at_level(logging.WARNING, logger="ak.cost.gateway"):
            gateway.create_user_key(ALICE, None, KEY)
        assert gateway.instance_capabilities.usage_filters and "could not be checked" in caplog.text

    def test_unreachable_is_logged_and_checked_again_on_the_first_admin_call(
        self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake.unreachable = True
        with caplog.at_level(logging.ERROR, logger="ak.cost.gateway"):
            gateway.startup_check()
        assert "unreachable" in caplog.text
        fake.unreachable, fake.no_key_policy = False, True
        with pytest.raises(AKConfigError):
            gateway.revoke_user_key(ALICE)

    def test_unreachable_fails_a_usage_read_as_one_and_is_checked_again(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        fake.unreachable = True
        gateway.startup_check()
        with pytest.raises(UsageRetrievalError) as raised:
            gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert (raised.value.operation, raised.value.status_code) == ("check key policy", None)
        fake.unreachable = False
        assert gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END)).rows == []

    def test_it_runs_once(self, gateway: AgentgatewayGateway, fake: _FakeAgentgateway) -> None:
        gateway.startup_check()
        gateway.revoke_user_key(ALICE)
        gateway.revoke_user_key(BOB)
        assert len(fake.sent("POST", "/api/logs/search")) == 1


class TestModelCalls:
    def test_route(self, gateway: AgentgatewayGateway) -> None:
        assert gateway.route("gpt-4o-mini") == ("openai/gpt-4o-mini", "http://agentgateway.localhost:4000/v1")

    @pytest.mark.parametrize("base_url", ["http://agentgateway.localhost:4000/v1", "http://agentgateway.localhost:4000/v1/"])
    def test_a_base_url_ending_in_v1_is_not_doubled(self, base_url: str) -> None:
        config = _CostGatewayConfig(type="agentgateway", base_url=base_url, admin_url="http://agentgateway.localhost:15000")
        assert AgentgatewayGateway(config).route("m")[1] == "http://agentgateway.localhost:4000/v1"

    def test_attribution_headers(self, gateway: AgentgatewayGateway) -> None:
        attribution = Attribution(user_id=ALICE, session_id="s1", agent_id="assistant", request_id="req-1")
        assert gateway.attribution_headers(attribution) == {"x-ak-session-id": "s1", "x-ak-agent-id": "assistant", "x-ak-request-id": "req-1"}
        assert gateway.attribution_headers(Attribution(user_id=ALICE)) == {}

    def test_error_from_reads_the_budget_refusal(self, gateway: AgentgatewayGateway) -> None:
        relayed = gateway.error_from(_refusal())
        assert (relayed.status_code, relayed.message) == (429, "budget exceeded")

    def test_an_error_without_a_gateway_body_is_not_the_gateways(self, gateway: AgentgatewayGateway) -> None:
        unreachable = litellm.APIConnectionError(message="connection refused", model="gpt-4o-mini", llm_provider="openai")
        assert gateway.error_from(unreachable) is None and gateway.error_from(RuntimeError("x")) is None

    @pytest.mark.parametrize("duration", ["720h", "30d", "90m", "3600s"])
    def test_validate_duration_accepts_agentgateways_forms(self, gateway: AgentgatewayGateway, duration: str) -> None:
        gateway.validate_duration(duration)

    @pytest.mark.parametrize("duration", ["1mo", "1w", "30", "h720"])
    def test_validate_duration_refuses_anything_else(self, gateway: AgentgatewayGateway, duration: str) -> None:
        with pytest.raises(ValueError):
            gateway.validate_duration(duration)


class TestFactory:
    def _create(self, budget: dict[str, Any] | None = None) -> AgentgatewayGateway:
        config = _CostConfig(
            gateway={"type": "agentgateway", "base_url": "https://agentgateway.example", "admin_url": "http://localhost:15000"},
            budget={"default": budget} if budget else {},
        )
        return LLMGatewayFactory.create(config, transport=httpx.MockTransport(_FakeAgentgateway()))

    def test_no_admin_url_is_a_config_error(self) -> None:
        config = _CostConfig(gateway={"type": "agentgateway", "base_url": "https://agentgateway.example"})
        with pytest.raises(AKConfigError, match=r"cost\.gateway\.admin_url is required"):
            LLMGatewayFactory.create(config, transport=httpx.MockTransport(_FakeAgentgateway()))

    def test_agentgateway_is_built_in(self) -> None:
        assert isinstance(self._create(), AgentgatewayGateway)

    def test_an_agentgateway_duration_passes(self) -> None:
        assert self._create({"max_budget": 10, "duration": "720h"})

    def test_a_bad_duration_names_the_field(self) -> None:
        with pytest.raises(AKConfigError, match=r"cost\.budget\.default\.duration '1mo'"):
            self._create({"max_budget": 10, "duration": "1mo"})
