"""LiteLLMGateway (#954, spec.md "LiteLLMGateway") over a mock LiteLLM Proxy replaying the 1.105.7 shapes
(research/gateway-verification.md 1-6 and 14)."""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from agentkernel.core.config import _CostConfig, _CostGatewayConfig
from agentkernel.core.util.error_util import GatewayAdminError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import Attribution, Budget, LiteLLMGateway, LLMGatewayFactory, UnsupportedCapabilityError, UsageQuery, UsageRetrievalError
from agentkernel.cost.testing import LLMGatewayContract
from agentkernel.secret import SecretManager, SecretProvider

litellm = pytest.importorskip("litellm")

ADMIN_KEY = "sk-master-key"
KEY = "sk-ak-alice-key-value"
ALICE, BOB = "https://issuer.example|alice", "https://issuer.example|bob"
START = datetime(2026, 12, 1, tzinfo=UTC)
END = START + timedelta(days=7)
BUDGET_MESSAGE = "Budget has been exceeded! Current cost: 0.02, Max budget: 0.01"


def _envelope(status: int, message: str, kind: str = "bad_request_error") -> httpx.Response:
    """LiteLLM's OpenAI error envelope (proxy_server.py:1919-1927)."""
    return httpx.Response(status, json={"error": {"message": message, "type": kind, "param": None, "code": str(status)}})


class _FakeProxy:
    """The admin routes of a LiteLLM Proxy, as the verification run saw them answer."""

    def __init__(self) -> None:
        self.users: dict[str, dict] = {}
        self.keys: dict[str, dict] = {}  # sha256 of the value -> {"key", "alias", "user_id", "status"}
        self.rows: list[dict] = []
        self.requests: list[httpx.Request] = []
        self.custom_keys_off = False
        self.concurrent = False  # the alias check passed for two senders at once
        self.fail_usage = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = f"{request.method} {request.url.path}"
        body = json.loads(request.content) if request.content else {}
        params = request.url.params
        if route == "POST /user/new":
            if body["user_id"] in self.users:
                return _envelope(409, f"{{'error': 'User with id {body['user_id']} already exists'}}", "internal_server_error")
            self.users[body["user_id"]] = {"max_budget": body.get("max_budget"), "budget_duration": body.get("budget_duration")}
            return httpx.Response(200, json={"user_id": body["user_id"], "key": ""})
        if route == "POST /key/generate":
            if self.custom_keys_off:
                message = "{'error': 'Custom API key values are disabled by your administrator. Keys must be auto-generated.'}"
                return _envelope(403, message, "auth_error")
            if not self.concurrent and any(k["alias"] == body["key_alias"] for k in self.keys.values()):
                message = f"Key with alias '{body['key_alias']}' already exists. Unique key aliases across all keys are required."
                return _envelope(400, message)
            # An upsert on the token with an empty update: an existing token is a silent no-op (proxy/utils.py:5666).
            digest = hashlib.sha256(body["key"].encode()).hexdigest()
            self.keys.setdefault(digest, {"key": body["key"], "alias": body["key_alias"], "user_id": body["user_id"], "status": "active"})
            return httpx.Response(200, json={"key": body["key"], "key_alias": body["key_alias"], "user_id": body["user_id"]})
        if route == "GET /key/info":
            held = self.keys.get(params["key"])
            if held is None:
                return _envelope(404, "Key not found in database", "not_found")
            return httpx.Response(
                200, json={"key": params["key"], "info": {"user_id": held["user_id"], "key_alias": held["alias"], "status": held["status"]}}
            )
        if route == "POST /key/delete":
            # By alias, or by key: the key itself or its hash.
            hashed = {hashlib.sha256(k.encode()).hexdigest() if k.startswith("sk-") else k for k in body.get("keys") or []}
            gone = [digest for digest, k in self.keys.items() if k["alias"] in (body.get("key_aliases") or []) or digest in hashed]
            if not gone:
                return _envelope(404, "Key not found.", "not_found")
            for digest in gone:
                del self.keys[digest]
            return httpx.Response(200, json={"deleted_keys": body.get("key_aliases") or body["keys"]})
        if route == "POST /user/update":
            self.users[body["user_id"]] |= {"max_budget": body["max_budget"], "budget_duration": body["budget_duration"]}
            return httpx.Response(200, json={"user_id": body["user_id"]})
        if route == "GET /user/info":
            user = self.users.get(params["user_id"])
            if user is None:
                return _envelope(404, "User not found", "not_found")
            return httpx.Response(200, json={"user_id": params["user_id"], "user_info": user, "keys": []})
        if route == "GET /spend/logs/v2":
            if self.fail_usage:
                return _envelope(500, "database unavailable", "internal_server_error")
            rows = [
                r for r in self.rows if r["user"] == params.get("user_id", r["user"]) and r["session_id"] == params.get("session_id", r["session_id"])
            ]
            page, size = int(params["page"]), int(params["page_size"])
            total_pages = (len(rows) + size - 1) // size
            data = rows[(page - 1) * size : page * size]
            return httpx.Response(200, json={"data": data, "total": len(rows), "page": page, "page_size": size, "total_pages": total_pages})
        return _envelope(404, f"no route {route}", "not_found")

    def seed(self, count: int, user: str = ALICE, session: str = "s1") -> None:
        for i in range(count):
            self.rows.append(
                {
                    "request_id": f"chatcmpl-{i}",
                    "user": user,
                    "session_id": session,
                    "model": "gpt-4o-mini",
                    "model_group": "gpt-4o-mini",
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "spend": 0.0000135,
                    "startTime": (START + timedelta(minutes=i)).isoformat(),
                    "metadata": {"spend_logs_metadata": {"ak_agent_id": "assistant", "ak_request_id": f"req-{i}"}},
                }
            )

    def sent(self, route: str) -> list[httpx.Request]:
        return [r for r in self.requests if f"{r.method} {r.url.path}" == route]


