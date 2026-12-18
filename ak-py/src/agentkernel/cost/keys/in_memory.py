"""In-process user-key store: the default, for development and single-process deployments."""

import logging
import threading
from typing import ClassVar

from ...identity.credential.store import CredentialCipher
from .store import UserKeyStore


class InMemoryUserKeyStore(UserKeyStore):
    """User keys in this process's memory, shared by every instance in the process.

    The one store that may run without an encryption key, since nothing leaves the process: it then keeps records
    as they came and says so once when it is built.
    """

    shared: ClassVar[bool] = False
    _entries: ClassVar[dict[str, bytes]] = {}
    _lock: ClassVar[threading.Lock] = threading.Lock()
    _log = logging.getLogger("ak.cost.keys.in_memory")

    def __init__(self, cipher: CredentialCipher | None = None):
        """
        :param cipher: What records are encrypted with; None keeps them unencrypted in memory.
        """
        super().__init__(cipher)
        if cipher is None:
            self._log.warning(
                "cost.key_store names no encryption_key: user keys are kept unencrypted in this process's memory. "
                "Set one for anything but development"
            )

    def _read(self, key: str) -> bytes | None:
        return self._entries.get(key)

    def _write_if_absent(self, key: str, data: bytes) -> bool:
        with self._lock:
            if key in self._entries:
                return False
            self._entries[key] = data
            return True

    def _replace_if(self, key: str, expected: bytes, data: bytes) -> bool:
        with self._lock:
            if self._entries.get(key) != expected:
                return False
            self._entries[key] = data
            return True

    def _remove(self, key: str) -> bytes | None:
        with self._lock:
            return self._entries.pop(key, None)
