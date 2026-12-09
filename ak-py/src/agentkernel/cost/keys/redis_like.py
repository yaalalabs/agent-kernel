"""Redis-protocol user-key store body, shared by the Redis and Valkey backends.

Layout: one key per user, ``{prefix}{sha256(user_id)}``, holding the ciphertext, with no expiry. The conditional
create is ``SET ... NX``, activation a compare-and-swap script, and a delete ``GETDEL``.
"""

from ...core.util.driver.redis_like import _RedisLikeDriver
from ...identity.credential.store import CredentialCipher
from .store import UserKeyStore


class _RedisLikeUserKeyStore(UserKeyStore):
    """Shared user-key store body for the Redis-protocol backends; the subclasses build the driver."""

    def __init__(self, driver: _RedisLikeDriver, cipher: CredentialCipher | None):
        """
        :param driver: The connection driver, built with the store's prefix and no TTL.
        :param cipher: What records are encrypted with; required, since the store is shared.
        """
        super().__init__(cipher)
        self._driver = driver

    def _read(self, key: str) -> bytes | None:
        held: bytes | None = self._driver.get(self._driver.key(key))
        return held

    def _write_if_absent(self, key: str, data: bytes) -> bool:
        return self._driver.set(self._driver.key(key), data, nx=True)

    def _replace_if(self, key: str, expected: bytes, data: bytes) -> bool:
        return self._driver.set_if_equal(self._driver.key(key), expected, data)

    def _remove(self, key: str) -> bytes | None:
        held: bytes | None = self._driver.getdel(self._driver.key(key))
        return held
