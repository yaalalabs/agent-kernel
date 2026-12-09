"""The LLM gateway contract (#954, spec.md "LLM gateway"): the base's admin client, the factory's checks, and
LLMGatewayContract run over an in-test fake gateway."""

import decimal
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NoReturn

import httpx
import pytest
from pydantic import ValidationError

from agentkernel.core.config import _CostConfig, _CostGatewayConfig
from agentkernel.core.util.error_util import GatewayAdminError, GatewayError
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import GatewayCapabilities, LLMGateway, LLMGatewayFactory, UnsupportedCapabilityError, UsageRetrievalError
from agentkernel.cost.model import Attribution, Budget, ModelUsage, UsageQuery, UsageReport, UserKey
from agentkernel.cost.testing import LLMGatewayContract
from agentkernel.secret import SecretManager, SecretProvider

ADMIN_KEY = "sk-admin-very-secret"
USER_KEY = "sk-ak-user-very-secret"
START = datetime(2026, 12, 1, tzinfo=UTC)
FAKE = f"{__name__}._FakeGateway"


class _Refused(Exception):
    """What a model call raises when the fake gateway refuses it."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code, self.message = status_code, message


class _FakeAdminAPI:
    """An in-memory admin API served over httpx.MockTransport: keys by alias, and usage rows paged by offset."""

    def __init__(self, rows: int = 5, fail: bool = False) -> None:
        self.keys: dict[str, tuple[str, str]] = {}  # alias -> (user_id, key)
        self.rows = [
            {"user_id": "iss|alice", "request_id": f"req-{i}", "cost": "0.01", "tokens": 10, "timestamp": (START + timedelta(minutes=i)).isoformat()}
            for i in range(rows)
        ]
        self.fail = fail
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail:
            return httpx.Response(500, json={"error": {"message": "the database is down"}})
        path = request.url.path
        if request.method == "POST" and path == "/keys":
            body = json.loads(request.content)
            held = self.keys.get(body["alias"])
            if held is not None and held != (body["user_id"], body["key"]):
                return httpx.Response(400, json={"error": f"alias {body['alias']} is taken by {held[1]}"})
            self.keys[body["alias"]] = (body["user_id"], body["key"])
            return httpx.Response(200, json={"alias": body["alias"]})
        if request.method == "DELETE" and path.startswith("/keys/"):
            alias, key = path.removeprefix("/keys/"), request.url.params.get("key")
            if key is not None and self.keys.get(alias, (None, None))[1] != key:
                return httpx.Response(404, json={})  # by value: another key under the alias is left alone
            return httpx.Response(200 if self.keys.pop(alias, None) else 404, json={})
        if request.method == "GET" and path == "/usage":
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            rows = [row for row in self.rows if row["user_id"] == request.url.params["user_id"]]
            return httpx.Response(200, json={"rows": rows[offset : offset + limit], "more": offset + limit < len(rows)})
        return httpx.Response(404, json={"detail": "no such route"})


class _FakeGateway(LLMGateway):
    """Every capability, answered through the base's `_request` against `_FakeAdminAPI`."""

    capabilities = GatewayCapabilities(user_keys=True, user_budgets=True, usage_filters=frozenset({"user", "session", "request"}))

    def route(self, model: str) -> tuple[str, str]:
        return f"fake/{model}", self._config.base_url

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        return {"x-fake-user": attribution.user_id}

    def error_from(self, error: BaseException) -> GatewayError | None:
        return GatewayError(error.status_code, error.message) if isinstance(error, _Refused) else None

    def validate_duration(self, duration: str) -> None:
        if not duration.endswith("d") or not duration[:-1].isdigit():
            raise ValueError("a duration is a number of days, such as 30d")

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        alias = self.alias_for(user_id)
        self._request("create user key", "POST", "/keys", json={"user_id": user_id, "alias": alias, "key": key}, redact=(key,))
        return UserKey(key=key, alias=alias)

    def update_budget(self, user_id: str, budget: Budget, key: str) -> Budget:
        return budget

    def revoke_user_key(self, user_id: str) -> None:
        self._request("revoke user key", "DELETE", f"/keys/{self.alias_for(user_id)}", accept=frozenset({404}))

    def revoke_key_value(self, user_id: str, key: str) -> None:
        self._request("revoke user key", "DELETE", f"/keys/{self.alias_for(user_id)}", params={"key": key}, accept=frozenset({404}), redact=(key,))

    def fetch_usage(self, query: UsageQuery) -> UsageReport:
        offset = int(query.position or 0)
        body = self._request(
            "fetch usage",
            "GET",
            "/usage",
            params={"user_id": query.user_id or "", "offset": offset, "limit": query.limit},
            error=UsageRetrievalError,
        ).json()
        rows = [
            ModelUsage(
                user_id=r["user_id"],
                request_id=r["request_id"],
                input_tokens=r["tokens"],
                cost=Decimal(r["cost"]),
                currency="USD",
                timestamp=r["timestamp"],
            )
            for r in body["rows"]
        ]
        return UsageReport.from_rows(query, "USD", rows, str(offset + len(rows)) if body["more"] else None)


