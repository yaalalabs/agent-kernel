"""Connection models shared by the store backends (Redis, Valkey, DynamoDB, Cosmos DB, Firestore); the store sections subclass them."""

from pydantic import BaseModel, Field


class _RedisConfig(BaseModel):
    url: str = Field(
        default="redis://localhost:6379",
        description="Redis connection URL. Use rediss:// for SSL",
    )
    ttl: int = Field(default=604800, description="Redis saved value TTL in seconds")
    prefix: str = Field(default="ak:sessions:", description="Key prefix for Redis session storage")


class _ValkeyConfig(BaseModel):
    url: str = Field(
        default="valkey://localhost:6379",
        description="Valkey connection URL. Use valkeys:// for SSL",
    )
    ttl: int = Field(default=604800, description="Valkey saved value TTL in seconds")
    prefix: str = Field(default="ak:sessions:", description="Key prefix for Valkey session storage")


class _DynamoDBConfig(BaseModel):
    table_name: str = Field(
        description="DynamoDB table name for session storage. Table should have a partition key named 'session_id' and a sort key named 'key'"
    )
    ttl: int = Field(
        default=604800,
        description="DynamoDB item TTL in seconds (0 disables). Used to compute UNIX epoch 'expiry_time' attribute written per item.",
    )


class _CosmosDBConfig(BaseModel):
    connection_string: str = Field(description="Cosmos DB connection string. Can be found in Azure Portal under Keys section")
    table_name: str = Field(description="Cosmos DB table name for session storage. Table uses PartitionKey (session_id) and RowKey (key)")
    ttl: int = Field(
        default=604800,
        description="Session TTL in seconds (0 disables). Used for manual TTL management in Cosmos DB Table API.",
    )


class _FirestoreConfig(BaseModel):
    collection_name: str = Field(
        default="ak_sessions",
        description="Firestore collection name for session storage. Each document ID is a session_id.",
    )
    project_id: str | None = Field(
        default=None,
        description="GCP project ID. If null, inferred from Application Default Credentials.",
    )
    database_id: str | None = Field(
        default=None,
        description="Firestore database ID. If null, defaults to '(default)' database for backward compatibility.",
    )
    ttl: int = Field(
        default=604800,
        description="Session TTL in seconds (0 disables). Sets an 'expiry_time' field on each document. "
        "Requires a Firestore TTL policy configured on the collection pointing to 'expiry_time'.",
    )
