"""DynamoDB-backed user-key store. Requires the ``aws`` extra.

Expected table schema:
    Partition Key: ``user_key`` (S)
    Sort Key:      none
    TTL:           none; a user's key is kept until it is deleted

Item layout (one item per user):
    user_key -> sha256(user_id), the partition key
    value    -> the ciphertext (B)

The conditional create is a ``put_item`` on condition that no item has the key, activation one on condition that
``value`` still holds the bytes read, and a delete returns the item it removed. A read is strongly consistent,
since the process that reads a key is often not the one that wrote it a moment earlier.
"""

from ...core.util.driver.dynamodb import DynamoDBDriver
from ...identity.credential.store import CredentialCipher
from .store import UserKeyStore


class DynamoDBUserKeyStore(UserKeyStore):
    """User keys in DynamoDB, encrypted, kept until they are deleted."""

    def __init__(self, table_name: str, cipher: CredentialCipher | None):
        """
        Nothing connects until the first read or write.

        :param table_name: The table, keyed by ``user_key``.
        :param cipher: What records are encrypted with; required.
        """
        super().__init__(cipher)
        self._driver = DynamoDBDriver(table_name=table_name, partition_key="user_key")

    def _read(self, key: str) -> bytes | None:
        item = self._driver.get(key, consistent=True)
        # boto3 hands a binary attribute back as a Binary wrapper, which bytes() unwraps.
        return None if item is None else bytes(item["value"])

    def _write_if_absent(self, key: str, data: bytes) -> bool:
        return self._driver.put_if_absent({"user_key": key, "value": data})

    def _replace_if(self, key: str, expected: bytes, data: bytes) -> bool:
        return self._driver.put_if_equal({"user_key": key, "value": data}, "value", expected)

    def _remove(self, key: str) -> bytes | None:
        item = self._driver.delete(key, return_old=True)
        return None if item is None else bytes(item["value"])
