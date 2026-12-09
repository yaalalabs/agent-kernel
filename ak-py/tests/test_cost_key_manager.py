"""The user-key manager (#954, spec.md "User keys"): get-or-create with the store settling races, and forget."""

import asyncio
import logging
import os
import threading
import uuid

import pytest

from agentkernel.core.util.error_util import GatewayAdminError
from agentkernel.cost import Budget, InMemoryUserKeyStore, KeyRecord, UserKey, UserKeyManager
from agentkernel.cost.keys import manager as manager_module
from agentkernel.identity.credential.store import CredentialCipher

BUDGET = Budget(max_budget=10, duration="30d")


class _FakeGateway:
    """Records the admin calls the manager makes; each can be made to fail."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.fail: set[str] = set()
        self._calls_lock = threading.Lock()

    def alias_for(self, user_id: str) -> str:
        return f"ak-{uuid.uuid5(uuid.NAMESPACE_URL, user_id).hex}"

    def _record(self, name: str, *args) -> None:
        with self._calls_lock:
            self.calls.append((name, *args))
        if name in self.fail:
            raise GatewayAdminError(name, 500, "the gateway is down")

    def create_user_key(self, user_id: str, budget: Budget | None, key: str) -> UserKey:
        self._record("create", user_id, budget, key)
        return UserKey(key=key, alias=self.alias_for(user_id))

    def converge_user_key(self, user_id: str, key: str) -> None:
        self._record("converge", user_id, key)

    def revoke_user_key(self, user_id: str) -> None:
        self._record("revoke", user_id)

    def revoke_key_value(self, user_id: str, key: str) -> None:
        self._record("revoke_value", user_id, key)

    def named(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]


@pytest.fixture
def user() -> str:
    return f"https://issuer.example|{uuid.uuid4().hex}"


@pytest.fixture
def store() -> InMemoryUserKeyStore:
    return InMemoryUserKeyStore(CredentialCipher(os.urandom(CredentialCipher.KEY_BYTES)))


@pytest.fixture
def gateway() -> _FakeGateway:
    return _FakeGateway()


@pytest.fixture
def manager(gateway, store) -> UserKeyManager:
    return UserKeyManager(gateway, store, BUDGET)


class TestProvisioning:
    def test_a_first_call_stores_then_creates_then_marks_active(self, manager, gateway, store, user):
        key = manager.key_for(user)

        assert key.startswith("sk-ak-") and len(key) > 16
        assert gateway.calls == [("create", user, BUDGET, key)]
        held = store.get(user)
        assert (held.key.get_secret_value(), held.alias, held.active) == (key, gateway.alias_for(user), True)

    def test_a_second_call_is_served_from_the_cache(self, manager, gateway, store, user, monkeypatch):
        key = manager.key_for(user)
        monkeypatch.setattr(store, "get", lambda user_id: pytest.fail("the store was read"))

        assert manager.key_for(user) == key and len(gateway.calls) == 1

    def test_no_default_budget_creates_without_one(self, gateway, store, user):
        UserKeyManager(gateway, store, None).key_for(user)
        assert gateway.calls[0][2] is None

    def test_a_pending_record_is_sent_again_and_marked_active(self, manager, gateway, store, user):
        store.put_if_absent(user, KeyRecord(key="sk-ak-pending-value", alias=gateway.alias_for(user), active=False))

        assert manager.key_for(user) == "sk-ak-pending-value"
        assert gateway.calls == [("create", user, BUDGET, "sk-ak-pending-value")]
        assert store.get(user).active

    def test_an_active_record_is_converged_once_per_process(self, manager, gateway, store, user):
        store.put_if_absent(user, KeyRecord(key="sk-ak-active-value", alias=gateway.alias_for(user), active=True))

        assert manager.key_for(user) == manager.key_for(user) == "sk-ak-active-value"
        assert gateway.calls == [("converge", user, "sk-ak-active-value")]

    def test_a_gateway_failure_leaves_the_record_pending_and_it_is_sent_again(self, manager, gateway, store, user):
        gateway.fail.add("create")
        with pytest.raises(GatewayAdminError):
            manager.key_for(user)
        pending = store.get(user)
        assert pending.active is False and not manager.created_within(user, 60)

        gateway.fail.clear()
        assert manager.key_for(user) == pending.key.get_secret_value()
        assert [call[3] for call in gateway.named("create")] == [pending.key.get_secret_value()] * 2
        assert store.get(user).active

    def test_a_gateway_failure_is_logged_with_the_user_id(self, manager, gateway, user, caplog):
        gateway.fail.add("create")
        with caplog.at_level(logging.ERROR, logger="ak.cost.keys.manager"), pytest.raises(GatewayAdminError):
            manager.key_for(user)
        assert f"Could not provide the gateway key of {user}" in caplog.text

    def test_no_provisioning_path_revokes(self, manager, gateway, store, user):
        gateway.fail.add("create")
        with pytest.raises(GatewayAdminError):
            manager.key_for(user)
        gateway.fail.clear()
        manager.key_for(user)
        UserKeyManager(gateway, store, BUDGET).key_for(user)  # another process reads it active
        assert not gateway.named("revoke")


class TestRaces:
    def test_two_processes_store_one_value_and_create_only_it(self, gateway, store, user):
        managers = [UserKeyManager(gateway, store, BUDGET) for _ in range(2)]
        barrier, keys = threading.Barrier(2), [None, None]

        def run(i):
            barrier.wait()
            keys[i] = managers[i].key_for(user)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        stored = store.get(user).key.get_secret_value()
        assert keys[0] == keys[1] == stored
        # The loser may read the pending record and send the same value too: idempotent, and never a second value.
        assert gateway.named("create") and {call[3] for call in gateway.named("create")} == {stored}

    def test_a_lost_race_uses_the_stored_value_and_is_not_cached(self, manager, gateway, store, user, monkeypatch):
        winner = KeyRecord(key="sk-ak-winner-value", alias=gateway.alias_for(user), active=False)
        real_put = store.put_if_absent

        def lose(user_id, record):  # another process stores its value between this one's read and write
            real_put(user_id, winner)
            return real_put(user_id, record)

        monkeypatch.setattr(store, "put_if_absent", lose)

        assert manager.key_for(user) == "sk-ak-winner-value"
        assert not gateway.calls
        assert manager.created_within(user, 10)  # the winner's key may not be at the gateway yet: the 401 retry applies
        monkeypatch.undo()
        # The winner died before creating it: the next call finds the record pending and sends it.
        assert manager.key_for(user) == "sk-ak-winner-value"
        assert gateway.calls == [("create", user, BUDGET, "sk-ak-winner-value")]

    def test_a_lost_race_asked_for_a_created_key_sends_the_stored_value(self, manager, gateway, store, user, monkeypatch):
        winner = KeyRecord(key="sk-ak-winner-value", alias=gateway.alias_for(user), active=False)
        real_put = store.put_if_absent

        def lose(user_id, record):
            real_put(user_id, winner)
            return real_put(user_id, record)

        monkeypatch.setattr(store, "put_if_absent", lose)

        assert manager.key_for(user, created=True) == "sk-ak-winner-value"
        assert gateway.calls == [("create", user, BUDGET, "sk-ak-winner-value")]
        assert store.get(user).active and manager._keys[user] == "sk-ak-winner-value"

    def test_one_process_creates_once_however_many_threads_ask(self, manager, gateway, user):
        barrier, keys = threading.Barrier(8), []

        def run():
            barrier.wait()
            keys.append(manager.key_for(user))

        threads = [threading.Thread(target=run) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(set(keys)) == 1 and len(gateway.named("create")) == 1


class TestForget:
    def test_it_revokes_then_deletes_and_the_next_call_makes_a_new_key(self, manager, gateway, store, user):
        old = manager.key_for(user)
        manager.forget(user)

        # The alias first; then, after the delete, the value it removed (another process may have just activated it).
        assert gateway.calls[-2:] == [("revoke", user), ("revoke_value", user, old)] and store.get(user) is None
        new = manager.key_for(user)
        assert new != old and gateway.calls[-1] == ("create", user, BUDGET, new)

    def test_a_failed_revoke_keeps_the_stored_key_and_a_second_forget_completes(self, manager, gateway, store, user):
        key = manager.key_for(user)
        gateway.fail.add("revoke")
        with pytest.raises(GatewayAdminError):
            manager.forget(user)

        assert store.get(user).key.get_secret_value() == key
        assert user not in manager._keys and not manager.created_within(user, 60)

        gateway.fail.clear()
        manager.forget(user)
        assert store.get(user) is None and len(gateway.named("revoke")) == 2

    def test_it_waits_for_a_create_in_progress_so_no_revoked_key_is_cached(self, manager, gateway, store, user):
        created, release = threading.Event(), threading.Event()
        real_create = gateway.create_user_key

        def slow_create(*args):
            created.set()
            release.wait(5)
            return real_create(*args)

        gateway.create_user_key = slow_create
        provisioning = threading.Thread(target=manager.key_for, args=(user,))
        provisioning.start()
        assert created.wait(5)
        reached, lock_for = threading.Event(), manager._lock_for

        def lock_for_reached(user_id):
            lock = lock_for(user_id)
            reached.set()  # forget is about to wait on the user's lock
            return lock

        manager._lock_for = lock_for_reached
        forgetting = threading.Thread(target=manager.forget, args=(user,))
        forgetting.start()
        assert reached.wait(5)
        forgetting.join(0.2)
        assert forgetting.is_alive() and not gateway.named("revoke")  # held on the user's lock

        release.set()
        provisioning.join(5)
        forgetting.join(5)
        assert [call[0] for call in gateway.calls] == ["create", "revoke", "revoke_value"]
        assert user not in manager._keys and store.get(user) is None


class TestCreatedWithin:
    def test_it_is_true_just_after_a_create_and_false_once_the_window_passes(self, manager, user, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(manager_module.time, "monotonic", lambda: now[0])
        manager.key_for(user)

        assert manager.created_within(user, 10)
        now[0] += 10
        assert not manager.created_within(user, 10)

    def test_a_key_read_as_active_was_not_created_here(self, manager, gateway, store, user):
        store.put_if_absent(user, KeyRecord(key="sk-ak-active-value", alias=gateway.alias_for(user), active=True))
        manager.key_for(user)
        assert not manager.created_within(user, 60)


class TestAsync:
    def test_a_cache_hit_needs_no_thread(self, manager, user, monkeypatch):
        key = manager.key_for(user)
        monkeypatch.setattr(manager_module.asyncio, "to_thread", lambda *a: pytest.fail("a thread was used"))
        assert asyncio.run(manager.akey_for(user)) == key

    def test_a_miss_runs_on_a_worker_thread(self, manager, gateway, user):
        loop_thread = threading.get_ident()
        seen = []
        real_create = gateway.create_user_key
        gateway.create_user_key = lambda *args: (seen.append(threading.get_ident()), real_create(*args))[1]

        key = asyncio.run(manager.akey_for(user))

        assert key.startswith("sk-ak-") and seen and seen[0] != loop_thread


class TestKnownKey:
    def test_an_unknown_user_has_none(self, manager, gateway, user):
        assert manager.known_key(user) is None and not gateway.calls

    def test_a_stored_key_is_read_without_provisioning(self, manager, gateway, store, user):
        store.put_if_absent(user, KeyRecord(key="sk-ak-stored-value", alias=gateway.alias_for(user), active=False))
        assert manager.known_key(user) == "sk-ak-stored-value" and not gateway.calls

    def test_a_cached_key_is_returned(self, manager, store, user, monkeypatch):
        key = manager.key_for(user)
        monkeypatch.setattr(store, "get", lambda user_id: pytest.fail("the store was read"))
        assert manager.known_key(user) == key


class TestForgetDuringACreate:
    """Another process forgets the user after this one stored its pending key and before it creates it at the gateway
    (CodeRabbit, #1072). This process's create then lands on a user the store no longer holds it for."""

    def _before_create(self, gateway, interference) -> dict:
        real_create, mine = gateway.create_user_key, {}

        def create(user_id, budget, key):
            if not mine:
                mine["key"] = key
                interference()
            return real_create(user_id, budget, key)

        gateway.create_user_key = create
        return mine

    def test_the_created_key_is_revoked_by_value_and_nothing_is_cached(self, manager, gateway, store, user):
        mine = self._before_create(gateway, lambda: UserKeyManager(gateway, store, BUDGET).forget(user))

        with pytest.raises(GatewayAdminError) as raised:
            manager.key_for(user)

        assert "forgotten while it was being created" in raised.value.detail
        created = gateway.calls.index(("create", user, BUDGET, mine["key"]))
        assert gateway.calls[created + 1 :] == [("revoke_value", user, mine["key"])]  # this process cleans up its own
        assert user not in manager._keys and store.get(user) is None
        new = manager.key_for(user)
        assert new != mine["key"] and store.get(user).active

    def test_a_create_that_fails_after_the_gateway_kept_the_key_revokes_it(self, manager, gateway, store, user):
        # Agentgateway's PUT succeeds, then its re-list fails: the key is at the gateway, but the call raises.
        def forget_then_fail_after_the_put():
            UserKeyManager(gateway, store, BUDGET).forget(user)
            gateway.fail.add("create")

        mine = self._before_create(gateway, forget_then_fail_after_the_put)

        with pytest.raises(GatewayAdminError) as raised:
            manager.key_for(user)

        assert raised.value.operation == "create"  # the create's own error, not the cleanup's
        created = gateway.calls.index(("create", user, BUDGET, mine["key"]))
        assert gateway.calls[created + 1 :] == [("revoke_value", user, mine["key"])]
        assert user not in manager._keys and store.get(user) is None

    def test_a_failed_create_of_a_key_still_stored_stays_pending(self, manager, gateway, store, user):
        gateway.fail.add("create")
        with pytest.raises(GatewayAdminError):
            manager.key_for(user)
        assert not gateway.named("revoke_value") and store.get(user).active is False

    def test_a_failed_cleanup_is_logged_and_the_create_error_raised(self, manager, gateway, store, user, caplog):
        def forget_then_fail():
            UserKeyManager(gateway, store, BUDGET).forget(user)
            gateway.fail.update({"create", "revoke_value"})

        self._before_create(gateway, forget_then_fail)
        with caplog.at_level(logging.WARNING, logger=manager._log.name), pytest.raises(GatewayAdminError) as raised:
            manager.key_for(user)
        assert raised.value.operation == "create" and "Could not clean up the forgotten gateway key" in caplog.text

    def test_a_key_another_process_made_meanwhile_survives(self, manager, gateway, store, user):
        others = {}

        def forget_and_provision_again():
            UserKeyManager(gateway, store, BUDGET).forget(user)
            others["key"] = UserKeyManager(gateway, store, BUDGET).key_for(user)

        mine = self._before_create(gateway, forget_and_provision_again)

        with pytest.raises(GatewayAdminError):
            manager.key_for(user)

        created = gateway.calls.index(("create", user, BUDGET, mine["key"]))
        assert gateway.calls[created + 1 :] == [("revoke_value", user, mine["key"])]
        assert others["key"] not in [call[2] for call in gateway.named("revoke_value")]
        held = store.get(user)
        assert (held.key.get_secret_value(), held.active) == (others["key"], True)


class TestErrorLog:
    def test_a_gateway_failure_is_logged_with_its_operation_status_and_detail(self, manager, gateway, user, caplog):
        gateway.fail.add("create")
        with caplog.at_level(logging.ERROR, logger=manager._log.name), pytest.raises(GatewayAdminError):
            manager.key_for(user)
        assert f"Could not provide the gateway key of {user}: create (500): the gateway is down" in caplog.text
