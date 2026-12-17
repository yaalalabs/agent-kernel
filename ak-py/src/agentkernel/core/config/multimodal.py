"""The ``multimodal`` section: attachment storage."""

from pydantic import BaseModel, Field

from .backends import _DynamoDBConfig, _RedisConfig


class _MultimodalStorageRedisConfig(_RedisConfig):
    ttl: int = Field(default=604800, description="Attachment TTL in seconds")
    prefix: str = Field(default="ak:attachments:", description="Key prefix for attachment keys")


class _MultimodalStorageDynamoDBConfig(_DynamoDBConfig):
    table_name: str = Field(default="ak-attachments", description="DynamoDB table name for attachment storage")
    ttl: int = Field(default=604800, description="Attachment TTL in seconds (0 disables)")


class _MultimodalConfig(BaseModel):
    """Configuration for multimodal attachment memory."""

    enabled: bool = Field(
        default=False,
        description="Enable multimodal memory for images and files.",
    )
    agents: list[str] | None = Field(
        default=None,
        description="Agent names the multimodal tools and system-prompt guidance attach to; omitted = all agents",
    )
    storage_type: str = Field(
        default="in_memory",
        description="Storage backend for multimodal attachments: a built-in short name (session_cache, in_memory, redis, dynamodb) or a dotted path to an AttachmentStore subclass",
    )
    max_attachments: int = Field(default=20, description="Maximum number of attachments to keep per session")
    description_max_length: int = Field(default=200, description="Maximum length of attachment description text")
    description_model: str = Field(
        default="gpt-6-luna",
        description="LiteLLM model used to generate brief descriptions when an attachment is first received (called by the pre-hook)",
    )
    analysis_model: str = Field(
        default="gpt-6-luna",
        description=(
            "LiteLLM model used by the analyze_attachments tool when the agent requests a full analysis of an attachment; "
            "a remote image is handed to it as a fetchable image URL, so the model must be able to fetch that address, "
            "while other remote attachment types are only named by their address"
        ),
    )
    redis: _MultimodalStorageRedisConfig | None = None
    dynamodb: _MultimodalStorageDynamoDBConfig | None = None
