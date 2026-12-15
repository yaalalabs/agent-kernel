"""Shared DynamoDB connection driver."""

import decimal
import time
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr
from boto3.dynamodb.conditions import Key as DDBKey
from botocore.exceptions import ClientError

from .base import BaseDriver


class DynamoDecimalCodec:
    """Converts between JSON numbers and DynamoDB's Decimal-only numeric type.

    boto3 refuses a ``float`` outright — ``Float types are not supported`` — and hands every number
    back as a ``Decimal``. Both halves are needed: converting only on write moves the failure to
    whatever serializes the value afterwards, and a ``Decimal`` is no more JSON-serializable than a
    ``float`` is storable. Round-tripping through here means no consumer ever meets either problem.

    A separate class from the driver because it is a self-contained rule with its own tests, and
    the driver should not grow a second responsibility. It stays in this module because the rule is
    DynamoDB's and nothing else needs it.
    """

    @classmethod
    def to_dynamo(cls, value: Any) -> Any:
        """
        Replace every float in a value with a Decimal, recursively.

        Uses ``Decimal(str(value))`` rather than ``Decimal(value)`` so the stored number matches the
        float's printed form instead of its binary expansion.

        :param value: The value to convert; containers are rebuilt, scalars returned as they are.
        :return: The value with no floats left in it.
        """
        if isinstance(value, float):
            return decimal.Decimal(str(value))
        if isinstance(value, dict):
            return {key: cls.to_dynamo(item) for key, item in value.items()}
        if isinstance(value, list):
            return [cls.to_dynamo(item) for item in value]
        return value

    @classmethod
    def from_dynamo(cls, value: Any) -> Any:
        """
        Replace every Decimal in a value with an int or a float, recursively.

        A Decimal with no fractional part becomes an int, so a count stored as 3 reads back as 3
        rather than 3.0.

        :param value: The value to convert; containers are rebuilt, scalars returned as they are.
        :return: The value with no Decimals left in it.
        """
        if isinstance(value, decimal.Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        if isinstance(value, dict):
            return {key: cls.from_dynamo(item) for key, item in value.items()}
        if isinstance(value, list):
            return [cls.from_dynamo(item) for item in value]
        return value


class DynamoDBDriver(BaseDriver):
    """
    DynamoDB connection driver parameterized by table and key schema.

    Owns the connection lifecycle (lazy boto3 resource + Table + ``.load()``
    existence check, with retry) and a generic item-dict surface; value
    handling and data layout stay in the consuming stores. ``table`` is a
    public part of the driver contract for consumers whose data operations
    exceed the generic surface.
    """

    def __init__(
        self,
        table_name: str,
        partition_key: str,
        sort_key: str | None = None,
        region: str | None = None,
        ttl: int = 0,
    ):
        """
        Initialize the driver. Constructor arguments are trusted; config reading and
        validation happen in the stores.

        :param table_name: DynamoDB table name.
        :param partition_key: Name of the table's partition key attribute.
        :param sort_key: Name of the table's sort key attribute, if any.
        :param region: AWS region name; defaults to the boto3 environment default.
        :param ttl: TTL in seconds; when > 0, :meth:`put` attaches an ``expiry_time``
            attribute (UNIX epoch seconds).
        """
        super().__init__("ak.core.util.driver.dynamodb")
        self._table_name = table_name
        self._partition_key = partition_key
        self._sort_key = sort_key
        self._region = region
        self._ttl = int(ttl) if ttl else 0
        self._table = None

    @property
    def table(self):
        """
        Returns the boto3 DynamoDB Table resource, connecting lazily if needed.

        :return: The DynamoDB Table resource for the configured table name.
        """
        if self._table is None:
            with self._lock:
                if self._table is None:
                    self._connect()
        return self._table

    def _connect(self) -> None:
        """Connects to DynamoDB and resolves the configured table, with retries."""

        def connect():
            self._log.debug("Connecting to DynamoDB resource")
            resource = boto3.resource("dynamodb", region_name=self._region)
            table = resource.Table(self._table_name)
            # lightweight call to ensure table exists/accessible
            table.load()
            self._log.debug("Connected to DynamoDB table %s", self._table_name)
            return table

        self._table = self._connect_with_retries(connect, Exception)

    def _item_key(self, pk_value: Any, sk_value: Any = None) -> dict:
        """Composes the primary-key dict from partition and (optional) sort key values."""
        key = {self._partition_key: pk_value}
        if self._sort_key is not None:
            key[self._sort_key] = sk_value
        return key

    def put(self, item: dict) -> None:
        """
        Put a single item. When TTL is configured (> 0), attaches an ``expiry_time``
        attribute (UNIX epoch seconds) to a copy of the item — the caller's dict is
        never mutated. Floats anywhere in the item become Decimals, which DynamoDB requires;
        the read paths convert them back, so a store never sees either type leak.

        :param item: The complete item dict, including key attributes.
        """
        try:
            self.table.put_item(Item=self._prepared(item))
        except Exception as e:
            self._log.error("Failed to put item into table %s: %s", self._table_name, e)
            raise

    def put_if_absent(self, item: dict) -> bool:
        """
        Put a single item only if no item with its key exists, prepared as :meth:`put` prepares it.

        :param item: The complete item dict, including key attributes.
        :return: True if the item was written, False if an item with its key already exists.
        """
        return self._put_on_condition(item, Attr(self._partition_key).not_exists())

    def put_if_equal(self, item: dict, attribute: str, expected: Any) -> bool:
        """
        Replace a single item only if the stored item's ``attribute`` equals ``expected``, prepared as :meth:`put`
        prepares it: a compare-and-swap. No stored item is no match.

        :param item: The complete item dict, including key attributes.
        :param attribute: The attribute compared.
        :param expected: The value it must hold.
        :return: True if the item was written, False if the stored item is absent or holds another value.
        """
        return self._put_on_condition(item, Attr(attribute).eq(expected))

    def _put_on_condition(self, item: dict, condition: Any) -> bool:
        """``put_item`` on a condition: False when the condition fails, any other error raised."""
        try:
            self.table.put_item(Item=self._prepared(item), ConditionExpression=condition)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            self._log.error("Failed to put item into table %s: %s", self._table_name, e)
            raise
        except Exception as e:
            self._log.error("Failed to put item into table %s: %s", self._table_name, e)
            raise

    def _prepared(self, item: dict) -> dict:
        """A copy of the item with its expiry attached when TTL is configured, and its floats as Decimals."""
        if self._ttl > 0:
            item = dict(item)
            item["expiry_time"] = int(time.time()) + self._ttl
        return DynamoDecimalCodec.to_dynamo(item)

    def get(self, pk_value: Any, sk_value: Any = None, consistent: bool = False) -> dict | None:
        """
        Get a single item by key.

        :param pk_value: Partition key value.
        :param sk_value: Sort key value (required when the table has a sort key).
        :param consistent: Ask for a strongly consistent read, which sees every write that succeeded before it.
            The default eventually consistent read costs half as much and may miss a write made a moment earlier.
        :return: The raw item dict, or None if the item does not exist. Value
            attribute extraction stays in the stores.
        """
        try:
            options = {"ConsistentRead": True} if consistent else {}
            resp = self.table.get_item(Key=self._item_key(pk_value, sk_value), **options)
            return DynamoDecimalCodec.from_dynamo(resp.get("Item"))
        except Exception as e:
            self._log.error("Failed to get item from table %s: %s", self._table_name, e)
            raise

    def delete(self, pk_value: Any, sk_value: Any = None, return_old: bool = False) -> dict | None:
        """
        Delete a single item by key.

        :param pk_value: Partition key value.
        :param sk_value: Sort key value (required when the table has a sort key).
        :param return_old: Return the item as it was before the delete, read in the same step.
        :return: The deleted item when ``return_old`` is set and there was one, else None.
        """
        try:
            if not return_old:
                self.table.delete_item(Key=self._item_key(pk_value, sk_value))
                return None
            resp = self.table.delete_item(Key=self._item_key(pk_value, sk_value), ReturnValues="ALL_OLD")
            return DynamoDecimalCodec.from_dynamo(resp.get("Attributes"))
        except Exception as e:
            self._log.error("Failed to delete item from table %s: %s", self._table_name, e)
            raise

    def query_items(self, pk_value: Any) -> list[dict]:
        """
        Query for all items under a given partition key, following
        ``LastEvaluatedKey`` pagination.

        :param pk_value: Partition key value.
        :return: A list of raw item dicts. Value attribute extraction stays in the stores.
        """
        items: list[dict] = []
        try:
            kwargs = {"KeyConditionExpression": DDBKey(self._partition_key).eq(pk_value)}
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = self.table.query(ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs)
                items.extend(resp.get("Items", []))
        except Exception as e:
            self._log.error("Failed to query items for %s=%s: %s", self._partition_key, pk_value, e)
            raise
        return DynamoDecimalCodec.from_dynamo(items)

    def query_index(self, index_name: str, key_name: str, key_value: Any) -> list[dict]:
        """
        Query a global secondary index by its key, following ``LastEvaluatedKey`` pagination.

        :param index_name: The GSI name.
        :param key_name: The index's partition key attribute name.
        :param key_value: The key value to query for.
        :return: A list of raw item dicts.
        """
        items: list[dict] = []
        try:
            kwargs = {"IndexName": index_name, "KeyConditionExpression": DDBKey(key_name).eq(key_value)}
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = self.table.query(ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs)
                items.extend(resp.get("Items", []))
        except Exception as e:
            self._log.error("Failed to query index %s for %s=%s: %s", index_name, key_name, key_value, e)
            raise
        return DynamoDecimalCodec.from_dynamo(items)

    def query_sort_keys(self, pk_value: Any) -> list[str]:
        """
        Query for all sort key values under a given partition key, following
        ``LastEvaluatedKey`` pagination.

        :param pk_value: Partition key value.
        :return: A list of sort key values stored under the partition key.
        """
        if self._sort_key is None:
            raise ValueError("query_sort_keys requires a sort_key")
        keys: list[str] = []
        try:
            kwargs = {"KeyConditionExpression": DDBKey(self._partition_key).eq(pk_value)}
            resp = self.table.query(**kwargs)
            items = resp.get("Items", [])
            keys.extend([it.get(self._sort_key) for it in items if self._sort_key in it])
            # pagination
            while "LastEvaluatedKey" in resp:
                resp = self.table.query(ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs)
                items = resp.get("Items", [])
                keys.extend([it.get(self._sort_key) for it in items if self._sort_key in it])
        except Exception as e:
            self._log.error("Failed to query keys for %s=%s: %s", self._partition_key, pk_value, e)
            raise
        return keys

    def clear_all(self) -> None:
        """
        Scan the entire table and delete all items.

        Intended for development/test parity with Redis clear by prefix. Use with
        extreme caution in shared environments.
        """
        try:
            names = {"#pk": self._partition_key}
            if self._sort_key is not None:
                names["#sk"] = self._sort_key
            projection = ",".join(names.keys())
            with self.table.batch_writer() as batch:
                resp = self.table.scan(ProjectionExpression=projection, ExpressionAttributeNames=names)
                while True:
                    for it in resp.get("Items", []):
                        batch.delete_item(Key={attr: it[attr] for attr in names.values()})
                    if "LastEvaluatedKey" not in resp:
                        break
                    resp = self.table.scan(
                        ProjectionExpression=projection,
                        ExpressionAttributeNames=names,
                        ExclusiveStartKey=resp["LastEvaluatedKey"],
                    )
        except Exception as e:
            self._log.error("Failed to clear DynamoDB table %s: %s", self._table_name, e)
            raise