class _BareGateway(LLMGateway):
    """A gateway that declares nothing: model calls only."""

    capabilities = GatewayCapabilities()

    def route(self, model: str) -> tuple[str, str]:
        return model, self._config.base_url

    def attribution_headers(self, attribution: Attribution) -> dict[str, str]:
        return {}

    def error_from(self, error: BaseException) -> GatewayError | None:
        return GatewayError(error.status_code, error.message) if isinstance(error, _Refused) else None


class _NotAGateway:
    pass


class _Vault(SecretProvider):
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get_secret(self, key: str) -> str | None:
        return self.values.get(key)


def _gateway_config(**overrides: Any) -> _CostGatewayConfig:
    return _CostGatewayConfig(**({"type": FAKE, "base_url": "http://gateway.localhost:4000"} | overrides))


def _build(
    gateway_class: type[LLMGateway] = _FakeGateway,
    api: _FakeAdminAPI | Callable[[httpx.Request], httpx.Response] | None = None,
    secrets: SecretManager | None = None,
    **overrides: Any,
) -> LLMGateway:
    return gateway_class(_gateway_config(**overrides), secrets=secrets, transport=httpx.MockTransport(api or _FakeAdminAPI()))


@pytest.fixture
def refusal() -> tuple[BaseException, int, str]:
    return _Refused(429, "budget exceeded"), 429, "budget exceeded"


class TestFakeGatewayContract(LLMGatewayContract):
    @pytest.fixture
    def api(self) -> _FakeAdminAPI:
        return _FakeAdminAPI()

    @pytest.fixture
    def gateway(self, api: _FakeAdminAPI) -> LLMGateway:
        gateway = _build(api=api)
        gateway.api = api  # what live_keys reads
        return gateway

    @pytest.fixture
    def refusal(self, refusal: tuple[BaseException, int, str]) -> tuple[BaseException, int, str]:
        return refusal

    @pytest.fixture
    def usage_query(self) -> UsageQuery:
        return UsageQuery(user_id="iss|alice", start=START, end=START + timedelta(days=1), limit=2)

    @pytest.fixture
    def usage_request_ids(self) -> list[str]:
        return [f"req-{i}" for i in range(5)]

    @pytest.fixture
    def failing_gateway(self) -> LLMGateway:
        return _build(api=_FakeAdminAPI(fail=True))

    def live_keys(self, gateway: LLMGateway, user_id: str) -> int:
        return sum(1 for held_user, _ in gateway.api.keys.values() if held_user == user_id)


class TestBareGatewayContract(LLMGatewayContract):
    @pytest.fixture
    def gateway(self) -> LLMGateway:
        return _build(_BareGateway)

    @pytest.fixture
    def refusal(self, refusal: tuple[BaseException, int, str]) -> tuple[BaseException, int, str]:
        return refusal


class TestGatewayCapabilities:
    def test_they_are_frozen(self) -> None:
        with pytest.raises(ValidationError):
            GatewayCapabilities().user_keys = True

    def test_derive_narrows_and_revalidates(self) -> None:
        full = _FakeGateway.capabilities
        narrowed = full.derive(usage_filters=frozenset())
        assert (narrowed.user_keys, narrowed.usage_filters, full.usage_filters) == (True, frozenset(), _FakeGateway.capabilities.usage_filters)
        with pytest.raises(ValidationError):
            full.derive(usage_filters=frozenset({"tenant"}))

    def test_the_instance_starts_with_the_class_value(self) -> None:
        assert _build().instance_capabilities is _FakeGateway.capabilities


