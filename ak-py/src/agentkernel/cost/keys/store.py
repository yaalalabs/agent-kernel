"""The user-key store contract and the factory that picks a backend (#954, spec.md "User keys").

A store keeps one ``KeyRecord`` per user, encrypted as a whole with the credential layer's AES-GCM cipher under
the store key ``sha256(user_id)``, which is bound as associated data so a value copied under another user does
not decrypt. A backend sees only ciphertext and implements four small methods; the conditional create that lets
one key per user win across processes is one of them.
"""

import hashlib
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

from ...core.util.factory import AKConfigError, require_extra, resolve_dotted
from ...identity.credential.store import CredentialCipher
from ...identity.errors import CredentialError
from ..model import KeyRecord

if TYPE_CHECKING:  # pragma: no cover
    from ...core.config import _CostKeyStoreConfig

_ENCRYPTION_KEY_FIELD = "cost.key_store.encryption_key"


class UserKeyStore(ABC):
    """Where each user's gateway key is kept, encrypted.

    ``get`` / ``put_if_absent`` / ``mark_active`` / ``delete`` are the interface; a backend implements ``_read``,
    ``_write_if_absent``, ``_overwrite`` and ``_remove`` over ciphertext. A store shared with other processes
    (``shared``, the default) refuses to be built without a cipher: keys would otherwise sit in plaintext in a database.
    """

    shared: ClassVar[bool] = True
    """Whether what the store holds leaves this process. A shared store requires a cipher."""

    def __init__(self, cipher: CredentialCipher | None):
        """
        :param cipher: What records are encrypted with; None keeps them as they came (a store that is not shared only).
        :raises AKConfigError: If the store is shared and there is no cipher.
        """
        if cipher is None and self.shared:
            raise AKConfigError(
                f"{type(self).__name__} keeps user keys outside this process, so {_ENCRYPTION_KEY_FIELD} must name the "
                "secret holding the key they are encrypted with"
            )
        self._cipher = cipher

    @classmethod
    def from_config(cls, config: "_CostKeyStoreConfig", cipher: CredentialCipher | None) -> "UserKeyStore":
        """
        Builds a bring-your-own store (a dotted-path ``type``). Override it to read settings of your own from
        ``config.model_extra``; the default passes the cipher alone.

        :param config: The ``cost.key_store`` block.
        :param cipher: The cipher built from ``cost.key_store.encryption_key``, or None.
        """
        return cls(cipher)

    @staticmethod
    def store_key(user_id: str) -> str:
        """The key a user's record is kept under: the user id never appears in the store."""
        return hashlib.sha256(user_id.encode()).hexdigest()

    def get(self, user_id: str) -> KeyRecord | None:
        """
        :return: The user's record, or None when there is none.
        :raises CredentialError: If what is stored does not decrypt with this store's key under this user.
        """
        key = self.store_key(user_id)
        held = self._read(key)
        return None if held is None else self._open(key, held)

    def put_if_absent(self, user_id: str, record: KeyRecord) -> KeyRecord:
        """
        Keeps ``record`` unless the user already has one.

        :return: What the store holds afterwards: ``record`` when it was written, else the record that was already there.
        :raises CredentialError: If the record that won is gone by the time it is read back; the caller may try again.
        """
        key = self.store_key(user_id)
        if self._write_if_absent(key, self._seal(key, record)):
            return record
        held = self.get(user_id)
        if held is None:
            raise CredentialError("another process stored this user's key and it was deleted before it could be read")
        return held

    def mark_active(self, user_id: str) -> None:
        """Records that the gateway accepted the user's key. A user with no record, or an active one, is left as is."""
        # shortcut: read-then-overwrite, so a delete racing it can bring the record back; make it conditional if
        # forget and provisioning ever run concurrently for one user.
        held = self.get(user_id)
        if held is not None and not held.active:
            key = self.store_key(user_id)
            self._overwrite(key, self._seal(key, held.model_copy(update={"active": True})))

    def delete(self, user_id: str) -> None:
        """Removes the user's record; a user with none is not an error."""
        self._remove(self.store_key(user_id))

    def _seal(self, key: str, record: KeyRecord) -> bytes:
        data = record.to_plaintext()
        return data if self._cipher is None else self._cipher.encrypt(data, key)

    def _open(self, key: str, held: bytes) -> KeyRecord:
        return KeyRecord.from_plaintext(held if self._cipher is None else self._cipher.decrypt(held, key))

    @abstractmethod
    def _read(self, key: str) -> bytes | None:
        """:return: What is kept under ``key``, or None."""

    @abstractmethod
    def _write_if_absent(self, key: str, data: bytes) -> bool:
        """
        Keeps ``data`` only if nothing is kept under ``key``, in one step no other process can split.

        :return: Whether it was written.
        """

    @abstractmethod
    def _overwrite(self, key: str, data: bytes) -> None:
        """Keeps ``data`` under ``key``, replacing what is there."""

    @abstractmethod
    def _remove(self, key: str) -> None:
        """:param key: The store key; one holding nothing is not an error."""


