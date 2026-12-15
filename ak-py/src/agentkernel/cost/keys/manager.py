"""Get-or-create for each user's gateway key (#954, spec.md "User keys", design.md decision 9).

The store settles a race before the gateway is called: a process generates a value, keeps it as pending with a
conditional create, and only the process whose value was kept sends it to the gateway. A value reaches the gateway
only after the store holds it, and is marked active only while the store still holds it (a compare-and-swap), so
provisioning never loses a key and never revokes a key it did not just create.
"""

import asyncio
import logging
import secrets
import threading
import time
import weakref

from ...core.util.error_util import GatewayAdminError
from ...identity.errors import CredentialError
from ..gateway.base import LLMGateway
from ..model import Budget, KeyRecord
from .store import UserKeyStore


class UserKeyManager:
    """Hands out each user's gateway key, creating it on the user's first call."""

    _PREFIX = "sk-ak-"  # LiteLLM requires `sk-` and at least 16 characters
    _log = logging.getLogger("ak.cost.keys.manager")

    def __init__(self, gateway: LLMGateway, store: UserKeyStore, default_budget: Budget | None):
        """
        :param gateway: Where keys are created.
        :param store: Where keys are kept, and where a race between processes is settled.
        :param default_budget: The budget a new user's key is created with; None for none.
        """
        self._gateway = gateway
        self._store = store
        self._default_budget = default_budget
        self._keys: dict[str, str] = {}
        self._created: dict[str, float] = {}
        # One lock per user serialises this process's own first calls, from any thread or event loop.
        self._guard = threading.Lock()
        self._locks: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()

    def key_for(self, user_id: str, *, created: bool = False) -> str:
        """
        The user's gateway key, created at the gateway on their first call. May make store and admin calls.

        :param created: Return only a key that is at the gateway. By default, a key another process stored a moment
            ago is returned while that process may still be creating it (a model call retries a first-call 401); with
            this set, this process sends it too, which is idempotent for the same value, before returning it.

        :raises GatewayAdminError: If the gateway refuses the key; the record stays pending and is sent again next time.
        :raises CredentialError: If the stored record does not decrypt.
        """
        key = self._keys.get(user_id)
        if key is not None:
            return key
        with self._lock_for(user_id):
            key = self._keys.get(user_id)
            if key is not None:
                return key
            try:
                return self._provision(user_id, created)
            except GatewayAdminError as e:
                # str(e) is only GatewayAdminError.MESSAGE; the gateway's own detail is in the fields.
                self._log.error(f"Could not provide the gateway key of {user_id}: {e.operation} ({e.status_code}): {e.detail}")
                raise
            except CredentialError as e:
                self._log.error(f"Could not provide the gateway key of {user_id}: {type(e).__name__}: {e}")
                raise

    def _provision(self, user_id: str, created: bool) -> str:
        """``key_for``'s miss, under the user's lock."""
        record = self._store.get(user_id)
        if record is None:
            value = self._PREFIX + secrets.token_urlsafe(32)
            record = self._store.put_if_absent(user_id, KeyRecord(key=value, alias=self._gateway.alias_for(user_id), active=False))
            if record.key.get_secret_value() != value and not created:
                # Another process owns the create. Not cached: if it died, the next call finds the record pending.
                # Timed as a create: the key may not be at the gateway yet, so the first-call 401 retry applies here too.
                self._created[user_id] = time.monotonic()
                return record.key.get_secret_value()
        key = record.key.get_secret_value()
        if record.active:
            # Removes a duplicate a sender that died after the key went active may have left (Agentgateway).
            self._gateway.converge_user_key(user_id, key)
        else:
            try:
                self._gateway.create_user_key(user_id, self._default_budget, key)
            except Exception:
                # The gateway may have stored the key before the call failed (Agentgateway's re-list after its PUT).
                self._revoke_if_lost(user_id, key)
                raise
            if not self._store.mark_active(user_id, key):
                # A forget (or a forget and a new key) in another process landed during the create: the store no
                # longer holds this key, so the gateway must not either. Only this exact value is revoked.
                self._gateway.revoke_key_value(user_id, key)
                raise GatewayAdminError("provision user key", None, "the user's key was forgotten while it was being created; try again")
            self._created[user_id] = time.monotonic()
        self._keys[user_id] = key
        return key

    def _revoke_if_lost(self, user_id: str, key: str) -> None:
        """
        After a failed create: if the store no longer holds ``key`` (another process forgot the user meanwhile), revokes
        that exact value in case the gateway kept it. A key the store still holds stays pending and is sent again next
        time. Best effort: the create's own error is the one raised.
        """
        try:
            held = self._store.get(user_id)
            if held is None or held.key.get_secret_value() != key:
                self._gateway.revoke_key_value(user_id, key)
        except Exception as e:
            detail = f"{e.operation} ({e.status_code}): {e.detail}" if isinstance(e, GatewayAdminError) else f"{type(e).__name__}: {e}"
            self._log.warning(f"Could not clean up the forgotten gateway key of {user_id} after a failed create: {detail}")

    def known_key(self, user_id: str) -> str | None:
        """The user's key if this process or the store already has one; never creates one or calls the gateway."""
        key = self._keys.get(user_id)
        if key is not None:
            return key
        record = self._store.get(user_id)
        return None if record is None else record.key.get_secret_value()

    async def akey_for(self, user_id: str, *, created: bool = False) -> str:
        """``key_for`` for async callers: a cache hit inline (a cached key is at the gateway), a miss on a worker thread."""
        key = self._keys.get(user_id)
        return key if key is not None else await asyncio.to_thread(self.key_for, user_id, created=created)

    def forget(self, user_id: str) -> None:
        """
        Revokes the user's key at the gateway, then deletes the stored record, so the next call creates a fresh key.
        The operator's recovery for a key the gateway rejects.

        Revoke comes first: if it fails, the stored key is kept, so calling ``forget`` again revokes it again before
        deleting. Deleting first would leave the old key at the gateway with nothing to revoke it by, and every new key
        would clash with it. The key the delete removed is then revoked by value: another process may have created
        and activated it between the two steps. A create landing after the delete fails its activation and revokes its
        own key. Other processes keep a key they cached until they restart. Holds the user's lock, so a ``key_for`` of
        this process part-way through a create cannot cache the revoked key afterwards.
        """
        with self._lock_for(user_id):
            try:
                self._gateway.revoke_user_key(user_id)
                removed = self._store.delete(user_id)
                if removed is not None:
                    self._gateway.revoke_key_value(user_id, removed.key.get_secret_value())
            finally:
                self._keys.pop(user_id, None)
                self._created.pop(user_id, None)

    def created_within(self, user_id: str, seconds: float) -> bool:
        """Whether this process created the user's key at the gateway, or found another process creating it, less than
        ``seconds`` ago."""
        created = self._created.get(user_id)
        return created is not None and time.monotonic() - created < seconds

    def _lock_for(self, user_id: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(user_id)
            if lock is None:
                lock = self._locks[user_id] = threading.Lock()
            return lock