class TestAdminClient:
    def _sent(self, **overrides: Any) -> httpx.Request:
        api = _FakeAdminAPI()
        gateway = _build(api=api, **overrides)
        gateway.revoke_user_key("iss|alice")
        return api.requests[0]

    def test_the_admin_key_is_sent_as_a_bearer(self) -> None:
        assert self._sent(admin_key=ADMIN_KEY).headers["authorization"] == f"Bearer {ADMIN_KEY}"

    def test_an_empty_admin_key_is_read_from_the_named_secret(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("MY_GATEWAY_KEY", raising=False)
        secrets = SecretManager(provider=_Vault({"MY_GATEWAY_KEY": ADMIN_KEY}), cache_ttl=0)
        assert self._sent(admin_key_key="MY_GATEWAY_KEY", secrets=secrets).headers["authorization"] == f"Bearer {ADMIN_KEY}"

    def test_no_key_and_no_secret_sends_no_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LLM_GATEWAY_ADMIN_KEY", raising=False)
        secrets = SecretManager(provider=_Vault({}), cache_ttl=0)
        assert "authorization" not in self._sent(secrets=secrets).headers

    def test_a_gateway_that_takes_no_admin_key_neither_reads_nor_sends_one(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(_FakeGateway, "takes_admin_key", False)
        monkeypatch.setenv("LLM_GATEWAY_ADMIN_KEY", ADMIN_KEY)
        assert "authorization" not in self._sent().headers
        with caplog.at_level(logging.WARNING, logger="ak.cost.gateway"):
            assert "authorization" not in self._sent(admin_key=ADMIN_KEY).headers
        assert "cost.gateway.admin_key is ignored" in caplog.text

    def test_a_malformed_secret_name_is_a_config_error_naming_the_field(self) -> None:
        with pytest.raises(AKConfigError, match="cost.gateway.admin_key_key: 'lower-case'"):
            self._sent(admin_key_key="lower-case")

    def test_the_admin_url_wins_over_the_base_url(self) -> None:
        assert self._sent(admin_url="http://admin.localhost:15000").url.host == "admin.localhost"
        assert self._sent().url.host == "gateway.localhost"

    def test_the_client_keeps_no_cookies(self) -> None:
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"set-cookie": "affinity=alice; Path=/"}, json={})

        gateway = _build(api=answer)
        gateway.revoke_user_key("iss|alice")
        assert not list(gateway._admin.cookies.jar)

    def test_close_closes_the_client(self) -> None:
        gateway = _build()
        gateway.close()
        assert gateway._admin.is_closed

    def test_an_undeclared_operation_raises_on_the_base(self) -> None:
        with pytest.raises(UnsupportedCapabilityError):
            _build(_BareGateway).fetch_usage(UsageQuery(user_id="u", start=START, end=START + timedelta(days=1)))


class TestRaiseForStatus:
    def _fail(self, response: httpx.Response, **overrides: Any) -> GatewayAdminError:
        gateway = _build(api=lambda request: response, admin_key=ADMIN_KEY, **overrides)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key("iss|alice", None, USER_KEY)
        return raised.value

    @pytest.mark.parametrize(
        "body, detail",
        [
            ({"error": {"message": "budget too high"}}, "budget too high"),
            ({"error": "alias taken"}, "alias taken"),
            ({"detail": "not found"}, "not found"),
            ({"unrelated": 1}, "Bad Request"),
        ],
    )
    def test_the_detail_is_the_gateways_message(self, body: dict[str, Any], detail: str) -> None:
        error = self._fail(httpx.Response(400, json=body))
        assert (error.operation, error.status_code, error.detail) == ("create user key", 400, detail)

    def test_a_body_that_is_not_json_gives_its_text(self) -> None:
        assert self._fail(httpx.Response(409, text="DB-backed API keys require llm.policies.apiKey\n")).detail == (
            "DB-backed API keys require llm.policies.apiKey"
        )

    def test_a_long_text_body_is_cut(self) -> None:
        assert len(self._fail(httpx.Response(502, text="x" * 2000)).detail) == 500

    def test_a_long_json_message_is_cut(self) -> None:
        assert len(self._fail(httpx.Response(400, json={"error": {"message": "x" * 2000}})).detail) == 500

    def test_a_key_crossing_the_cut_is_redacted_whole(self) -> None:
        detail = self._fail(httpx.Response(400, text="x" * 480 + ADMIN_KEY + "y" * 100)).detail
        assert detail == "x" * 480 + "***" + "y" * 17
        assert ADMIN_KEY[:5] not in detail

    def test_a_key_inside_another_key_is_redacted_whole(self) -> None:
        user_key = f"sk-ak-{ADMIN_KEY}-tail"
        gateway = _build(api=lambda request: httpx.Response(400, text=f"rejected {user_key} and {ADMIN_KEY}"), admin_key=ADMIN_KEY)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key("iss|alice", None, user_key)
        assert raised.value.detail == "rejected *** and ***"

    def test_an_empty_body_gives_the_reason_phrase(self) -> None:
        assert self._fail(httpx.Response(502)).detail == "Bad Gateway"

    def test_keys_are_redacted_from_the_detail_and_never_in_repr(self) -> None:
        error = self._fail(httpx.Response(400, json={"error": f"key {USER_KEY} rejected for admin {ADMIN_KEY}"}))
        assert error.detail == "key *** rejected for admin ***"
        assert USER_KEY not in repr(error) and ADMIN_KEY not in str(error)

    def test_no_answer_is_an_error_without_a_status(self) -> None:
        def unreachable(request: httpx.Request) -> NoReturn:
            raise httpx.ConnectError(f"cannot reach the gateway with {USER_KEY}", request=request)

        gateway = _build(api=unreachable)
        with pytest.raises(GatewayAdminError) as raised:
            gateway.create_user_key("iss|alice", None, USER_KEY)
        error = raised.value
        assert (error.status_code, USER_KEY in error.detail) == (None, False)
        assert error.detail.startswith("ConnectError")

    @pytest.mark.parametrize("answer", [httpx.Response(500, json={}), None])
    def test_a_usage_read_raises_usage_retrieval_error(self, answer: httpx.Response | None) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            if answer is None:
                raise httpx.ReadTimeout("slow", request=request)
            return answer

        with pytest.raises(UsageRetrievalError) as raised:
            _build(api=respond).fetch_usage(UsageQuery(user_id="u", start=START, end=START + timedelta(days=1)))
        assert raised.value.operation == "fetch usage"

    @pytest.mark.parametrize("raised", [ValueError, KeyError, TypeError, AttributeError, decimal.InvalidOperation])
    def test_an_answer_that_does_not_parse_is_the_gateways_failure(self, raised: type[Exception]) -> None:
        gateway = _build(admin_key=ADMIN_KEY)
        with pytest.raises(UsageRetrievalError) as caught, gateway._reading("fetch usage", 200, UsageRetrievalError):
            raise raised(f"no field in an answer that echoed {ADMIN_KEY}")
        error = caught.value
        assert (error.operation, error.status_code) == ("fetch usage", 200)
        assert error.detail.startswith(f"unreadable answer: {raised.__name__}") and ADMIN_KEY not in error.detail

    def test_an_accepted_status_is_returned(self) -> None:
        gateway = _build(api=lambda request: httpx.Response(404, json={}))
        gateway.revoke_user_key("iss|alice")

    def test_nothing_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.DEBUG, logger="ak.cost"):
            self._fail(httpx.Response(500, json={"error": "down"}))
        assert not caplog.records


