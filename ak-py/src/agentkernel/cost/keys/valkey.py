"""Valkey-backed user-key store. Requires the ``valkey`` extra."""

from ...core.util.driver.valkey import ValkeyDriver
from ...identity.credential.store import CredentialCipher
from .redis_like import _RedisLikeUserKeyStore


class ValkeyUserKeyStore(_RedisLikeUserKeyStore):
    """User keys in Valkey, encrypted, kept until they are deleted."""

    def __init__(self, url: str, prefix: str, cipher: CredentialCipher | None):
        """
        Nothing connects until the first read or write.

        :param url: The Valkey connection URL.
        :param prefix: The key prefix every record sits under.
        :param cipher: What records are encrypted with; required.
        """
        super().__init__(ValkeyDriver(url=url, prefix=prefix), cipher)
