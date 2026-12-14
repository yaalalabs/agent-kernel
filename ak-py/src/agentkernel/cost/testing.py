"""Public testing helpers for cost management (#954).

``LLMGatewayContract`` is a reusable pytest suite asserting what every ``LLMGateway`` must honour, read against the
gateway's own declared capabilities, so the same suite runs over a fake, a mocked admin API and a live gateway.
``UserKeyStoreContract`` does the same for a ``UserKeyStore`` backend, and ``BudgetChangeAuthorizerContract`` for a
``BudgetChangeAuthorizer``. Subclass one in a test module and override its fixtures; none is named ``Test*``, so
pytest does not collect it on its own.

This module imports ``pytest``, so it is only meant to be imported from test code and is left out of
``agentkernel.cost``'s exports.
"""

import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from ..core.model import Principal
from ..core.util.error_util import GatewayError
from ..identity.authz.base import Decision
from ..identity.credential.store import CredentialCipher
from ..identity.errors import CredentialError
from .budget import BudgetChangeAuthorizer
from .errors import UnsupportedCapabilityError, UsageRetrievalError
from .gateway.base import LLMGateway
from .keys.store import UserKeyStore
from .model import Attribution, Budget, BudgetChange, KeyRecord, UsageCursor, UsageQuery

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

    def test_contract_revoke_key_value_revokes_only_that_key(self, gateway: LLMGateway) -> None:
        if not gateway.instance_capabilities.user_keys:
            pytest.skip("the gateway does not declare user_keys")
        user_id, key = f"contract|{uuid.uuid4().hex}", f"sk-ak-contract-{uuid.uuid4().hex}"
        try:
            gateway.create_user_key(user_id, None, key)
            gateway.revoke_key_value(user_id, f"sk-ak-contract-{uuid.uuid4().hex}")
            assert self.live_keys(gateway, user_id) == 1
            gateway.revoke_key_value(user_id, key)
            assert self.live_keys(gateway, user_id) == 0
            gateway.revoke_key_value(user_id, key)  # already gone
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