class TestFactory:
    def _create(self, budget: dict[str, Any] | None = None, **gateway: Any) -> LLMGateway:
        config = _CostConfig(gateway=_gateway_config(**gateway), budget={"default": budget} if budget else {})
        return LLMGatewayFactory.create(config, transport=httpx.MockTransport(_FakeAdminAPI()))

    def test_a_dotted_path_builds_the_gateway_with_its_own_settings(self) -> None:
        gateway = self._create(region="eu-1")
        assert isinstance(gateway, _FakeGateway) and gateway._config.model_extra == {"region": "eu-1"}

    @pytest.mark.parametrize("gateway_type", ["nope", "no.such.module.Gateway", f"{__name__}._NotAGateway"])
    def test_a_type_that_does_not_resolve_is_a_config_error(self, gateway_type: str) -> None:
        with pytest.raises(AKConfigError):
            self._create(type=gateway_type)

    def test_a_gateway_without_user_keys_is_refused(self) -> None:
        with pytest.raises(AKConfigError, match="cannot create per-user keys"):
            self._create(type=f"{__name__}._BareGateway")

    def test_a_refused_gateway_is_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        closed = []
        monkeypatch.setattr(_BareGateway, "close", lambda self: closed.append(self), raising=False)
        with pytest.raises(AKConfigError):
            self._create(type=f"{__name__}._BareGateway")
        assert len(closed) == 1

    def test_a_default_budget_needs_user_budgets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_FakeGateway, "capabilities", GatewayCapabilities(user_keys=True))
        with pytest.raises(AKConfigError, match="cost.budget.default is set"):
            self._create(budget={"max_budget": 10, "duration": "30d"})

    def test_a_bad_duration_names_the_field(self) -> None:
        with pytest.raises(AKConfigError, match=r"cost\.budget\.default\.duration '1mo'"):
            self._create(budget={"max_budget": 10, "duration": "1mo"})

    def test_a_good_default_budget_passes(self) -> None:
        assert self._create(budget={"max_budget": 10, "duration": "30d"})

    @pytest.mark.parametrize(
        "addresses, warned",
        [
            ({"base_url": "http://gateway.internal:4000"}, True),
            ({"base_url": "https://gateway.internal:4000", "admin_url": "http://admin.internal:15000"}, True),
            ({"base_url": "https://gateway.internal:4000"}, False),
            ({"base_url": "http://localhost:4000"}, False),
            ({"base_url": "http://gateway.internal:4000", "admin_url": "https://admin.internal"}, False),
        ],
    )
    def test_plain_http_to_another_host_warns_once(self, caplog: pytest.LogCaptureFixture, addresses: dict[str, str], warned: bool) -> None:
        with caplog.at_level(logging.WARNING, logger="ak.cost.gateway"):
            self._create(**addresses)
        assert len([r for r in caplog.records if "plain http" in r.getMessage()]) == (1 if warned else 0)
