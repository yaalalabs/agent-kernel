"""The ``session`` section: the session store backend, its cache and the WebSocket connection store."""

from pydantic import BaseModel, Field

from .backends import _CosmosDBConfig, _DynamoDBConfig, _FirestoreConfig, _RedisConfig, _ValkeyConfig


class _SessionCacheConfig(BaseModel):
    size: int = Field(default=256, description="Maximum number of sessions to cache in memory")


class _SessionConnectionStoreConfig(BaseModel):
    table_name: str | None = Field(
        default=None,
        description="DynamoDB only: name of the EXISTING WebSocket connections table (partition key 'user_id', "
        "sort key 'connection_id', GSI 'connection_id-index' on connection_id, TTL attribute 'expiry_time'); "
        "the store never creates it. Required for WebSocket modes on dynamodb sessions; unused by other backends.",
    )
    ttl: float = Field(
        default=86400.0,
        description="Seconds after which a connection mapping expires following its last write: the safety net "
        "for gateway pods that die without cleaning up (normal cleanup happens on disconnect and stale pushes).",
    )


class _SessionStoreConfig(BaseModel):
    type: str = Field(
        default="in_memory",
        description="Session store backend: a built-in short name (in_memory, redis, valkey, dynamodb, cosmosdb, firestore) or a dotted path to a SessionStore subclass",
    )
    cache: _SessionCacheConfig | None = None
    redis: _RedisConfig | None = None
    valkey: _ValkeyConfig | None = None
    dynamodb: _DynamoDBConfig | None = None
    cosmosdb: _CosmosDBConfig | None = None
    firestore: _FirestoreConfig | None = None
    connection_store: _SessionConnectionStoreConfig = Field(
        description="The WebSocket gateway's connection store, provided on this session backend (spec #495 §9)",
        default_factory=_SessionConnectionStoreConfig,
    )
