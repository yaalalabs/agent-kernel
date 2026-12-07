import logging

from boto3.dynamodb.types import Binary

from ..base import Session
from ..config import AKConfig
from ..util.driver.dynamodb import DynamoDBDriver
from ..util.factory import AKConfigError
from .base import SessionCache, SessionStore, WSConnectionStore
from .serde import BinarySerde


class DynamoDBSessionStore(SessionStore):
    """
    DynamoDB-backed implementation of SessionStore.
    Table schema uses:
      - session_id: partition key (string)
      - key: sort key (string)
      - value: binary attribute (serialized using BinarySerde)
    """

    def __init__(self, cache: SessionCache = None):
        """
        Initialize the DynamoDB-backed SessionStore.

        Prepares the serializer and a DynamoDB driver that encapsulates access
        to the configured table.

        :param cache: An optional SessionCache instance for in-memory caching of sessions.
        """
        self._log = logging.getLogger("ak.core.session.dynamodb")
        self._serde = BinarySerde()
        cfg = AKConfig.get().session.dynamodb
        if cfg is None or not cfg.table_name:
            raise ValueError("AKConfig.session.dynamodb.table_name must be set to use DynamoDBSessionStore")
        self._driver = DynamoDBDriver(table_name=cfg.table_name, partition_key="session_id", sort_key="key", ttl=cfg.ttl)
        self._cache = cache

    def load(self, session_id: str, strict: bool = False) -> Session:
        """
        Load a session by its unique identifier.

        Reads all keys for the session from DynamoDB and reconstructs a Session
        by deserializing each value via BinarySerde.

        :param session_id: Unique identifier for the session.
        :param strict: If True, raises a KeyError if the session is not found.
        :return: The populated Session, or a new Session if not found and strict is False.
        """
        self._log.debug(f"Loading dynamodb session with ID {session_id}")
        if self._cache:
            session = self._cache.get(session_id)
            if session:
                self._log.debug(f"Session {session_id} found in cache")
                return session
        keys = self._driver.query_sort_keys(session_id)
        if not keys:
            if strict:
                raise KeyError(f"Session {session_id} not found")
            self._log.warning("Session %s not found, creating new session", session_id)
            return self.new(session_id)

        # Rebuilt in one step: `from_stored` takes the keys `set` refuses, and reads the entries as a whole.
        stored = {}
        for k in keys:
            item = self._driver.get(session_id, k)
            payload = self._unwrap(item)
            if payload is None:
                continue
            stored[k] = self._serde.loads(payload)
        session = Session.from_stored(session_id, stored)
        if self._cache:
            self._cache.set(session)
        return session

    @staticmethod
    def _unwrap(item) -> bytes:
        """Extract the raw bytes payload from an item's value attribute, unwrapping
        boto3 Binary objects."""
        if not item:
            return None
        val = item.get("value")
        # boto3 Binary objects expose .value or are bytes-like
        if hasattr(val, "value"):
            return val.value
        return val

    def new(self, session_id: str) -> Session:
        """
        Initialize a new, empty Session instance

        :param session_id: Unique identifier for the session.
        :return: A new Session instance for the provided identifier.
        """
        self._log.debug("Creating new session with ID %s", session_id)
        session = Session(session_id)
        if self._cache:
            self._cache.set(session)
        return session

    def store(self, session: Session) -> None:
        """
        Persist all session key/value pairs as individual DynamoDB items.
        :param session: The session to persist.
        """
        for key, value in session.get_all(volatile=False):
            payload = self._serde.dumps(value)
            self._driver.put({"session_id": session.id, "key": key, "value": Binary(payload)})
        if self._cache:
            self._cache.set(session)

    def clear(self) -> None:
        """
        Clear all items from the configured DynamoDB table.

        This is a destructive operation intended for development/testing only.
        """
        self._driver.clear_all()
        if self._cache:
            self._cache.clear()

    def get_connection_store(self) -> WSConnectionStore:
        """
        The WebSocket gateway's connection store on an EXISTING DynamoDB connections table
        (spec #495 §9): the store never creates it.

        The table is named by ``session.connection_store.table_name`` and uses the same schema
        as the AWS deployment adapters' connections table (``websocket_api.connection_table``),
        so one table can serve both: partition key ``user_id``, sort key ``connection_id``, a
        ``connection_id-index`` GSI on ``connection_id``, and DynamoDB TTL enabled on the
        ``expiry_time`` attribute.

        :raises AKConfigError: When ``session.connection_store.table_name`` is not configured.
        """
        connection_cfg = AKConfig.get().session.connection_store
        if not connection_cfg.table_name:
            raise AKConfigError(
                "dynamodb sessions need session.connection_store.table_name for WebSocket modes: an existing "
                "table with partition key 'user_id', sort key 'connection_id', a 'connection_id-index' GSI, "
                "and TTL on 'expiry_time'"
            )
        return DynamoDBWSConnectionStore(
            DynamoDBDriver(
                table_name=connection_cfg.table_name,
                partition_key="user_id",
                sort_key="connection_id",
                ttl=int(connection_cfg.ttl),
            )
        )


class DynamoDBWSConnectionStore(WSConnectionStore):
    """:class:`WSConnectionStore` over an existing DynamoDB connections table.

    Item shape: ``{user_id, connection_id, endpoint, expiry_time}``; the driver stamps
    ``expiry_time`` on every put. Reverse lookups go through the ``connection_id-index`` GSI,
    the way the AWS deployment adapters' connection store resolves users from connections.
    """

    CONNECTION_ID_INDEX = "connection_id-index"

    _log = logging.getLogger("ak.core.session.dynamodb_ws_connection_store")

    def __init__(self, driver: DynamoDBDriver):
        """:param driver: a driver on the connections table (pk ``user_id``, sk ``connection_id``)."""
        self._driver = driver

    def add_connection(self, user_id: str, connection_id: str, endpoint: str) -> None:
        self._driver.put({"user_id": user_id, "connection_id": connection_id, "endpoint": endpoint})

    def get_connections(self, user_id: str) -> list[str]:
        return list(self.get_endpoints(user_id))

    def get_endpoints(self, user_id: str) -> dict[str, str]:
        return {item["connection_id"]: item.get("endpoint", "") for item in self._driver.query_items(user_id)}

    def get_endpoint(self, connection_id: str) -> str | None:
        item = self._reverse_item(connection_id)
        return item.get("endpoint") if item else None

    def get_user_id(self, connection_id: str) -> str | None:
        item = self._reverse_item(connection_id)
        return item.get("user_id") if item else None

    def delete_connection(self, user_id: str, connection_id: str) -> None:
        self._driver.delete(user_id, connection_id)

    def _reverse_item(self, connection_id: str) -> dict | None:
        items = self._driver.query_index(self.CONNECTION_ID_INDEX, "connection_id", connection_id)
        if not items:
            return None
        if len(items) > 1:
            self._log.warning(f"Multiple users found for connection_id={connection_id}. Selecting first result.")
        return items[0]
