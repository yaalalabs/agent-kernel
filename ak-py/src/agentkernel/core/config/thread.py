"""The ``thread`` section: the conversation thread store and thread naming."""

from pydantic import BaseModel, Field

from .backends import _DynamoDBConfig, _FirestoreConfig, _RedisConfig, _ValkeyConfig


class _ThreadRedisConfig(_RedisConfig):
    ttl: int = Field(default=2592000, description="Thread TTL in seconds (0 disables)")
    prefix: str = Field(default="ak:thread:", description="Key prefix for Redis thread storage")


class _ThreadValkeyConfig(_ValkeyConfig):
    ttl: int = Field(default=2592000, description="Thread TTL in seconds (0 disables)")
    prefix: str = Field(default="ak:thread:", description="Key prefix for Valkey thread storage")


class _ThreadDynamoDBConfig(_DynamoDBConfig):
    table_name: str = Field(
        default="ak-agent-threads",
        description="DynamoDB table name for thread storage. Table should have a partition key named 'session_id' (S) and a sort key named 'sk' (S)",
    )
    ttl: int = Field(default=0, description="DynamoDB item TTL in seconds (0 disables)")


class _ThreadFirestoreConfig(_FirestoreConfig):
    collection_name: str = Field(
        default="ak-agent-threads",
        description="Firestore collection name for thread storage. Each document ID is a session_id.",
    )
    ttl: int = Field(default=0, description="Thread TTL in seconds (0 disables)")


class _ThreadCosmosDBConfig(BaseModel):
    connection_string: str = Field(description="Cosmos DB connection string. Can be found in Azure Portal under Keys section")
    table_name: str = Field(default="akagentthreads", description="Cosmos DB table name for thread storage")


class _ThreadNamingConfig(BaseModel):
    model: str = Field(default="gpt-6-luna", description="LiteLLM model used to generate thread names")
    max_length: int = Field(default=80, description="Maximum length of an auto-generated thread name")


class _ThreadStoreConfig(BaseModel):
    """Configuration for Conversation Thread Support (store backend, naming). The feature is
    enabled by mounting AgentThreadRequestHandler; this block only parameterizes it."""

    type: str = Field(
        default="in_memory",
        description="Thread store backend: a built-in short name (in_memory, redis, valkey, dynamodb, cosmosdb, firestore) or a dotted path to a ThreadStore subclass",
    )
    naming: _ThreadNamingConfig = Field(default_factory=_ThreadNamingConfig, description="Auto-naming settings for the built-in naming strategies")
    redis: _ThreadRedisConfig | None = None
    valkey: _ThreadValkeyConfig | None = None
    dynamodb: _ThreadDynamoDBConfig | None = None
    firestore: _ThreadFirestoreConfig | None = None
    cosmosdb: _ThreadCosmosDBConfig | None = None