def _gateway(proxy: _FakeProxy | Callable[[httpx.Request], httpx.Response]) -> LiteLLMGateway:
    config = _CostGatewayConfig(type="litellm", base_url="http://litellm.localhost:4000", admin_key=ADMIN_KEY)
    return LiteLLMGateway(config, transport=httpx.MockTransport(proxy))


def _refusal(status: int = 400, body: dict | None = None) -> Exception:
    cls = {400: litellm.BadRequestError, 429: litellm.RateLimitError}[status]
    if body is None:
        body = {"message": BUDGET_MESSAGE, "type": "budget_exceeded", "param": None, "code": "400"}
    return cls(message=f"Litellm_proxyException - {BUDGET_MESSAGE}", model="gpt-4o-mini", llm_provider="litellm_proxy", body=body)


@pytest.fixture
def proxy() -> _FakeProxy:
    return _FakeProxy()


@pytest.fixture
def gateway(proxy: _FakeProxy) -> LiteLLMGateway:
    return _gateway(proxy)


class TestLiteLLMContract(LLMGatewayContract):
    @pytest.fixture
    def gateway(self, proxy: _FakeProxy) -> LiteLLMGateway:
        gateway = _gateway(proxy)
        gateway.proxy = proxy  # what live_keys reads
        return gateway

    @pytest.fixture
    def refusal(self) -> tuple[BaseException, int, str]:
        return _refusal(), 400, BUDGET_MESSAGE

    @pytest.fixture
    def usage_query(self, proxy: _FakeProxy) -> UsageQuery:
        proxy.seed(5)
        return UsageQuery(user_id=ALICE, start=START, end=END, limit=2)

    @pytest.fixture
    def usage_request_ids(self) -> list[str]:
        return [f"req-{i}" for i in range(5)]

    @pytest.fixture
    def failing_gateway(self) -> LiteLLMGateway:
        proxy = _FakeProxy()
        proxy.fail_usage = True
        return _gateway(proxy)

    def live_keys(self, gateway: LiteLLMGateway, user_id: str) -> int:
        return sum(1 for k in gateway.proxy.keys.values() if k["user_id"] == user_id and k["status"] == "active")