class UserKeyStoreContract:
    """Reusable contract suite for ``UserKeyStore`` backends.

    Subclass in a backend's tests and override ``make_store``: a function taking a ``CredentialCipher`` and returning a
    store over the same backend on every call, so a second store can read, or fail to read, what the first wrote. Every
    check uses a fresh user id, so a backend needs no clearing between checks.
    """

    @pytest.fixture
    def make_store(self) -> Callable[[CredentialCipher], UserKeyStore]:
        raise NotImplementedError("override make_store in the backend's test class")

    @pytest.fixture
    def cipher(self) -> CredentialCipher:
        return CredentialCipher(os.urandom(CredentialCipher.KEY_BYTES))

    @pytest.fixture
    def store(self, make_store: Callable[[CredentialCipher], UserKeyStore], cipher: CredentialCipher) -> UserKeyStore:
        return make_store(cipher)

    @staticmethod
    def _user() -> str:
        return f"https://issuer.example|{uuid.uuid4().hex}"

    @staticmethod
    def _record(active: bool = False) -> KeyRecord:
        return KeyRecord(key=f"sk-ak-contract-{uuid.uuid4().hex}", alias=f"ak-{uuid.uuid4().hex}", active=active)

    def test_contract_an_unknown_user_has_no_record(self, store: UserKeyStore) -> None:
        assert store.get(self._user()) is None

    def test_contract_a_record_reads_back_with_its_real_key(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record()
        assert store.put_if_absent(user, record) == record
        held = store.get(user)
        assert (held.key.get_secret_value(), held.alias, held.active) == (record.key.get_secret_value(), record.alias, False)

    def test_contract_the_stored_value_holds_neither_the_key_nor_the_alias(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record()
        store.put_if_absent(user, record)
        stored = store._read(store.store_key(user))
        assert record.key.get_secret_value().encode() not in stored and record.alias.encode() not in stored
        assert user.encode() not in store.store_key(user).encode()

    def test_contract_the_first_record_wins(self, store: UserKeyStore) -> None:
        user, first, second = self._user(), self._record(), self._record()
        store.put_if_absent(user, first)
        won = store.put_if_absent(user, second)
        assert won.key.get_secret_value() == first.key.get_secret_value()
        assert store.get(user).key.get_secret_value() == first.key.get_secret_value()

    def test_contract_mark_active_keeps_the_key(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record()
        store.put_if_absent(user, record)
        assert store.mark_active(user, record.key.get_secret_value())
        held = store.get(user)
        assert (held.key.get_secret_value(), held.active) == (record.key.get_secret_value(), True)

    def test_contract_mark_active_leaves_an_unknown_user_without_a_record(self, store: UserKeyStore) -> None:
        user = self._user()
        assert not store.mark_active(user, "sk-ak-never-stored")
        assert store.get(user) is None

    def test_contract_a_record_copied_to_another_user_does_not_decrypt(self, store: UserKeyStore) -> None:
        alice, bob = self._user(), self._user()
        store.put_if_absent(alice, self._record())
        store._write_if_absent(store.store_key(bob), store._read(store.store_key(alice)))
        with pytest.raises(CredentialError):
            store.get(bob)

    def test_contract_a_changed_byte_is_detected(self, store: UserKeyStore) -> None:
        user = self._user()
        store.put_if_absent(user, self._record())
        stored = bytearray(store._read(store.store_key(user)))
        stored[-1] ^= 0x01
        assert store._replace_if(store.store_key(user), store._read(store.store_key(user)), bytes(stored))
        with pytest.raises(CredentialError):
            store.get(user)

    def test_contract_another_key_cannot_read_it(self, make_store: Callable[[CredentialCipher], UserKeyStore], store: UserKeyStore) -> None:
        user = self._user()
        store.put_if_absent(user, self._record())
        with pytest.raises(CredentialError):
            make_store(CredentialCipher(os.urandom(CredentialCipher.KEY_BYTES))).get(user)

    def test_contract_delete_removes_the_record_and_returns_it(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record()
        store.put_if_absent(user, record)
        removed = store.delete(user)
        assert removed is not None and removed.key.get_secret_value() == record.key.get_secret_value()
        assert store.get(user) is None and store.delete(self._user()) is None

    def test_contract_mark_active_is_true_for_a_key_already_active(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record(active=True)
        store.put_if_absent(user, record)
        assert store.mark_active(user, record.key.get_secret_value())

    def test_contract_mark_active_refuses_another_key(self, store: UserKeyStore) -> None:
        user, record = self._user(), self._record()
        store.put_if_absent(user, record)
        assert not store.mark_active(user, "sk-ak-another-value")
        assert store.get(user).active is False

    def test_contract_a_delete_during_activation_is_not_undone(self, store: UserKeyStore, monkeypatch: pytest.MonkeyPatch) -> None:
        user, record = self._user(), self._record()
        store.put_if_absent(user, record)
        read = store._read

        def read_then_forget(key: str) -> bytes | None:
            held = read(key)
            monkeypatch.setattr(store, "_read", read)
            store.delete(user)  # another process forgets the user between the read and the write
            return held

        monkeypatch.setattr(store, "_read", read_then_forget)
        assert not store.mark_active(user, record.key.get_secret_value())
        assert store.get(user) is None

    def test_contract_a_record_replaced_during_activation_is_not_overwritten(self, store: UserKeyStore, monkeypatch: pytest.MonkeyPatch) -> None:
        user, first, second = self._user(), self._record(), self._record()
        store.put_if_absent(user, first)
        read = store._read

        def read_then_replace(key: str) -> bytes | None:
            held = read(key)
            monkeypatch.setattr(store, "_read", read)
            store.delete(user)
            store.put_if_absent(user, second)  # forgotten and given a new key between the read and the write
            return held

        monkeypatch.setattr(store, "_read", read_then_replace)
        assert not store.mark_active(user, first.key.get_secret_value())
        held = store.get(user)
        assert (held.key.get_secret_value(), held.active) == (second.key.get_secret_value(), False)


class BudgetChangeAuthorizerContract:
    """Reusable contract suite for ``BudgetChangeAuthorizer`` implementations.

    Subclass in a test module and override ``authorizer``, plus ``allowed_change`` and ``refused_change``: a change
    the rule allows for ``principal``, and one it refuses. An authorizer that allows nothing returns None from
    ``allowed_change``, and the check that needs it is skipped.
    """

    @pytest.fixture
    def authorizer(self) -> BudgetChangeAuthorizer:
        raise NotImplementedError("override the `authorizer` fixture")

    @pytest.fixture
    def principal(self) -> Principal:
        return Principal(subject="alice", provider="static", namespace="static")

    @pytest.fixture
    def allowed_change(self) -> BudgetChange | None:
        raise NotImplementedError("override the `allowed_change` fixture, or return None if the rule allows nothing")

    @pytest.fixture
    def refused_change(self) -> BudgetChange:
        raise NotImplementedError("override the `refused_change` fixture")

    @pytest.mark.asyncio
    async def test_contract_every_change_gets_a_decision(
        self,
        authorizer: BudgetChangeAuthorizer,
        principal: Principal,
        allowed_change: BudgetChange | None,
        refused_change: BudgetChange,
    ) -> None:
        changes = [change for change in (allowed_change, refused_change) if change is not None]
        for change in changes + [change.model_copy(update={"current": None}) for change in changes]:
            assert isinstance(await authorizer.authorize(principal, change), Decision)

    @pytest.mark.asyncio
    async def test_contract_the_allowed_change_is_allowed(
        self, authorizer: BudgetChangeAuthorizer, principal: Principal, allowed_change: BudgetChange | None
    ) -> None:
        if allowed_change is None:
            pytest.skip("the authorizer allows no change")
        assert (await authorizer.authorize(principal, allowed_change)).allowed

    @pytest.mark.asyncio
    async def test_contract_a_refusal_says_why(self, authorizer: BudgetChangeAuthorizer, principal: Principal, refused_change: BudgetChange) -> None:
        decision = await authorizer.authorize(principal, refused_change)
        assert not decision.allowed and decision.reason

    @pytest.mark.asyncio
    async def test_contract_the_change_is_left_as_it_was(
        self, authorizer: BudgetChangeAuthorizer, principal: Principal, refused_change: BudgetChange
    ) -> None:
        before = refused_change.model_dump()
        await authorizer.authorize(principal, refused_change)
        assert refused_change.model_dump() == before
