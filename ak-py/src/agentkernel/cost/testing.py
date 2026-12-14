"""Public testing helpers for LLM gateways (#954).

``LLMGatewayContract`` is a reusable pytest suite asserting what every ``LLMGateway`` must honour, read against the
gateway's own declared capabilities, so the same suite runs over a fake, a mocked admin API and a live gateway.
Subclass it in a test module and override its fixtures; it is deliberately NOT named ``Test*`` so pytest does not
collect it on its own.

This module imports ``pytest``, so it is only meant to be imported from test code and is left out of
``agentkernel.cost``'s exports.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from ..core.util.error_util import GatewayError
from .errors import UnsupportedCapabilityError, UsageRetrievalError
from .gateway.base import LLMGateway
from .model import Attribution, Budget, UsageCursor, UsageQuery

_MAX_PAGES = 50


class LLMGatewayContract:
    """Reusable contract suite for ``LLMGateway`` adapters.

    Subclass in a test module and override the fixtures it needs::

        class TestMyGatewayContract(LLMGatewayContract):
            @pytest.fixture
            def gateway(self):
                return MyGateway(my_config)

    - ``gateway``: always.
    - ``refusal``: always; ``(error, status, message)``, a recorded budget refusal as the model call raises it.
    - ``usage_query`` and ``failing_gateway``: when the gateway declares usage filters.
    - ``usage_request_ids``: optional; the request ids ``usage_query``'s pages return, in order.
    - ``live_keys``: when the gateway declares ``user_keys``.

    A check whose capability the gateway does not declare is skipped.
    """

    @pytest.fixture
    def gateway(self) -> LLMGateway:
        """The gateway under contract; every subclass must override this fixture."""
        raise NotImplementedError("subclasses must override the `gateway` fixture")

    @pytest.fixture
    def refusal(self) -> tuple[BaseException, int, str]:
        """A recorded budget refusal: the error a model call raises, the gateway's status and its message."""
        raise NotImplementedError("subclasses must override the `refusal` fixture")

    @pytest.fixture
    def usage_query(self) -> UsageQuery:
        """A query whose result runs over at least two pages, for a gateway that declares usage filters."""
        raise NotImplementedError("subclasses of a gateway with usage filters must override the `usage_query` fixture")

    @pytest.fixture
    def usage_request_ids(self) -> list[str] | None:
        """The request ids of the rows ``usage_query``'s pages return, in page order; None skips that check."""
        return None

    @pytest.fixture
    def failing_gateway(self) -> LLMGateway:
        """The gateway with an admin API that answers 500, for a gateway that declares usage filters."""
        raise NotImplementedError("subclasses of a gateway with usage filters must override the `failing_gateway` fixture")

    def live_keys(self, gateway: LLMGateway, user_id: str) -> int:
        """How many live keys the gateway holds for the user; override for a gateway that declares ``user_keys``."""
        raise NotImplementedError("subclasses of a gateway with user_keys must override `live_keys`")

    @staticmethod
    def _window() -> dict[str, datetime]:
        end = datetime.now(UTC)
        return {"start": end - timedelta(days=1), "end": end}

    # 1. every undeclared operation raises

    def test_contract_undeclared_key_operations_raise(self, gateway: LLMGateway) -> None:
        if gateway.instance_capabilities.user_keys:
            pytest.skip("the gateway declares user_keys")
        with pytest.raises(UnsupportedCapabilityError):
            gateway.create_user_key("contract|user", None, "sk-ak-contract")
        with pytest.raises(UnsupportedCapabilityError):
            gateway.revoke_user_key("contract|user")

    def test_contract_undeclared_budgets_raise(self, gateway: LLMGateway) -> None:
        if gateway.instance_capabilities.user_budgets:
            pytest.skip("the gateway declares user_budgets")
        with pytest.raises(UnsupportedCapabilityError):
            gateway.update_budget("contract|user", Budget(max_budget=1, duration="30d"), "sk-ak-contract")

    @pytest.mark.parametrize("usage_filter, field", [("user", "user_id"), ("session", "session_id"), ("request", "request_id")])
    def test_contract_an_undeclared_usage_filter_raises(self, gateway: LLMGateway, usage_filter: str, field: str) -> None:
        if usage_filter in gateway.instance_capabilities.usage_filters:
            pytest.skip(f"the gateway declares the {usage_filter} filter")
        with pytest.raises(UnsupportedCapabilityError):
            gateway.fetch_usage(UsageQuery(**{field: "contract-id"}, **self._window()))

    # 2. a failed fetch raises UsageRetrievalError and never returns zero

    def test_contract_a_failed_fetch_raises(self, gateway: LLMGateway, request: pytest.FixtureRequest) -> None:
        filters = gateway.instance_capabilities.usage_filters
        if not filters:
            pytest.skip("the gateway declares no usage filters")
        failing_gateway = request.getfixturevalue("failing_gateway")
        field = {"user": "user_id", "session": "session_id", "request": "request_id"}[sorted(filters)[0]]
        with pytest.raises(UsageRetrievalError):
            failing_gateway.fetch_usage(UsageQuery(**{field: "contract-id"}, **self._window()))

    # 3. a page's cursor returns the next page, and the last page's cursor is None

    def test_contract_pages_follow_the_cursor_to_the_end(self, gateway: LLMGateway, request: pytest.FixtureRequest) -> None:
        if not gateway.instance_capabilities.usage_filters:
            pytest.skip("the gateway declares no usage filters")
        query = request.getfixturevalue("usage_query")
        expected = request.getfixturevalue("usage_request_ids")
        report = gateway.fetch_usage(query)
        rows, pages = list(report.rows), 1
        while report.next_cursor is not None:
            assert pages < _MAX_PAGES, "the cursor never reached the last page"
            cursor = UsageCursor.decode(report.next_cursor)
            assert (cursor.start, cursor.end) == (query.start, query.end), "a cursor must keep the first page's window"
            report = gateway.fetch_usage(query.model_copy(update={"position": cursor.position}))
            rows += report.rows
            pages += 1
        assert pages >= 2, "usage_query must run over at least two pages"
        dumped = [row.model_dump_json() for row in rows]
        assert len(set(dumped)) == len(dumped), "a page repeated a row of an earlier page"
        if expected is not None:
            assert [row.request_id for row in rows] == expected, "each page must return the next rows"

    # 4. re-sending create_user_key with the same value succeeds and leaves one live key

    def test_contract_a_resent_key_succeeds_and_leaves_one_live_key(self, gateway: LLMGateway) -> None:
        if not gateway.instance_capabilities.user_keys:
            pytest.skip("the gateway does not declare user_keys")
        user_id, key = f"contract|{uuid.uuid4().hex}", f"sk-ak-contract-{uuid.uuid4().hex}"
        try:
            first = gateway.create_user_key(user_id, None, key)
            second = gateway.create_user_key(user_id, None, key)
            for created in (first, second):
                assert (created.key.get_secret_value(), created.alias) == (key, gateway.alias_for(user_id))
            assert self.live_keys(gateway, user_id) == 1
        finally:
            gateway.revoke_user_key(user_id)

    # 5. error_from returns the gateway's own message for a recorded refusal

    def test_contract_a_refusal_is_relayed(self, gateway: LLMGateway, refusal: tuple[BaseException, int, str]) -> None:
        error, status, message = refusal
        relayed = gateway.error_from(error)
        assert isinstance(relayed, GatewayError)
        assert (relayed.status_code, relayed.message) == (status, message)

    def test_contract_another_error_is_not_the_gateways(self, gateway: LLMGateway) -> None:
        assert gateway.error_from(ValueError("not from the gateway")) is None

    # 6. the basics

    def test_contract_route(self, gateway: LLMGateway) -> None:
        model, api_base = gateway.route("gpt-4o-mini")
        assert isinstance(model, str) and model and isinstance(api_base, str) and api_base

    def test_contract_attribution_headers_are_strings(self, gateway: LLMGateway) -> None:
        headers = gateway.attribution_headers(Attribution(user_id="iss|u", session_id="s", agent_id="a", request_id="r"))
        assert all(isinstance(name, str) and isinstance(value, str) for name, value in headers.items())

    def test_contract_alias(self, gateway: LLMGateway) -> None:
        alias = gateway.alias_for("https://issuer.example|alice")
        assert re.fullmatch(r"ak-[0-9a-f]{32}", alias)
        assert alias == gateway.alias_for("https://issuer.example|alice") != gateway.alias_for("https://issuer.example|bob")

    def test_contract_a_bad_duration_is_refused(self, gateway: LLMGateway) -> None:
        if not gateway.instance_capabilities.user_budgets:
            pytest.skip("the gateway does not declare user_budgets")
        with pytest.raises(ValueError):
            gateway.validate_duration("not-a-duration")
