"""Redis-backed user-key store. Requires the ``redis`` extra."""

from ...core.util.driver.redis import RedisDriver
from ...identity.credential.store import CredentialCipher
from .redis_like import _RedisLikeUserKeyStore


class RedisUserKeyStore(_RedisLikeUserKeyStore):
    """User keys in Redis, encrypted, kept until they are deleted."""

    def __init__(self, url: str, prefix: str, cipher: CredentialCipher | None):
        """
        Nothing connects until the first read or write.

        :param url: The Redis connection URL.
        :param prefix: The key prefix every record sits under.
        :param cipher: What records are encrypted with; required.
        """
        super().__init__(RedisDriver(url=url, prefix=prefix), cipher)