class TestCreateUserKey:
    def test_the_user_is_created_with_its_budget_and_no_key_of_its_own(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=5, duration="30d"), KEY)
        assert json.loads(proxy.sent("POST /user/new")[0].content) == {
            "user_id": ALICE,
            "auto_create_key": False,
            "max_budget": 5,
            "budget_duration": "30d",
        }

    def test_without_a_budget_none_is_sent(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        assert json.loads(proxy.sent("POST /user/new")[0].content) == {"user_id": ALICE, "auto_create_key": False}

    def test_the_key_is_sent_with_its_alias_and_user(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        created = gateway.create_user_key(ALICE, None, KEY)
        assert json.loads(proxy.sent("POST /key/generate")[0].content) == {"user_id": ALICE, "key_alias": gateway.alias_for(ALICE), "key": KEY}
        assert (created.key.get_secret_value(), created.alias) == (KEY, gateway.alias_for(ALICE))

    def test_an_existing_user_is_accepted(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.users[ALICE] = {"max_budget": None, "budget_duration": None}
        gateway.create_user_key(ALICE, None, KEY)
        assert len(proxy.keys) == 1

    def test_another_409_raises(self, proxy: _FakeProxy) -> None:
        gateway = _gateway(lambda request: _envelope(409, "Conflict with an ongoing migration"))
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        assert (raised.value.operation, raised.value.status_code) == ("create user", 409)

    def test_a_resent_key_resolves_through_key_info_by_its_hash(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        gateway.create_user_key(ALICE, None, KEY)
        lookups = proxy.sent("GET /key/info")
        assert len(lookups) == 2  # after the first create's 200 and the re-send's 400
        assert all(lookup.url.params["key"] == hashlib.sha256(KEY.encode()).hexdigest() for lookup in lookups)
        assert all(KEY not in str(r.url) for r in proxy.requests)
        assert len(proxy.keys) == 1

    def test_a_concurrent_insert_answering_200_succeeds(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.concurrent = True
        gateway.create_user_key(ALICE, None, KEY)
        gateway.create_user_key(ALICE, None, KEY)
        assert len(proxy.keys) == 1 and len(proxy.sent("GET /key/info")) == 2

    def test_a_200_for_a_key_another_user_holds_raises_without_the_key(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.concurrent = True  # the alias check passes, so the upsert answers 200 and leaves BOB's row as it is
        gateway.create_user_key(BOB, None, KEY)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        error = raised.value
        assert (error.operation, error.status_code) == ("create user key", 200)
        assert "does not hold this key active" in error.detail and KEY not in error.detail

    @pytest.mark.parametrize("held", [{"status": "revoked"}, {"user_id": BOB}])
    def test_a_revoked_or_another_users_key_reraises_the_alias_error(self, gateway: LiteLLMGateway, proxy: _FakeProxy, held: dict[str, str]) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        next(iter(proxy.keys.values())).update(held)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        error = raised.value
        assert (error.operation, error.status_code) == ("create user key", 400)
        assert "already exists" in error.detail and KEY not in error.detail

    def test_a_different_key_under_the_same_alias_raises_naming_the_recovery(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, "sk-ak-another-value")
        assert "revoke the user's key to recover" in raised.value.detail

    def test_another_400_is_raised_without_the_recovery(self) -> None:
        def proxy(request: httpx.Request) -> _FakeProxy:
            if request.url.path == "/user/new":
                return httpx.Response(200, json={})
            if request.url.path == "/key/info":
                return _envelope(404, "Key not found in database", "not_found")
            return _envelope(400, "max_budget must be positive")

        with pytest.raises(GatewayAdminError) as raised:
            _gateway(proxy).create_user_key(ALICE, None, KEY)
        assert raised.value.detail == "max_budget must be positive"

    def test_disabled_custom_keys_name_the_setting(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.custom_keys_off = True
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        assert raised.value.status_code == 403
        assert "general_settings.disable_custom_api_keys" in raised.value.detail

    def test_another_403_is_raised_as_it_is(self) -> None:
        gateway = _gateway(lambda request: httpx.Response(200, json={}) if request.url.path == "/user/new" else _envelope(403, "not an admin"))
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key(ALICE, None, KEY)
        assert raised.value.detail == "not an admin"


class TestBudgets:
    def test_update_budget(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        budget = Budget(max_budget=20, duration="1mo")
        assert gateway.update_budget(ALICE, budget, KEY) == budget
        assert json.loads(proxy.sent("POST /user/update")[0].content) == {"user_id": ALICE, "max_budget": 20, "budget_duration": "1mo"}

    def test_current_budget(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, Budget(max_budget=5, duration="30d"), KEY)
        assert gateway.current_budget(ALICE, KEY) == Budget(max_budget=5, duration="30d")

    def test_no_budget_or_no_user_is_none(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        assert gateway.current_budget(ALICE, KEY) is None
        assert gateway.current_budget(BOB, KEY) is None


class TestRevoke:
    def test_the_key_is_deleted_by_its_alias(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.create_user_key(ALICE, None, KEY)
        gateway.revoke_user_key(ALICE)
        assert json.loads(proxy.sent("POST /key/delete")[0].content) == {"key_aliases": [gateway.alias_for(ALICE)]}
        assert not proxy.keys

    def test_a_key_already_gone_is_fine(self, gateway: LiteLLMGateway) -> None:
        gateway.revoke_user_key(ALICE)

    def test_a_key_is_revoked_by_value_through_its_hash(self, gateway, proxy):
        gateway.create_user_key(ALICE, None, KEY)
        gateway.revoke_key_value(ALICE, KEY)
        sent = proxy.sent("POST /key/delete")[0].content.decode()
        assert json.loads(sent) == {"keys": [hashlib.sha256(KEY.encode()).hexdigest()]} and KEY not in sent
        assert not proxy.keys


class TestFetchUsage:
    def test_the_query_parameters(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.fetch_usage(UsageQuery(user_id=ALICE, session_id="s1", start=START, end=END, limit=7))
        params = dict(proxy.sent("GET /spend/logs/v2")[0].url.params)
        assert params == {
            "user_id": ALICE,
            "session_id": "s1",
            "start_date": "2026-12-01 00:00:00",
            "end_date": "2026-12-08 00:00:00",
            "page": "1",
            "page_size": "7",
            "sort_by": "startTime",
            "sort_order": "asc",
        }

    def test_only_the_filters_given_are_sent(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        gateway.fetch_usage(UsageQuery(session_id="s1", start=START, end=END))
        assert "user_id" not in proxy.sent("GET /spend/logs/v2")[0].url.params

    def test_one_page_per_call_and_the_last_has_no_cursor(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.seed(3)
        first = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END, limit=2))
        assert [r.request_id for r in first.rows] == ["req-0", "req-1"] and first.next_cursor is not None
        second = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END, limit=2, position="2"))
        assert [r.request_id for r in second.rows] == ["req-2"] and second.next_cursor is None
        assert len(proxy.sent("GET /spend/logs/v2")) == 2

    def test_a_request_filter_raises_before_any_call(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        with pytest.raises(UnsupportedCapabilityError):
            gateway.fetch_usage(UsageQuery(user_id=ALICE, request_id="req-1", start=START, end=END))
        assert not proxy.requests

    @pytest.mark.parametrize("position", ["not-a-page", "0", "-1"])
    def test_a_tampered_position_is_a_value_error(self, gateway: LiteLLMGateway, proxy: _FakeProxy, position: str) -> None:
        with pytest.raises(ValueError):
            gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END, position=position))
        assert not proxy.requests

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(200, text="<html>login</html>"),
            httpx.Response(200, json={"data": [{"user": ALICE, "spend": 0.1}], "total_pages": 1}),
            httpx.Response(200, json=["not", "an", "object"]),
            httpx.Response(200, json={}),
            httpx.Response(200, json={"data": []}),
            httpx.Response(200, json={"data": [{"user": ALICE, "spend": "abc", "startTime": START.isoformat()}], "total_pages": 1}),
            httpx.Response(200, json={"data": {}, "total_pages": 1}),
            httpx.Response(200, json={"data": [], "total_pages": 1.5}),
            httpx.Response(200, json={"data": [], "total_pages": -1}),
            httpx.Response(200, json={"data": [], "total_pages": True}),
            httpx.Response(200, json={"data": [], "total_pages": "2"}),
        ],
    )
    def test_an_answer_that_does_not_parse_is_a_usage_retrieval_error(self, answer: httpx.Response) -> None:
        with pytest.raises(UsageRetrievalError) as raised:
            _gateway(lambda request: answer).fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert (raised.value.status_code, raised.value.detail.startswith("unreadable answer")) == (200, True)

    def test_a_failure_is_a_usage_retrieval_error(self) -> None:
        proxy = _FakeProxy()
        proxy.fail_usage = True
        with pytest.raises(UsageRetrievalError) as raised:
            _gateway(proxy).fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END))
        assert raised.value.detail == "database unavailable"

    def test_the_row_mapping(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.seed(1)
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

    def test_rows_outside_the_half_open_window_are_dropped(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        # LiteLLM's bounds are inclusive and whole seconds: it hands back a row at `end` and one just before `start`.
        start = START + timedelta(milliseconds=500)
        proxy.seed(3)
        proxy.rows[0]["startTime"] = START.isoformat()  # in start's second, before start
        proxy.rows[2]["startTime"] = END.isoformat()
        report = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=start, end=END))
        assert [row.request_id for row in report.rows] == ["req-1"] and report.input_tokens == 10

    def test_a_start_time_without_an_offset_is_utc(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.seed(1)
        proxy.rows[0]["startTime"] = "2026-12-01 00:00:00"
        assert gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END)).rows[0].timestamp == START

    def test_a_failed_call_costing_zero_stays_zero_and_metadata_may_be_bare(self, gateway: LiteLLMGateway, proxy: _FakeProxy) -> None:
        proxy.seed(1)
        proxy.rows[0] |= {"spend": 0, "metadata": {}, "model_group": None}
        (row,) = gateway.fetch_usage(UsageQuery(user_id=ALICE, start=START, end=END)).rows
        assert (row.cost, row.agent_id, row.request_id, row.model) == (Decimal(0), None, None, "gpt-4o-mini")


class TestModelCalls:
    def test_route(self, gateway: LiteLLMGateway) -> None:
        assert gateway.route("gpt-4o-mini") == ("litellm_proxy/gpt-4o-mini", "http://litellm.localhost:4000")

    def test_attribution_headers(self, gateway: LiteLLMGateway) -> None:
        headers = gateway.attribution_headers(Attribution(user_id=ALICE, session_id="s1", agent_id="assistant", request_id="req-1"))
        assert headers["x-litellm-session-id"] == "s1"
        assert json.loads(headers["x-litellm-spend-logs-metadata"]) == {"ak_agent_id": "assistant", "ak_request_id": "req-1"}

    def test_only_the_ids_that_are_set_are_sent(self, gateway: LiteLLMGateway) -> None:
        assert gateway.attribution_headers(Attribution(user_id=ALICE, session_id="s1")) == {"x-litellm-session-id": "s1"}
        assert gateway.attribution_headers(Attribution(user_id=ALICE)) == {}

    def test_error_from_reads_the_gateways_message_without_the_sdk_prefix(self, gateway: LiteLLMGateway) -> None:
        relayed = gateway.error_from(_refusal(429))
        assert (relayed.status_code, relayed.message) == (429, BUDGET_MESSAGE)

    def test_an_error_without_a_gateway_body_is_not_the_gateways(self, gateway: LiteLLMGateway) -> None:
        unauthorised = litellm.AuthenticationError(message="no key", model="gpt-4o-mini", llm_provider="litellm_proxy")
        unreachable = litellm.APIConnectionError(message="connection refused", model="gpt-4o-mini", llm_provider="litellm_proxy")
        assert gateway.error_from(unauthorised) is None and gateway.error_from(unreachable) is None

    @pytest.mark.parametrize("duration", ["30d", "1mo", "12h", "2w", "45s", "90m"])
    def test_validate_duration_accepts_litellms_forms(self, gateway: LiteLLMGateway, duration: str) -> None:
        gateway.validate_duration(duration)

    @pytest.mark.parametrize("duration", ["30", "1y", "d30", "30 d", ""])
    def test_validate_duration_refuses_anything_else(self, gateway: LiteLLMGateway, duration: str) -> None:
        with pytest.raises(ValueError):
            gateway.validate_duration(duration)


class TestAdminKey:
    def test_an_empty_admin_key_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LLM_GATEWAY_ADMIN_KEY", raising=False)

        class Empty(SecretProvider):
            def get_secret(self, key: str) -> str | None:
                return None

        config = _CostGatewayConfig(type="litellm", base_url="http://litellm.localhost:4000")
        with pytest.raises(AKConfigError, match="LiteLLM needs an admin key.*LLM_GATEWAY_ADMIN_KEY"):
            LiteLLMGateway(config, secrets=SecretManager(provider=Empty(), cache_ttl=0), transport=httpx.MockTransport(_FakeProxy()))


class TestFactory:
    def _create(self, budget: dict[str, Any] | None = None) -> LiteLLMGateway:
        config = _CostConfig(
            gateway={"type": "litellm", "base_url": "https://litellm.example", "admin_key": ADMIN_KEY},
            budget={"default": budget} if budget else {},
        )
        return LLMGatewayFactory.create(config, transport=httpx.MockTransport(_FakeProxy()))

    def test_litellm_is_built_in(self) -> None:
        assert isinstance(self._create(), LiteLLMGateway)

    def test_a_litellm_duration_passes(self) -> None:
        assert self._create({"max_budget": 10, "duration": "1mo"})

    def test_a_bad_duration_names_the_field(self) -> None:
        with pytest.raises(AKConfigError, match=r"cost\.budget\.default\.duration '1y'"):
            self._create({"max_budget": 10, "duration": "1y"})