class UserKeyStoreFactory:
    """Builds the user-key store ``cost.key_store`` selects."""

    BUILTINS: ClassVar[tuple[str, ...]] = ("in_memory", "redis", "valkey", "dynamodb")

    @staticmethod
    def create(config: "_CostKeyStoreConfig") -> UserKeyStore:
        """
        ``type`` is a built-in short name (in_memory, redis, valkey, dynamodb), matched whatever its case, or a dotted
        path to a ``UserKeyStore`` subclass, built through its ``from_config``.

        :param config: The ``cost.key_store`` block.
        :return: The store, not yet connected.
        :raises AKConfigError: If the type is unknown, a shared store has no connection block or no encryption key,
            or the key is unusable.
        :raises ImportError: If a store's client library is not installed, naming the extra that ships it.
        """
        cipher = CredentialCipher.from_secret(config.encryption_key, _ENCRYPTION_KEY_FIELD)
        key = config.type.lower()
        if key == "in_memory":
            from .in_memory import InMemoryUserKeyStore

            return InMemoryUserKeyStore(cipher)
        if key == "redis":
            redis = UserKeyStoreFactory._settings(config, "redis")
            with require_extra("redis", "cost.key_store.type: redis"):
                from .redis import RedisUserKeyStore

            return RedisUserKeyStore(url=redis.url, prefix=redis.prefix, cipher=cipher)
        if key == "valkey":
            valkey = UserKeyStoreFactory._settings(config, "valkey")
            with require_extra("valkey", "cost.key_store.type: valkey"):
                from .valkey import ValkeyUserKeyStore

            return ValkeyUserKeyStore(url=valkey.url, prefix=valkey.prefix, cipher=cipher)
        if key == "dynamodb":
            dynamodb = UserKeyStoreFactory._settings(config, "dynamodb")
            with require_extra("aws", "cost.key_store.type: dynamodb"):
                from .dynamodb import DynamoDBUserKeyStore

            return DynamoDBUserKeyStore(table_name=dynamodb.table_name, cipher=cipher)
        if "." not in config.type:
            raise AKConfigError(
                f"unknown cost.key_store.type '{config.type}'; expected one of {list(UserKeyStoreFactory.BUILTINS)} "
                "or a dotted path to a UserKeyStore subclass"
            )
        own: type[UserKeyStore] = resolve_dotted(config.type, base=UserKeyStore)
        return own.from_config(config, cipher)

    @staticmethod
    def _settings(config: "_CostKeyStoreConfig", backend: str) -> Any:
        """
        :return: The backend's block.
        :raises AKConfigError: If the block is absent.
        """
        settings = getattr(config, backend)
        if settings is None:
            raise AKConfigError(f"cost.key_store.{backend} must be set when cost.key_store.type is '{backend}'")
        return settings
