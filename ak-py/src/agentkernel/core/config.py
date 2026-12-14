import importlib.metadata
import re
from collections.abc import Mapping
from threading import RLock
from typing import Any, ClassVar, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .model import AccessLevel, AgentIdentitySpec, AgentSurface, ExecutionMode
from .util.config_yaml_util import YamlBaseSettingsModified
from .util.factory import AKConfigError


def _get_ak_version() -> str:
    try:
        return importlib.metadata.version("agentkernel")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


class _SessionCacheConfig(BaseModel):
    size: int = Field(default=256, description="Maximum number of sessions to cache in memory")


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


class _RoutesConfig(BaseModel):
    agents: bool = Field(default=True, description="Agent interaction routes")


class _APIConfig(BaseModel):
    host: str = Field(default="0.0.0.0", description="API host")
    port: int = Field(default=8000, description="API port")
    enabled_routes: _RoutesConfig = Field(description="API route flags", default_factory=_RoutesConfig)
    custom_router_prefix: str = Field(default="/custom", description="Custom router prefix")
    max_file_size: int = Field(default=10485760, description="Maximum file size in bytes (default: 10 MB)")


class _WebSocketAPIConfig(BaseModel):
    endpoint_url: str | None = Field(default=None, description="WebSocket API endpoint URL")
    chat_route: str | None = Field(default=None, description="WebSocket chat route")
    connection_table: _DynamoDBConfig | None = Field(default=None, description="DynamoDB configuration for storing WebSocket connections")
    push_auth_token: str | None = Field(
        default=None,
        description="Shared secret authenticating pod-to-pod pushes to the pipeline's internal push endpoint "
        "(required for WebSocket modes on a broker transport; unused by API-Gateway-based deployments). When unset, "
        "resolved through SecretManager as AK_WEBSOCKET_API__PUSH_AUTH_TOKEN (the environment, then the configured secret provider)",
    )
    push_port: int | None = Field(
        default=None,
        description="Port other pods push WebSocket deliveries to (defaults to api.port). Only for custom "
        "gateways that mount PushEndpointHandler on their own separate listener; the built-in WebSocketGateway "
        "serves everything on api.port and rejects a differing value at startup",
    )


class _SurfaceConfig(BaseModel):
    """Base for the protocol surface blocks (``a2a``, ``mcp``, ``agui``) that used to carry an ``agents`` allow-list.

    Which surfaces serve an agent is part of the agent's descriptor now (``registry.agents.<id>.surfaces``,
    every surface when unset). A block that still sets the removed list is refused at load: ignoring it
    would leave every agent on the surface the list was written to narrow.
    """

    SURFACE: ClassVar[str]

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_agents(cls, data: Any) -> Any:
        """Fail the removed ``agents`` list with where the setting went, instead of dropping it silently."""
        if isinstance(data, dict) and "agents" in data:
            raise AKConfigError(f"{cls.SURFACE}.agents was removed: set registry.agents.<id>.surfaces instead")
        return data


class _A2AConfig(_SurfaceConfig):
    SURFACE: ClassVar[str] = "a2a"

    enabled: bool = Field(default=False, description="Enable A2A")
    url: str = Field(default="http://localhost:8000/a2a", description="A2A URL")
    task_store_type: str = Field(default="in_memory", pattern="^(in_memory|redis)$")


class _MCPConfig(_SurfaceConfig):
    SURFACE: ClassVar[str] = "mcp"

    enabled: bool = Field(default=False, description="Enable MCP")
    expose_agents: bool = Field(default=False, description="Expose agents as MCP tools")
    url: str = Field(
        default="http://localhost:8000/mcp",
        description="Public URL of the MCP endpoint; with an OpenID identity provider it is the protected resource the RFC 9728 metadata names",
    )
    stateless_http: bool = Field(
        default=False,
        description="Serve older (2025-11-25) MCP clients statelessly: each request is independent "
        "(no Mcp-Session-Id), so any replica can answer it. Set it when more than one replica serves /mcp. "
        "2026-07-28 clients are always stateless and are not affected. "
        "Trade-off for older clients: server-side session features (sampling, mid-call notifications) are unavailable.",
    )


class _SlackConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Slack interactions")
    bot_token: str = Field(
        default="",
        description="Slack bot token. When empty, resolved through SecretManager under bot_token_key (the environment, then the configured secret provider)",
    )
    bot_token_key: str = Field(
        default="SLACK_BOT_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Slack bot token when bot_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    signing_secret: str = Field(
        default="",
        description="Slack signing secret for request verification. When empty, resolved through SecretManager under signing_secret_key "
        "(the environment, then the configured secret provider)",
    )
    signing_secret_key: str = Field(
        default="SLACK_SIGNING_SECRET",
        description="Secret key (an environment-variable-style name) holding the Slack signing secret when signing_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    agent_acknowledgement: str = Field(
        default="",
        description="The message to send as an acknowledgement when a Slack message is received",
    )
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Slack outbound adapter",
    )


class _WhatsAppConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for WhatsApp interactions")
    agent_acknowledgement: str = Field(
        default="",
        description="The message to send as an acknowledgement when a WhatsApp message is received",
    )
    verify_token: str = Field(
        default="",
        description="WhatsApp webhook verify token. When empty, resolved through SecretManager under verify_token_key (the environment, then the configured secret provider)",
    )
    verify_token_key: str = Field(
        default="AK_WHATSAPP__VERIFY_TOKEN",
        description="Secret key (an environment-variable-style name) holding the WhatsApp webhook verify token when verify_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    access_token: str = Field(
        default="",
        description="WhatsApp Business API access token. When empty, resolved through SecretManager under access_token_key (the environment, then the configured secret provider)",
    )
    access_token_key: str = Field(
        default="AK_WHATSAPP__ACCESS_TOKEN",
        description="Secret key (an environment-variable-style name) holding the WhatsApp Business API access token when access_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    app_secret: str = Field(
        default="",
        description="WhatsApp app secret for signature verification. When empty, resolved through SecretManager under app_secret_key (the environment, then the configured secret provider)",
    )
    app_secret_key: str = Field(
        default="AK_WHATSAPP__APP_SECRET",
        description="Secret key (an environment-variable-style name) holding the WhatsApp app secret when app_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    phone_number_id: str = Field(default="", description="WhatsApp Business phone number ID")
    api_version: str = Field(default="v24.0", description="WhatsApp API version")
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in WhatsApp outbound adapter",
    )


class _MessengerConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Facebook Messenger interactions")
    verify_token: str = Field(
        default="",
        description="Facebook Messenger webhook verify token. When empty, resolved through SecretManager under verify_token_key (the environment, then the configured secret provider)",
    )
    verify_token_key: str = Field(
        default="AK_MESSENGER__VERIFY_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Messenger webhook verify token when verify_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    access_token: str = Field(
        default="",
        description="Facebook Page access token. When empty, resolved through SecretManager under access_token_key (the environment, then the configured secret provider)",
    )
    access_token_key: str = Field(
        default="AK_MESSENGER__ACCESS_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Facebook Page access token when access_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    app_secret: str = Field(
        default="",
        description="Facebook app secret for signature verification. When empty, resolved through SecretManager under app_secret_key (the environment, then the configured secret provider)",
    )
    app_secret_key: str = Field(
        default="AK_MESSENGER__APP_SECRET",
        description="Secret key (an environment-variable-style name) holding the Facebook app secret when app_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    api_version: str = Field(default="v24.0", description="Facebook Graph API version")
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Facebook Messenger outbound adapter",
    )


class _InstagramConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Instagram interactions")
    verify_token: str = Field(
        default="",
        description="Instagram webhook verify token. When empty, resolved through SecretManager under verify_token_key (the environment, then the configured secret provider)",
    )
    verify_token_key: str = Field(
        default="AK_INSTAGRAM__VERIFY_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Instagram webhook verify token when verify_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    access_token: str = Field(
        default="",
        description="Instagram Business access token. When empty, resolved through SecretManager under access_token_key (the environment, then the configured secret provider)",
    )
    access_token_key: str = Field(
        default="AK_INSTAGRAM__ACCESS_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Instagram Business access token when access_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    app_secret: str = Field(
        default="",
        description="Instagram app secret for signature verification. When empty, resolved through SecretManager under app_secret_key (the environment, then the configured secret provider)",
    )
    app_secret_key: str = Field(
        default="AK_INSTAGRAM__APP_SECRET",
        description="Secret key (an environment-variable-style name) holding the Instagram app secret when app_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    instagram_account_id: str = Field(default="", description="Instagram Business Account ID (IGSID)")
    api_version: str = Field(default="v21.0", description="Instagram Graph API version")
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Instagram outbound adapter",
    )


class _TelegramConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Telegram")
    bot_token: str = Field(
        default="",
        description="Telegram bot token from BotFather. When empty, resolved through SecretManager under bot_token_key (the environment, then the configured secret provider)",
    )
    bot_token_key: str = Field(
        default="AK_TELEGRAM__BOT_TOKEN",
        description="Secret key (an environment-variable-style name) holding the Telegram bot token when bot_token is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    webhook_secret: str = Field(
        default="",
        description="Optional secret token for webhook security. When empty, resolved through SecretManager under webhook_secret_key (the environment, then the configured secret provider)",
    )
    webhook_secret_key: str = Field(
        default="AK_TELEGRAM__WEBHOOK_SECRET",
        description="Secret key (an environment-variable-style name) holding the Telegram webhook secret when webhook_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    api_version: str = Field(default="bot", description="Telegram Bot API version prefix")
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Telegram outbound adapter",
    )


class _TeamsConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Microsoft Teams interactions")
    agent_acknowledgement: str = Field(
        default="",
        description="The message to send as an acknowledgement when a Teams message is received",
    )
    app_id: str = Field(default="", description="Azure Bot / Entra ID application (client) ID")
    app_password: str = Field(
        default="",
        description="Azure Bot / Entra ID application client secret. When empty, resolved through SecretManager under app_password_key (the environment, then the configured secret provider)",
    )
    app_password_key: str = Field(
        default="AK_TEAMS__APP_PASSWORD",
        description="Secret key (an environment-variable-style name) holding the Azure Bot / Entra ID client secret when app_password is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    tenant_id: str = Field(
        default="",
        description="Entra ID tenant that owns the bot's app registration. Required only for a single-tenant registration, whose channel tokens must be issued by its own tenant; leave empty for a multi-tenant bot. Also the fallback tenant for the app-only token used to download attachments whose URL is not pre-authenticated, when the incoming activity carries none",
    )
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Microsoft Teams outbound adapter",
    )


class _GmailConfig(BaseModel):
    agent: str = Field(default="", description="Default agent to use for Gmail")
    client_id: str = Field(
        default="",
        description="Gmail OAuth2 client ID. When empty, resolved through SecretManager under client_id_key (the environment, then the configured secret provider)",
    )
    client_id_key: str = Field(
        default="AK_GMAIL__CLIENT_ID",
        description="Secret key (an environment-variable-style name) holding the Gmail OAuth2 client ID when client_id is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    client_secret: str = Field(
        default="",
        description="Gmail OAuth2 client secret. When empty, resolved through SecretManager under client_secret_key (the environment, then the configured secret provider)",
    )
    client_secret_key: str = Field(
        default="AK_GMAIL__CLIENT_SECRET",
        description="Secret key (an environment-variable-style name) holding the Gmail OAuth2 client secret when client_secret is empty, "
        "resolved through SecretManager: the environment first, then the configured secret provider",
    )
    token_file: str = Field(default="token.pickle", description="Path to store OAuth2 token")
    poll_interval: int = Field(default=30, description="Email polling interval in seconds")
    label_filter: str = Field(default="INBOX", description="Gmail label to monitor (e.g., INBOX, UNREAD)")
    outbound_adapter: str = Field(
        default="",
        description="Dotted path to an OutboundAdapter subclass replacing the built-in Gmail outbound adapter",
    )


class _LiveKitConfig(BaseModel):
    """LiveKit realtime voice edge settings.

    Bound like every other block, from YAML or ``AK_LIVEKIT__<FIELD>`` env vars (e.g.
    ``AK_LIVEKIT__URL``, ``AK_LIVEKIT__API_KEY``, ``AK_LIVEKIT__API_SECRET``).
    """

    agent: str = Field(default="", description="Default agent to use for LiveKit interactions")
    url: str = Field(default="", description="LiveKit server WebSocket URL")
    api_key: str = Field(
        default="",
        description="LiveKit API Key. When empty, resolved through SecretManager as AK_LIVEKIT__API_KEY (the environment, then the configured secret provider)",
    )
    api_secret: str = Field(
        default="",
        description="LiveKit API Secret. When empty, resolved through SecretManager as AK_LIVEKIT__API_SECRET (the environment, then the configured secret provider)",
    )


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


# Connection details only, and Terraform-provisioned: the eventbridge provider requires all three.
class _ScheduleEventBridgeConfig(BaseModel):
    group_name: str | None = Field(default=None, description="EventBridge Scheduler schedule-group name the schedules are created in")
    role_arn: str | None = Field(default=None, description="Execution role ARN EventBridge Scheduler assumes to deliver triggers to the input queue")
    queue_arn: str | None = Field(default=None, description="Input queue ARN used as the schedule target")


class _ScheduleProviderConfig(BaseModel):
    type: str = Field(
        default="local",
        description="Schedule provider: a built-in short name (local, eventbridge) or a dotted path to a ScheduleProvider subclass",
    )
    eventbridge: _ScheduleEventBridgeConfig | None = None


class _ScheduleStoreRedisConfig(_RedisConfig):
    # Unlike threads, schedules carry no default expiry: a task that silently disappeared
    # would stop firing with no audit trail.
    ttl: int = Field(default=0, description="Scheduled task TTL in seconds (0 disables)")
    prefix: str = Field(default="ak:schedule:", description="Key prefix for Redis scheduled-task storage")


class _ScheduleStoreValkeyConfig(_ValkeyConfig):
    ttl: int = Field(default=0, description="Scheduled task TTL in seconds (0 disables)")
    prefix: str = Field(default="ak:schedule:", description="Key prefix for Valkey scheduled-task storage")


class _ScheduleStoreDynamoDBConfig(_DynamoDBConfig):
    table_name: str = Field(
        default="ak-agent-schedules",
        description="DynamoDB table name for scheduled-task storage. Table should have a partition key named 'task_id' (S) and no sort key",
    )
    ttl: int = Field(default=0, description="DynamoDB item TTL in seconds (0 disables)")


class _ScheduleStoreConfig(BaseModel):
    type: str = Field(
        default="in_memory",
        description="Scheduled task store backend: a built-in short name (in_memory, redis, valkey, dynamodb) or a dotted path to a ScheduleStore subclass",
    )
    redis: _ScheduleStoreRedisConfig | None = None
    valkey: _ScheduleStoreValkeyConfig | None = None
    dynamodb: _ScheduleStoreDynamoDBConfig | None = None


class _ScheduleConfig(BaseModel):
    """Configuration for the scheduling capability (trigger provider, task store, tool scoping).
    The presence of the block is the enablement signal; its defaults (local provider,
    in_memory store) make a bare 'schedule:' block work for local development."""

    provider: _ScheduleProviderConfig = Field(
        default_factory=_ScheduleProviderConfig, description="Backend that fires the triggers at their scheduled times"
    )
    store: _ScheduleStoreConfig = Field(default_factory=_ScheduleStoreConfig, description="Backend that persists the scheduled task records")
    agents: list[str] | None = Field(
        default=None,
        description="Agent names the schedule tools and system-prompt guidance attach to; omitted = all agents",
    )


class _OKFDatabaseConfig(BaseModel):
    """One Open Knowledge Format bundle and the agents that may reach it.

    Permission is per (agent, database): an agent may produce into one bundle and only consume
    another, and both hold at once.

    The three role lists default to None rather than an empty list, so an omitted role reads as
    "not declared" rather than "declared empty". At least one of them must name an agent; that
    rule is enforced in OKFRoleRegistry.from_config rather than here, because a field validator
    cannot see which database key it belongs to and so could not name it in the error."""

    type: str = Field(description="Document store for this bundle: 'local', 's3', or a dotted path to a DocumentStore subclass")
    uri: str = Field(
        description="Bundle location passed to the resolved store: a filesystem path, an s3://bucket/prefix URI, or the store's own location string"
    )
    description: str | None = Field(
        default=None,
        description="Human-readable description of this bundle, surfaced to the agent in its instructions and through get_schemas",
    )
    refresh_seconds: float | None = Field(
        default=300.0,
        description="How stale the bundle manifest may get before the next operation re-walks the store; null disables automatic refresh",
    )
    consumer: list[str] | None = Field(default=None, description="Agent names granted read access to this bundle")
    producer: list[str] | None = Field(
        default=None,
        description="Agent names granted read and write access, instructed to add new knowledge to this bundle",
    )
    curator: list[str] | None = Field(
        default=None,
        description="Agent names granted read and write access, instructed to review and maintain existing knowledge in this bundle",
    )


class _OKFConfig(BaseModel):
    """Configuration for the Open Knowledge Format capability.

    The presence of the block is the enablement signal; naming an agent in a role is the
    deliberate opt-in, and the block does nothing without at least one."""

    databases: dict[str, _OKFDatabaseConfig] = Field(
        default_factory=dict,
        description="OKF bundles keyed by backend name; the key is what agents pass as the 'backend' argument to the knowledge-base tools",
    )


class _TraceConfig(BaseModel):
    enabled: bool = Field(default=False, description="Enable tracing")
    type: str = Field(
        default="langfuse",
        description="Tracing backend: a built-in short name (langfuse, openllmetry, logfire, cloudwatch) or a dotted path to a BaseTrace subclass",
    )


class _GuardrailParamConfig(BaseModel):
    enabled: bool = Field(default=False, description="Enable Guardrail")
    type: str = Field(
        default="openai",
        description="Guardrail backend: a built-in short name (openai, bedrock, walledai) or a dotted path to an InputGuardrail/OutputGuardrail subclass",
    )
    pii: bool = Field(default=True, description="Enable PII redaction/unmasking (WalledAI only)")
    config_path: str | None = Field(default=None, description="Path to guardrail configuration file (OpenAI only)")
    model: str | None = Field(
        default="gpt-6-luna",
        description="Not used by the built-in OpenAI guardrail, whose checks take their models from the config_path file; left for custom guardrails",
    )
    id: str | None = Field(default=None, description="AWS Bedrock guardrail ID (Bedrock only)")
    version: str | None = Field(default="DRAFT", description="AWS Bedrock guardrail version (Bedrock only)")


class _GuardrailConfig(BaseModel):
    input: _GuardrailParamConfig = Field(description="Input Guardrail configuration", default_factory=_GuardrailParamConfig)
    output: _GuardrailParamConfig = Field(description="Output Guardrail configuration", default_factory=_GuardrailParamConfig)


class _ResponseStoreRedisConfig(_RedisConfig):
    prefix: str = Field(default="ak:responses:", description="Key prefix for Redis response storage")


class _ResponseStoreValkeyConfig(_ValkeyConfig):
    prefix: str = Field(default="ak:responses:", description="Key prefix for Valkey response storage")


class _ResponseStoreDynamoDBConfig(_DynamoDBConfig):
    table_name: str | None = Field(
        default=None,
        description="DynamoDB table name for session storage.",
    )


class _ResponseStoreConfig(BaseModel):
    type: str = Field(
        default=None,
        description="Response store backend: a built-in short name (in_memory, redis, valkey, dynamodb) or a dotted path to a ResponseStore subclass",
    )
    retry_count: int = Field(default=5, description="Number of retry attempts for response store reads")
    delay: float = Field(default=5, description="Delay in seconds between response store reads retry attempts")
    redis: _ResponseStoreRedisConfig | None = None
    valkey: _ResponseStoreValkeyConfig | None = None
    dynamodb: _ResponseStoreDynamoDBConfig | None = None


class _InputQueueConfig(BaseModel):
    url: str = Field(default=None, description="Input queue URL (sqs: queue URL; servicebus: https://<namespace>.servicebus.windows.net/<queue>)")
    max_receive_count: int = Field(
        default=3, description="Maximum number of times a message can be received from input queue before being treated as permanently failed"
    )
    no_of_consumers: int = Field(
        default=5,
        description=(
            "Number of independent consumer threads that each poll the input queue in a continuous "
            "loop. Used by the in-process pipeline (agent-runner worker threads) and by ECS "
            "containerized deployments; not used in serverless (Lambda) mode, which has no consumer "
            "threads. Override via env var AK_EXECUTION__QUEUES__INPUT__NO_OF_CONSUMERS."
        ),
    )


class _OutputQueueConfig(BaseModel):
    url: str = Field(default=None, description="Output queue URL (sqs: queue URL; servicebus: https://<namespace>.servicebus.windows.net/<queue>)")
    max_receive_count: int = Field(
        default=3, description="Maximum number of times a message can be received from output queue before being treated as permanently failed"
    )
    no_of_consumers: int = Field(
        default=2,
        description=(
            "Number of independent consumer threads that each poll the output queue in a continuous "
            "loop. Used by the in-process pipeline (response-handler worker threads) and by ECS "
            "containerized deployments; not used in serverless (Lambda) mode, which has no consumer "
            "threads. Override via env var AK_EXECUTION__QUEUES__OUTPUT__NO_OF_CONSUMERS."
        ),
    )


class _InMemoryQueueConfig(BaseModel):
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds an unacknowledged in-memory message stays invisible before redelivery. "
            "Redelivery rescues stuck worker threads; keep this above your longest expected agent run "
            "or a slow run will be executed again."
        ),
    )
    dedup_window: float = Field(default=300.0, description="Seconds within which a repeated message_deduplication_id is dropped")


class _KafkaQueueConfig(BaseModel):
    bootstrap_servers: str = Field(default="localhost:9092", description="Kafka bootstrap servers (host:port, comma-separated)")
    input_topic: str = Field(default="agent-input", description="Topic carrying chat requests")
    output_topic: str = Field(default="agent-output", description="Topic carrying agent replies")
    group_id: str = Field(
        default="agent-kernel",
        description="Consumer group id prefix; the input and output consumers append their queue name to it",
    )
    dlq_suffix: str = Field(
        default=".dlq",
        description="Suffix appended to a topic name for its dead-letter topic, where permanently failed records are routed",
    )
    retry_backoff: float = Field(default=2.0, description="Seconds to wait before an in-process retry of a failed record")
    delivery_timeout: float = Field(default=30.0, description="Seconds to wait for the broker to confirm a produced message before failing the send")
    metadata_timeout: float = Field(
        default=5.0,
        description="Seconds to wait for topic metadata during the startup partition-capacity check (the check is skipped on timeout)",
    )
    client_config: dict[str, Any] = Field(
        default_factory=dict,
        description="Passthrough settings merged into the confluent-kafka producer and consumer configs (SASL, TLS, tuning)",
    )


class _NatsQueueConfig(BaseModel):
    url: str = Field(default="nats://localhost:4222", description="NATS server URL (comma-separated for a cluster)")
    input_stream: str = Field(default="AGENT_REQUESTS", description="JetStream stream carrying chat requests")
    input_subject_prefix: str = Field(default="chat.req", description="Subject prefix for chat requests")
    output_stream: str = Field(default="AGENT_REPLIES", description="JetStream stream carrying agent replies")
    output_subject_prefix: str = Field(default="chat.out", description="Subject prefix for agent replies")
    partitions: int = Field(
        default=32,
        description=(
            "Number of partition subjects per stream, each served by its own durable consumer. Sessions hash to a "
            "partition, so this caps how many messages can be in flight at once: keep it at or above "
            "no_of_consumers x replicas. Changing it re-maps sessions, so size it up front (idle partitions cost "
            "almost nothing)."
        ),
    )
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds the server waits for an acknowledgement before redelivering. Must exceed your longest agent "
            "turn: a turn that outlives it is redelivered and executed a second time."
        ),
    )
    retry_backoff: float = Field(default=2.0, description="Seconds to delay a redelivery after a failed message (nak delay)")
    duplicate_window: float = Field(default=300.0, description="Seconds within which a repeated dedup id is dropped by the stream (SQS parity)")
    max_age: float = Field(
        default=86400.0,
        description="Seconds before an unconsumed message is discarded. A safety net: work-queue messages are otherwise kept forever",
    )
    request_timeout: float = Field(default=10.0, description="Seconds to wait for a NATS request (publish, ack, management call) to complete")
    auto_provision: bool = Field(
        default=False,
        description=(
            "Create the streams and per-partition consumers at startup if missing. Convenient for local and dev "
            "clusters; leave false in production, where the objects are managed declaratively (NACK CRs) and a "
            "missing object should fail loudly instead of being created with defaults."
        ),
    )


class _PubSubQueueConfig(BaseModel):
    project_id: str | None = Field(
        default=None,
        description="GCP project that owns the topics and subscriptions. Unset uses the project of Application Default Credentials",
    )
    input_topic: str = Field(default="agent-input", description="Topic carrying chat requests")
    input_subscription: str = Field(
        default="agent-input",
        description="Subscription the agent runner pulls chat requests from. Must have message ordering enabled",
    )
    output_topic: str = Field(default="agent-output", description="Topic carrying agent replies")
    output_subscription: str = Field(
        default="agent-output",
        description="Subscription the response handler pulls replies from. Must have message ordering enabled",
    )
    dlq_suffix: str = Field(
        default="-dlq",
        description="Suffix appended to a topic name for its dead-letter topic, where permanently failed messages are copied",
    )
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds a fetched message stays leased before Pub/Sub redelivers it. Must exceed your longest agent turn: "
            "a turn that outlives it is redelivered and executed a second time."
        ),
    )
    request_timeout: float = Field(default=10.0, description="Seconds to wait for a Pub/Sub call (publish, ack, admin) to complete")
    auto_provision: bool = Field(
        default=False,
        description=(
            "Create the topics, dead-letter topics and subscriptions at startup if missing. For the emulator and dev only; "
            "leave false in production, where Terraform owns them and a missing object should fail loudly."
        ),
    )


class _ServiceBusQueueConfig(BaseModel):
    ack_wait: float = Field(
        default=300.0,
        description=(
            "Seconds a received message's session lock is renewed while the agent works: at least ack_wait, "
            "and up to 2 x ack_wait for a message taken on a freshly accepted session. After that the lock "
            "lapses and the message is redelivered (within the queue's lock duration). Keep it above your "
            "longest agent turn, or a slow turn runs twice."
        ),
    )
    connection_string: str | None = Field(
        default=None,
        description=(
            "Service Bus connection string, for the local emulator and development only. Unset uses Azure "
            "managed identity (DefaultAzureCredential) against the namespace in input.url / output.url."
        ),
    )


class _QueuesConfig(BaseModel):
    type: str = Field(
        description=(
            "Queue transport: in_memory | sqs | kafka | nats | pubsub | servicebus, or a dotted path to a QueueTransport "
            "subclass. Mandatory whenever this block is declared: the transport decides the "
            "deployment topology, so it is declared by the application rather than inferred from "
            "whichever queue coordinates a deployment happens to inject. Omitting the whole block "
            "leaves the single-process 'in_memory' transport."
        ),
    )
    input: _InputQueueConfig = Field(default_factory=_InputQueueConfig, description="Input queue configuration for queue execution mode")
    output: _OutputQueueConfig = Field(default_factory=_OutputQueueConfig, description="Output queue configuration for queue execution mode")
    in_memory: _InMemoryQueueConfig | None = Field(default=None, description="in_memory transport settings")
    kafka: _KafkaQueueConfig | None = Field(default=None, description="kafka transport settings")
    nats: _NatsQueueConfig | None = Field(default=None, description="nats transport settings")
    pubsub: _PubSubQueueConfig | None = Field(default=None, description="pubsub (Google Cloud Pub/Sub) transport settings")
    servicebus: _ServiceBusQueueConfig | None = Field(default=None, description="servicebus transport settings")
    batch_size: int | None = Field(
        default=None,
        description=(
            "NOT used in serverless deployments"
            "Max number of messages fetched per SQS receive call, common to input and output queues. "
            "Only used by ECS containerized deployments — never set for serverless (Lambda) mode, which "
            "controls batch size via the Event Source Mapping instead. "
            "Controlled by the Terraform deployment via env var AK_EXECUTION__QUEUES__BATCH_SIZE — do not set in config.yaml."
        ),
    )


class _LogLevelConfig(BaseModel):
    level: str | None = Field(
        default=None,
        pattern="^(TRACE|INFO|DEBUG|ERROR|WARNING|CRITICAL)$",
        description="Log level. Options: TRACE, DEBUG, INFO, WARNING, ERROR, CRITICAL",
    )


class _LoggingConfig(BaseModel):
    ak: _LogLevelConfig = Field(description="Agent Kernel logging configuration", default_factory=_LogLevelConfig)
    system: _LogLevelConfig = Field(description="System logging configuration", default_factory=_LogLevelConfig)


class _RealtimeConfig(BaseModel):
    """Realtime-mode playback pacing.

    Outbound model audio is paced so the edge holds ``playback_lead_ms`` of audio ahead of
    wall-clock. A larger lead absorbs the per-chunk latency and jitter of a store-and-forward
    broker (SQS adds more than Kafka/NATS), trading a little added latency for smoother playback;
    a small lead is right for a low-latency transport. Only read when ``execution.mode`` is
    ``realtime``.
    """

    playback_lead_ms: int = Field(
        default=50,
        ge=0,
        description="Audio buffered ahead of playback at the edge, in milliseconds (higher = smoother over higher-latency transports)",
    )
    input_batch_ms: int = Field(
        default=100,
        ge=0,
        description="Mic audio batched into this many milliseconds per input-queue message; 0 passes every frame through (lowest input latency, many more messages)",
    )


class _ExecutionConfig(BaseModel):
    #: Removed ``execution.mode`` value -> the clause naming what to use instead. ``rest_sync`` and
    #: ``async`` name two each: the old value alone never said which half of the pair was meant, and
    #: guessing would quietly turn a streaming deployment into a whole-reply one.
    REMOVED_MODES: ClassVar[Mapping[str, str]] = {
        "stream": "use rest_streaming (SSE over REST) or websocket_streaming (chunks over WebSocket)",
        "rest_sync": "use rest (one JSON reply) or rest_streaming (SSE)",
        "rest_async": "use rest_polling",
        "async": "use websocket (one message per reply) or websocket_streaming (one per chunk)",
    }
    MESSAGE_TYPE_REMOVED_MESSAGE: ClassVar[str] = (
        "execution.message_type was removed: the execution.mode name now carries it. Use mode "
        "rest_streaming for SSE, websocket_streaming for chunks over WebSocket, or rest / websocket / "
        "rest_polling for one whole reply (env: AK_EXECUTION__MODE, AK_EXECUTION__MESSAGE_TYPE)"
    )

    #: Modes delivering one message per chunk. Realtime is deliberately absent: it streams, but has
    #: its own runner and delivery, so a voice turn must never reach the token-streaming path.
    _STREAMING_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset({ExecutionMode.REST_STREAMING, ExecutionMode.WEBSOCKET_STREAMING})
    _WEBSOCKET_MODES: ClassVar[frozenset[ExecutionMode]] = frozenset({ExecutionMode.WEBSOCKET, ExecutionMode.WEBSOCKET_STREAMING})

    mode: ExecutionMode | None = Field(
        default=None,
        description=(
            "Invocation mode, one name per working reply mode: rest (REST, wait for one JSON reply), "
            "rest_streaming (REST, SSE chunks), rest_polling (REST, submit then poll), websocket (one "
            "WebSocket message per reply), websocket_streaming (one WebSocket message per chunk), "
            "realtime (persistent realtime sockets, e.g. the LiveKit voice edge). Unset runs as rest."
        ),
    )
    # The default carries the transport type explicitly: `type` is mandatory inside a declared
    # queues block, and a config that declares no block at all still runs single-process on the
    # in-process pipeline, whose topology needs no queue coordinates.
    queues: _QueuesConfig | None = Field(
        default_factory=lambda: _QueuesConfig(type="in_memory"),
        description="Queue transport and queue settings for queue-based execution",
    )
    response_store: _ResponseStoreConfig | None = Field(
        default=None,
        description="Response storage for the queue-backed REST modes (rest, rest_streaming, rest_polling); the websocket modes push replies and do not use it",
    )
    realtime: _RealtimeConfig = Field(
        default_factory=_RealtimeConfig,
        description="Realtime execution playback pacing (used only when execution.mode is realtime)",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_settings(cls, data: Any) -> Any:
        """Fail each removed spelling with the name that replaced it, not a bare enum error.

        This runs ``before`` rather than ``after`` because the incoming data is the only place a
        deleted field is still visible: the model does not forbid extra keys, so by the ``after``
        stage ``message_type`` has been dropped in silence. Environment variables land here too
        (``AK_EXECUTION__MESSAGE_TYPE`` arrives as a ``message_type`` key), so one check covers
        YAML and the environment. ``AKConfigError`` is not a ``ValueError``, so pydantic re-raises
        it unchanged and the caller sees the migration message rather than a validation wrapper.
        """
        if not isinstance(data, dict):
            return data
        # Checked first: a config carrying both gets told about the setting that no longer exists,
        # which is the message explaining the new naming.
        if "message_type" in data:
            raise AKConfigError(cls.MESSAGE_TYPE_REMOVED_MESSAGE)
        mode = data.get("mode")
        replacement = cls.REMOVED_MODES.get(mode) if isinstance(mode, str) else None
        if replacement:
            raise AKConfigError(f"execution.mode '{mode}' was removed: {replacement} (env: AK_EXECUTION__MODE)")
        return data

    @property
    def is_websocket(self) -> bool:
        """Replies are delivered over WebSocket."""
        return self.mode in self._WEBSOCKET_MODES

    @property
    def is_delta(self) -> bool:
        """Replies are token-streamed as chunks by ``StreamAgentRunner``."""
        return self.mode in self._STREAMING_MODES

    @property
    def is_sse(self) -> bool:
        """Replies streamed over REST as SSE (``rest_streaming``)."""
        return self.mode == ExecutionMode.REST_STREAMING


class _SandboxIdentityConfig(BaseModel):
    mode: str = Field(
        default="agent",
        pattern="^(agent|user)$",
        description="Execution identity: 'agent' runs under the agent's own credentials, 'user' under the invoking user's resolved identity",
    )


class _SandboxPackageInstallConfig(BaseModel):
    ecosystems: list[str] = Field(
        default_factory=lambda: ["python"],
        min_length=1,
        description="Package ecosystems installs may use (e.g. python, node); each must be declared by the provider's package_installers",
    )
    timeout: float | None = Field(default=None, gt=0, description="Wall-clock limit in seconds for one install; omitted = policy.timeout")


class _SandboxPolicyConfig(BaseModel):
    network_egress: str = Field(
        default="allow",
        pattern="^(allow|deny|allowlist)$",
        description="Network egress policy: 'allow' all, 'deny' all, or 'allowlist' to restrict to network_allow",
    )
    network_allow: list[str] = Field(default_factory=list, description="Domains and/or CIDRs permitted when network_egress is 'allowlist'")
    fs_allow_read: list[str] = Field(default_factory=list, description="Filesystem paths the sandbox may read; empty uses the provider default")
    fs_allow_write: list[str] = Field(default_factory=list, description="Filesystem paths the sandbox may write; empty uses the provider default")
    cpu: float | None = Field(default=None, description="CPU core limit for the sandbox; None leaves it to the provider default")
    memory_mb: int | None = Field(default=None, description="Memory limit in megabytes; None leaves it to the provider default")
    timeout: float = Field(default=120.0, description="Per-execution wall-clock timeout in seconds")
    strict: bool = Field(default=True, description="Fail closed when a policy dimension cannot be enforced by the selected provider")
    languages: list[str] | None = Field(
        default=None,
        description="Languages run_code may use under this profile; omitted = whatever the provider declares; [] = no run_code (command-only profile)",
    )
    package_install: _SandboxPackageInstallConfig | None = Field(
        default=None, description="Permit install_packages under this profile; omitted = installs denied"
    )


class _SandboxLocalSubprocessConfig(BaseModel):
    workdir: str | None = Field(default=None, description="Base directory for per-sandbox working directories; None uses the system temp location")


class _SandboxProviderPackageConfig(BaseModel):
    """Package-install fields shared by the provider blocks that can install packages."""

    package_installers: dict[str, list[str]] = Field(
        default_factory=lambda: {"python": ["pip", "install"]},
        description="Ecosystem -> installer argv prefix the image provides; the keys are the provider's declared ecosystems. "
        "Declaring it replaces the default map rather than merging with it",
    )
    package_rules: dict[str, str] = Field(
        default_factory=dict,
        description="Ecosystem -> dotted path of a PackageSpecRule subclass validating that ecosystem's package specs",
    )

    @field_validator("package_installers")
    @classmethod
    def _installer_argv_non_empty(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Every installer argv prefix holds at least one token, and no token is empty."""
        for ecosystem, argv in value.items():
            if not argv or any(not token for token in argv):
                raise ValueError(f"package_installers[{ecosystem!r}] must be a non-empty argv prefix with no empty tokens")
        return value

    @model_validator(mode="after")
    def _rules_match_installers(self) -> "_SandboxProviderPackageConfig":
        """A rule for an ecosystem with no installer never runs, so a typo'd key would silently drop a narrowing rule."""
        orphans = sorted(set(self.package_rules) - set(self.package_installers))
        if orphans:
            raise ValueError(f"package_rules keys {orphans} have no package_installers entry")
        return self


class _SandboxProviderRuntimeConfig(BaseModel):
    """Language-runtime fields shared by the provider blocks that exec an interpreter argv."""

    language_runtimes: dict[str, list[str]] = Field(
        default_factory=lambda: {"python": ["python", "-c"]},
        description="Language -> interpreter argv prefix the image provides; the code is appended as the last argument. "
        "The keys are the provider's declared languages; declaring it replaces the default map and must keep a 'python' key",
    )

    @field_validator("language_runtimes")
    @classmethod
    def _runtimes_require_python(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Python execution is mandatory under the provider contract, so the map must declare it."""
        if "python" not in value:
            raise ValueError("language_runtimes must declare a 'python' runtime")
        return value

    @field_validator("language_runtimes")
    @classmethod
    def _runtime_argv_non_empty(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Every interpreter argv prefix holds at least one token, and no token is empty."""
        for language, argv in value.items():
            if not argv or any(not token for token in argv):
                raise ValueError(f"language_runtimes[{language!r}] must be a non-empty argv prefix with no empty tokens")
        return value

    def runtime_languages(self) -> list[str]:
        """The languages this block declares: the ``language_runtimes`` keys, in config order."""
        return list(self.language_runtimes)


class _SandboxDockerConfig(_SandboxProviderPackageConfig, _SandboxProviderRuntimeConfig):
    image: str = Field(default="python:3.12-slim", description="Container image used to create sandboxes")
    runtime: str = Field(default="docker", description="Container runtime to invoke (e.g. docker, nvidia)")
    attach_to: str | None = Field(default=None, description="Existing container id to attach to instead of creating one (mode 3)")


_E2B_KERNELS = {"python", "javascript", "typescript", "r", "java", "bash"}  # run_code(language=...) values


class _SandboxE2BConfig(_SandboxProviderPackageConfig):
    api_key_env: str = Field(
        default="E2B_API_KEY",
        description="Secret key (an environment-variable-style name) holding the E2B API key, resolved through SecretManager: "
        "the environment first, then the configured secret provider",
    )
    # run_code needs the Jupyter server the code-interpreter template ships; `base` has none (port 49999 never opens)
    template: str = Field(default="code-interpreter-v1", description="E2B sandbox template to launch; must ship the code-interpreter Jupyter server")
    languages: list[str] = Field(
        default_factory=lambda: ["python"],
        description="E2B code-interpreter kernels run_code may use (python, javascript, typescript, r, java, bash); "
        "the provider's declared languages. Declaring it replaces the default and must keep 'python'",
    )

    @field_validator("languages")
    @classmethod
    def _languages_are_e2b_kernels(cls, value: list[str]) -> list[str]:
        """Python is mandatory under the provider contract; every entry must name an E2B kernel."""
        if "python" not in value:
            raise ValueError("e2b languages must include 'python'")
        unknown = [lang for lang in value if lang not in _E2B_KERNELS]
        if unknown:
            raise ValueError(f"e2b languages {unknown} are not E2B kernels; choose from {sorted(_E2B_KERNELS)}")
        return value


class _SandboxDaytonaConfig(_SandboxProviderPackageConfig, _SandboxProviderRuntimeConfig):
    api_key_env: str = Field(
        default="DAYTONA_API_KEY",
        description="Secret key (an environment-variable-style name) holding the Daytona API key, resolved through SecretManager: "
        "the environment first, then the configured secret provider",
    )
    # python always runs via the SDK's native code_run, so it is always declared and needs no argv here.
    language_runtimes: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Extra language -> interpreter argv prefix the image/snapshot provides; the code is appended as the last "
        "argument and run via process.exec. 'python' is always declared (native code_run), so it needs no entry; one is ignored",
    )
    target: str | None = Field(default=None, description="Daytona target/region; None uses the SDK default")
    image: str | None = Field(
        default=None,
        description="Container image for the sandbox (e.g. 'python:3.12-slim' or a registry image). Mutually exclusive with 'snapshot'; when neither is set Daytona uses its default snapshot.",
    )
    snapshot: str | None = Field(
        default=None,
        description="Named Daytona snapshot to launch from. Mutually exclusive with 'image'; when neither is set Daytona uses its default snapshot.",
    )
    env_vars: dict[str, str] = Field(default_factory=dict, description="Environment variables set inside the sandbox")

    @field_validator("language_runtimes")
    @classmethod
    def _runtimes_require_python(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Overrides the shared rule: python runs via native code_run, so the map need not declare it."""
        return value

    def runtime_languages(self) -> list[str]:
        """``python`` (always, via code_run) followed by the other ``language_runtimes`` keys."""
        return ["python", *(language for language in self.language_runtimes if language != "python")]

    @model_validator(mode="after")
    def _image_snapshot_exclusive(self) -> "_SandboxDaytonaConfig":
        """A sandbox launches from exactly one base — reject configuring both."""
        if self.image and self.snapshot:
            raise ValueError("daytona config sets both 'image' and 'snapshot'; they are mutually exclusive — pick one")
        return self


class _SandboxBoxdConfig(_SandboxProviderPackageConfig, _SandboxProviderRuntimeConfig):
    api_key_env: str = Field(
        default="BOXD_API_KEY",
        pattern=r"^[A-Z][A-Z0-9_]*$",  # the SecretManager key contract, checked when the profile loads
        description="Secret key (an environment-variable-style name) holding the boxd API key, resolved through SecretManager: "
        "the environment first, then the configured secret provider",
    )
    # Ubuntu's system Python refuses a plain `pip install` (PEP 668), so the default installs into the user site.
    package_installers: dict[str, list[str]] = Field(
        default_factory=lambda: {"python": ["pip", "install", "--user", "--break-system-packages"]},
        description="Ecosystem -> installer argv prefix the machine provides; the keys are the provider's declared ecosystems. "
        "Declaring it replaces the default map rather than merging with it",
    )
    org: str | None = Field(default=None, description="boxd organization the machines are created in; None uses the API key's organization")
    region: str | None = Field(default=None, description="boxd region for the machines (e.g. 'fra', 'nyc'); None uses the SDK default")
    snapshot: str | None = Field(
        default=None, description="Named boxd snapshot to create each machine from (a prepared machine); None starts from the default image"
    )
    name_prefix: str = Field(
        default="ak-sandbox-",
        pattern=r"^[a-z0-9][a-z0-9-]{0,39}$",
        description="Prefix of each machine name; a random suffix makes the name unique",
    )
    labels: dict[str, str] = Field(default_factory=dict, description="Labels set on every machine, for finding them in boxd")
    env: dict[str, str] = Field(default_factory=dict, description="Environment variables set for every execution in the machine")
    create_timeout: float = Field(default=120.0, gt=0, description="Seconds to wait for a new or started machine to run before failing provisioning")

    @field_validator("env")
    @classmethod
    def _env_names_are_shell_names(cls, value: dict[str, str]) -> dict[str, str]:
        """boxd sets env per exec as shell variables, so each name must be a shell variable name."""
        bad = sorted(name for name in value if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))
        if bad:
            raise ValueError(f"boxd env names {bad} are not shell variable names (letters, digits and _, not starting with a digit)")
        return value


class _SandboxBedrockAgentCoreConfig(BaseModel):
    region: str | None = Field(default=None, description="AWS region for the Bedrock AgentCore code interpreter; None uses the boto3 default")
    network_mode: str = Field(default="sandbox", description="AgentCore session network mode (e.g. 'sandbox', 'public')")


class _SandboxKubernetesConfig(_SandboxProviderPackageConfig, _SandboxProviderRuntimeConfig):
    namespace: str = Field(default="default", description="Kubernetes namespace for sandbox pods")
    image: str = Field(default="python:3.12-slim", description="Container image used for launched sandbox pods")
    attach_to: str | None = Field(default=None, description="Existing '<namespace>/<pod>' to exec into instead of launching a pod (mode 3)")
    kubeconfig: str | None = Field(default=None, description="Path to a kubeconfig file; None uses in-cluster or default configuration")
    service_account: str | None = Field(
        default=None,
        description="ServiceAccount assigned to sandbox pods; bind it to the (read-only) RBAC role that is the execution's security boundary",
    )
    image_pull_secrets: list[str] = Field(default_factory=list, description="imagePullSecrets names for the sandbox pod")
    labels: dict[str, str] = Field(default_factory=dict, description="Extra labels merged onto sandbox pods")
    node_selector: dict[str, str] = Field(default_factory=dict, description="nodeSelector for sandbox pods")
    env: dict[str, str] = Field(default_factory=dict, description="Environment variables set in the sandbox container")
    security_context: dict[str, Any] = Field(default_factory=dict, description="Pod-level securityContext overlay")
    container_security_context: dict[str, Any] = Field(
        default_factory=dict, description="Container-level securityContext overlay (over the hardened defaults)"
    )
    network_policy: bool = Field(
        default=False,
        description="Create per-pod NetworkPolicies for deny/allowlist egress and declare policy_network; "
        "set only when the cluster CNI enforces NetworkPolicy",
    )
    create_timeout: float = Field(default=120.0, description="Seconds to wait for a sandbox pod to reach Running before failing provisioning")


class _SandboxEC2SSMConfig(_SandboxProviderRuntimeConfig):
    region: str | None = Field(default=None, description="AWS region for SSM; None uses the boto3 default")
    attach_to: str | None = Field(default=None, description="EC2 instance id to run commands against via SSM (attach-only)")
    # The code goes in on stdin (keeps it out of the shared instance's process list), so each argv reads
    # its program from stdin; EC2 images often ship only `python3`.
    language_runtimes: dict[str, list[str]] = Field(
        default_factory=lambda: {"python": ["python3", "-"]},
        description="Language -> interpreter argv installed on the instance that reads its program from stdin "
        "(e.g. python3 -, node -, bash -s); the code is fed on stdin, not appended as an argument. "
        "The keys are the provider's declared languages; declaring it replaces the default map and must keep a 'python' key",
    )


class _ExecutionBrokerConfig(BaseModel):
    flavor: str = Field(
        default="thread",
        description="Broker flavor: 'embedded' | 'thread' (in-process) | 'queue' (transport-backed, #503) | a dotted path to an ExecutionBroker subclass",
    )
    wait_timeout: float = Field(
        default=60.0,
        description="Max seconds a synchronous wait blocks before promotion to a task (0 = always promote); "
        "on the 'queue' flavor this also bounds waits submitted without an explicit wait",
    )
    wait_poll_interval: float = Field(
        default=0.5, description="Seconds between response-store polls while a 'queue'-flavor caller waits synchronously"
    )
    inline_payload_max_bytes: int = Field(
        default=131072,
        description="On the 'queue' flavor: requests larger than this are rejected at submit, and result output beyond it is truncated with a notice",
    )
    response_ttl: int = Field(default=86400, description="TTL in seconds for stored task completions and broker-side session-inventory records")
    sweep_interval: int = Field(default=300, description="Interval in seconds between broker-side idle-session sweeps")
    worker_timeout_ceiling: float | None = Field(
        default=None,
        description="Max effective execution timeout (s) the provisioned worker supports; terraform output — 840 in serverless mode, null in server_based. None = no ceiling.",
    )
    queue: _QueuesConfig | None = Field(
        default=None,
        description="Sandbox broker queues for the 'queue' flavor; reuses the execution.queues shape "
        "(input carries execution requests to the worker, output carries completions back to the response store)",
    )
    response_store: _ResponseStoreConfig | None = Field(
        default=None,
        description="Response storage for the 'queue' flavor (required by it); reuses the execution response store model. "
        "Its ttl fields are overridden by response_ttl, and retry_count/delay are unused (queue-flavor waits are deadline-driven)",
    )


class _SandboxProfileConfig(BaseModel):
    type: str = Field(description="Provider short name (e.g. 'docker', 'e2b') or a dotted path to a SandboxProvider subclass")
    scope: str = Field(
        default="per_session",
        pattern="^(per_call|per_session|per_runtime)$",
        description="Sandbox lifetime: 'per_call' (new per execution), 'per_session' (per AK session), or 'per_runtime' (shared)",
    )
    environment: str = Field(
        default="managed",
        pattern="^(managed|attached)$",
        description="Environment lifecycle: 'managed' (the provider creates and disposes sandboxes) or 'attached' "
        "(deliberately connect to an existing environment the framework never owns; requires the provider's attach_to)",
    )
    idle_timeout: int = Field(default=1800, description="Seconds of inactivity before a sandbox session is closed on next touch")
    identity: _SandboxIdentityConfig = Field(default_factory=_SandboxIdentityConfig, description="Execution identity configuration")
    policy: _SandboxPolicyConfig = Field(
        default_factory=_SandboxPolicyConfig, description="Execution policy (network, filesystem, resources, timeout)"
    )
    params: dict[str, Any] = Field(default_factory=dict, description="Arbitrary parameters passed to a dotted-path provider")
    local_subprocess: _SandboxLocalSubprocessConfig | None = Field(default=None, description="Configuration for the 'local_subprocess' provider")
    docker: _SandboxDockerConfig | None = Field(default=None, description="Configuration for the 'docker' provider")
    e2b: _SandboxE2BConfig | None = Field(default=None, description="Configuration for the 'e2b' provider")
    daytona: _SandboxDaytonaConfig | None = Field(default=None, description="Configuration for the 'daytona' provider")
    boxd: _SandboxBoxdConfig | None = Field(default=None, description="Configuration for the 'boxd' provider")
    bedrock_agentcore: _SandboxBedrockAgentCoreConfig | None = Field(default=None, description="Configuration for the 'bedrock_agentcore' provider")
    kubernetes: _SandboxKubernetesConfig | None = Field(default=None, description="Configuration for the 'kubernetes' provider")
    ec2_ssm: _SandboxEC2SSMConfig | None = Field(default=None, description="Configuration for the 'ec2_ssm' provider")

    @model_validator(mode="after")
    def _attached_forbids_package_install(self) -> "_SandboxProfileConfig":
        """An install would change an environment the framework never owns — reject it on attached profiles."""
        if self.environment == "attached" and self.policy.package_install is not None:
            raise ValueError("policy.package_install is not allowed on a profile with environment 'attached'")
        return self

    @model_validator(mode="after")
    def _per_call_forbids_package_install(self) -> "_SandboxProfileConfig":
        """A per_call sandbox is destroyed after every operation, so an install would be gone before
        the next run_code — reject it rather than report a success that has no effect."""
        if self.scope == "per_call" and self.policy.package_install is not None:
            raise ValueError(
                "policy.package_install is not allowed on a profile with scope 'per_call': the sandbox is destroyed "
                "after every operation, so installed packages would not survive to the next execution"
            )
        return self


class _A2UIConfig(BaseModel):
    """Scopes the A2UI labelling capability. Two keys, because the capability does two things:
    decide whether to run at all, and decide which agents it runs for."""

    enabled: bool = Field(
        default=False,
        description="Enable the A2UI capability; when False no hook runs and no reply is labelled",
    )
    agents: list[str] | None = Field(
        default=None,
        description="Agent names whose JSON replies are labelled as A2UI; omitted = all agents",
    )


class _SandboxConfig(BaseModel):
    enabled: bool = Field(
        default=False, description="Enable the sandbox capability; when False it is inert (no tools, no hook behavior, no provider imports)"
    )
    agents: list[str] | None = Field(
        default=None,
        description="Agent names the sandbox tools and system-prompt guidance attach to; omitted = all agents",
    )
    default_profile: str = Field(default="default", description="Profile name used when a caller does not specify one")
    principal_resolver: str | None = Field(
        default=None, description="Dotted path to a PrincipalResolver mapping the session/agent to a SandboxPrincipal"
    )
    tool_output_max_chars: int = Field(default=8000, description="Maximum characters of tool output returned to the agent before truncation")
    broker: _ExecutionBrokerConfig = Field(default_factory=_ExecutionBrokerConfig, description="Sandbox broker configuration")
    profiles: dict[str, _SandboxProfileConfig] = Field(
        default_factory=dict, description="Named workload profiles, each selecting a provider and its policy/identity"
    )
    # Single-backend sugar: when profiles is empty and type is set, a model_validator
    # synthesizes profiles[default_profile] from the top-level fields below.
    type: str | None = Field(
        default=None, description="Single-backend sugar: provider short name or dotted path used to synthesize the default profile"
    )
    scope: str | None = Field(
        default=None,
        pattern="^(per_call|per_session|per_runtime)$",
        description="Single-backend sugar: scope for the synthesized default profile",
    )
    environment: str | None = Field(
        default=None,
        pattern="^(managed|attached)$",
        description="Single-backend sugar: environment lifecycle for the synthesized default profile",
    )
    local_subprocess: _SandboxLocalSubprocessConfig | None = Field(
        default=None, description="Single-backend sugar: 'local_subprocess' provider configuration"
    )
    docker: _SandboxDockerConfig | None = Field(default=None, description="Single-backend sugar: 'docker' provider configuration")
    e2b: _SandboxE2BConfig | None = Field(default=None, description="Single-backend sugar: 'e2b' provider configuration")
    daytona: _SandboxDaytonaConfig | None = Field(default=None, description="Single-backend sugar: 'daytona' provider configuration")
    boxd: _SandboxBoxdConfig | None = Field(default=None, description="Single-backend sugar: 'boxd' provider configuration")
    bedrock_agentcore: _SandboxBedrockAgentCoreConfig | None = Field(
        default=None, description="Single-backend sugar: 'bedrock_agentcore' provider configuration"
    )
    kubernetes: _SandboxKubernetesConfig | None = Field(default=None, description="Single-backend sugar: 'kubernetes' provider configuration")
    ec2_ssm: _SandboxEC2SSMConfig | None = Field(default=None, description="Single-backend sugar: 'ec2_ssm' provider configuration")

    @model_validator(mode="after")
    def _synthesize_default_profile(self) -> "_SandboxConfig":
        """Build profiles[default_profile] from the single-backend sugar fields.

        Only runs when no profiles are declared and a top-level type is set, so an
        explicit profiles map always takes precedence.
        """
        if not self.profiles and self.type is not None:
            profile_kwargs: dict[str, Any] = {
                "type": self.type,
                "local_subprocess": self.local_subprocess,
                "docker": self.docker,
                "e2b": self.e2b,
                "daytona": self.daytona,
                "boxd": self.boxd,
                "bedrock_agentcore": self.bedrock_agentcore,
                "kubernetes": self.kubernetes,
                "ec2_ssm": self.ec2_ssm,
            }
            if self.scope is not None:
                profile_kwargs["scope"] = self.scope
            if self.environment is not None:
                profile_kwargs["environment"] = self.environment
            self.profiles = {self.default_profile: _SandboxProfileConfig(**profile_kwargs)}
        return self


class _SecretKubernetesConfig(BaseModel):
    mount_path: str = Field(
        default="/var/run/secrets/agentkernel",
        description="Absolute directory the Kubernetes Secrets are mounted under, one subdirectory per Secret "
        "(<mount_path>/<secret-name>/<KEY>); a key file directly under mount_path is also read. The Helm chart's "
        "secretStore mounts under the default, so set this only for Secrets mounted outside the chart, e.g. by the "
        "Secrets Store CSI driver or as Docker / Compose secrets (/run/secrets). Read only by the kubernetes provider",
    )


class _SecretProviderConfig(BaseModel):
    type: str = Field(
        default="env",
        description="Secret backend: a built-in short name (env, aws_ssm, kubernetes) or a dotted path to a "
        "SecretProvider subclass. 'env' reads the environment variable named by the key. 'aws_ssm' is AWS SSM "
        "Parameter Store and requires secret.prefix. 'kubernetes' reads one file per key from the Kubernetes Secrets "
        "mounted under secret.provider.kubernetes.mount_path. A set, non-empty environment variable named by the key "
        "always wins over the provider.",
    )
    kubernetes: _SecretKubernetesConfig = Field(default_factory=_SecretKubernetesConfig, description="Settings of the kubernetes secret provider")


class _SecretConfig(BaseModel):
    """Configuration for secret resolution (deployment scope, backend, cache)."""

    prefix: str = Field(
        default="",
        description="Deployment scope a provider uses to namespace its secrets, e.g. 'myproduct-dev-agents'. The aws_ssm "
        "provider reads OPENAI_API_KEY from the SSM parameter /ak/{prefix}/openai_api_key. Required by aws_ssm; ignored by env and kubernetes",
    )
    provider: _SecretProviderConfig = Field(default_factory=_SecretProviderConfig, description="Backend the secret values are read from")
    cache_ttl: int = Field(
        default=300,
        ge=0,
        description="Seconds a resolved secret is served from the process cache before it is re-resolved; 0 disables caching",
    )


class _ClaimPathsConfig(BaseModel):
    """Where the OIDC-family providers read the subject and the groups in a validated token."""

    subject: str = Field(
        default="sub", description="Claim path of the subject (a claim name, or dotted segments into a nested claim); a token without it is refused"
    )
    groups: str = Field(
        default="groups",
        description="Claim path of the group list: a claim name, dotted segments into a nested claim (realm_access.roles), or a "
        "namespaced name containing dots such as Auth0's https://acme.com/roles, tried whole first; a missing claim yields no groups",
    )


class _CognitoProviderConfig(BaseModel):
    """Settings of the `cognito` provider."""

    region: str = Field(description="AWS region of the user pool, e.g. eu-west-1")
    user_pool_id: str = Field(description="Cognito user pool id; the issuer is derived from region and pool")
    token_use: Literal["access", "id"] = Field(default="access", description="Required token_use claim: access or id")


class _EntraProviderConfig(BaseModel):
    """Settings of the `entra` provider."""

    tenant_id: str = Field(description="Entra ID tenant; the issuer is derived from it and the tid claim must match")


class _FirebaseProviderConfig(BaseModel):
    """Settings of the `firebase` provider."""

    project_id: str = Field(description="Firebase project id; the issuer and audience are derived from it")


class _StaticPrincipalConfig(BaseModel):
    """One principal of the `static` provider: who a credential authenticates as."""

    subject: str = Field(description="Stable identifier of the principal")
    kind: Literal["user", "agent", "service"] = Field(default="user", description="What the subject is")
    groups: list[str] = Field(default_factory=list, description="Group memberships the provider asserts")
    roles: list[str] = Field(default_factory=list, description="Roles this provider issues directly; a configured role mapper replaces them")
    claims: dict[str, Any] = Field(default_factory=dict, description="Further facts kept on the principal for authorizers and tools")


class _StaticProviderConfig(BaseModel):
    """Settings of the `static` provider: the development, test and CLI provider."""

    principals: dict[str, _StaticPrincipalConfig] = Field(
        default_factory=dict,
        description="Credential secret key -> principal. The key names a secret resolved through the secret capability at "
        "startup; the credential value itself is never written here",
    )


class _IdentityProviderConfig(BaseModel):
    """Which identity provider authenticates inbound credentials, and its settings."""

    # A bring-your-own provider (a dotted-path type) reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    type: str = Field(
        default="oidc",
        description="Identity provider: oidc, cognito, entra, firebase, static, or a dotted path to an IdentityProvider subclass",
    )
    issuer: str | None = Field(default=None, description="OIDC issuer URL; required by oidc, derived by the other built-ins")
    audience: str | None = Field(default=None, description="Audience a token must carry; required by oidc")
    jwks_uri: str | None = Field(default=None, description="JWK set URL; omitted, it is discovered from the issuer")
    algorithms: list[str] = Field(default_factory=lambda: ["RS256", "ES256"], description="Allowed signing algorithms; symmetric ones are refused")
    leeway: int = Field(default=30, ge=0, description="Clock skew in seconds tolerated on exp and nbf")
    required_claims: list[str] = Field(default_factory=list, description="Claims a token must carry beyond the standard set")
    claims: _ClaimPathsConfig = Field(default_factory=_ClaimPathsConfig, description="Claim paths of the subject and the groups")
    cognito: _CognitoProviderConfig | None = Field(default=None, description="Settings of the cognito provider")
    entra: _EntraProviderConfig | None = Field(default=None, description="Settings of the entra provider")
    firebase: _FirebaseProviderConfig | None = Field(default=None, description="Settings of the firebase provider")
    static: _StaticProviderConfig | None = Field(default=None, description="Settings of the static provider")

    @model_validator(mode="after")
    def _check_provider_settings(self) -> "_IdentityProviderConfig":
        """Fail at load time when the named provider cannot be built from the block.

        A dotted-path provider validates its own settings in its constructor.
        """
        key = self.type.lower()
        if key == "oidc":
            if not self.issuer or not self.audience:
                raise AKConfigError("identity.provider.type oidc requires identity.provider.issuer and identity.provider.audience")
        elif key in ("cognito", "entra", "firebase", "static"):
            if getattr(self, key) is None:
                raise AKConfigError(f"identity.provider.type {key} requires the identity.provider.{key} block")
        return self


class _RoleMapperConfig(BaseModel):
    """How roles are derived from what the provider asserted; absent means no roles."""

    # A bring-your-own mapper (a dotted-path type) reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    type: str = Field(default="mapping", description="Role mapper: mapping, or a dotted path to a RoleMapper subclass")
    pass_through: str | None = Field(
        default=None,
        description="Claim path (a claim name, a namespaced name with dots, or dotted segments) whose string or list value becomes roles as it is",
    )
    mapping: dict[str, list[str]] = Field(
        default_factory=dict, description="Group name, or a value of a claim listed in claims, -> the Agent Kernel roles it grants"
    )
    claims: list[str] = Field(
        default_factory=list,
        description=(
            "Claim paths whose string or list values are looked up in mapping beside the groups. Only groups are looked up "
            "by default, since a user sets many of their own claims (a display name, a username, an email address)"
        ),
    )


class _CredentialStoreBackendConfig(BaseModel):
    """What the credential store's backend blocks share: an entry expires with the token it holds.

    The connection models these blocks reuse carry a ``ttl``. A store-wide expiry would keep a credential past
    its token's own expiry, or drop it while the run that needs it is still going, so a value is refused at
    load. How long an inbound credential is kept is ``identity.credentials.inbound_ttl``.
    """

    STORE: ClassVar[str]
    # A store reusing these blocks elsewhere (cost.key_store) names its own section and reason.
    SECTION: ClassVar[str] = "identity.credentials.store"
    TTL_REASON: ClassVar[str] = (
        "each credential expires with the token it holds. Remove the setting; identity.credentials.inbound_ttl caps how "
        "long an inbound credential is kept"
    )

    @field_validator("ttl", check_fields=False)
    @classmethod
    def _reject_ttl(cls, value: int) -> int:
        """Fail a configured TTL with why the store takes none."""
        if value:
            raise AKConfigError(f"{cls.SECTION}.{cls.STORE}.ttl is not supported: {cls.TTL_REASON}")
        return value


class _CredentialRedisConfig(_CredentialStoreBackendConfig, _RedisConfig):
    STORE: ClassVar[str] = "redis"
    ttl: int = Field(default=0, description="Not supported for the credential store: each entry expires with its token. Must stay 0")
    prefix: str = Field(default="ak:cred:", description="Key prefix for Redis credential storage")


class _CredentialValkeyConfig(_CredentialStoreBackendConfig, _ValkeyConfig):
    STORE: ClassVar[str] = "valkey"
    ttl: int = Field(default=0, description="Not supported for the credential store: each entry expires with its token. Must stay 0")
    prefix: str = Field(default="ak:cred:", description="Key prefix for Valkey credential storage")


class _CredentialDynamoDBConfig(_CredentialStoreBackendConfig, _DynamoDBConfig):
    STORE: ClassVar[str] = "dynamodb"
    table_name: str = Field(
        default="ak-credentials",
        description=(
            "DynamoDB table name for the credential store. Table should have a partition key named 'credential_key' (S), "
            "no sort key, and TTL enabled on the 'expiry_time' attribute"
        ),
    )
    ttl: int = Field(default=0, description="Not supported for the credential store: each entry expires with its token. Must stay 0")


class _CredentialStoreConfig(BaseModel):
    """Where credentials are kept between the surface that receives them and the run that uses them."""

    # A bring-your-own store (a dotted-path type) reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    type: str = Field(
        default="in_memory",
        description="Credential store backend: a built-in short name (in_memory, redis, valkey, dynamodb) or a dotted path to a CredentialStore subclass",
    )
    redis: _CredentialRedisConfig | None = None
    valkey: _CredentialValkeyConfig | None = None
    dynamodb: _CredentialDynamoDBConfig | None = None


class _RFC8693ExchangerConfig(BaseModel):
    """Settings of an `rfc8693` token exchanger: the token endpoint it asks, and the client it asks as (#603, spec 10.7).

    An exchange is made as the agent of the run: the client its descriptor's ``identity`` declares. The client named
    here is the default, for an agent that declares none. Unknown keys are refused: a client secret written here
    under a name of its own would otherwise sit in the configuration unread.
    """

    model_config = ConfigDict(extra="forbid")

    token_endpoint: str = Field(
        description="Address of the authorization server's token endpoint, such as https://idp.example/realms/corp/protocol/openid-connect/token"
    )
    client_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Client id an exchange is made as for an agent whose descriptor declares no client of its own (identity.client_id). "
            "Omitted, such an agent gets no token"
        ),
    )
    client_secret_key: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Name of the secret holding that client's secret, resolved through SecretManager (the environment, then the configured "
            "secret provider). Set with client_id, or not at all"
        ),
    )
    client_auth: Literal["basic", "post"] = Field(
        default="basic",
        description=(
            "How the client authenticates at the token endpoint: basic (HTTP Basic, which every authorization server supports) or "
            "post (client_id and client_secret in the request body)"
        ),
    )
    subject_token_type: str = Field(
        default="urn:ietf:params:oauth:token-type:access_token",
        min_length=1,
        description="What the run's inbound credential is, as an RFC 8693 token type identifier. An access token unless the surface is handed something else",
    )
    requested_token_type: str | None = Field(
        default=None,
        min_length=1,
        description="The RFC 8693 token type identifier of the token asked for. Omitted, the authorization server's default, an access token",
    )
    timeout: float = Field(default=10.0, gt=0, description="Seconds to wait for the token endpoint to answer one exchange")

    @model_validator(mode="after")
    def _a_whole_default_client(self) -> "_RFC8693ExchangerConfig":
        """Refuse half a default client: an id with no secret cannot authenticate, and a secret with no id names nobody."""
        if self.client_id is not None and self.client_secret_key is None:
            raise ValueError("client_id is set and client_secret_key is not: the default client is named by both, or by neither")
        if self.client_secret_key is not None and self.client_id is None:
            raise ValueError("client_secret_key is set and client_id is not: the default client is named by both, or by neither")
        return self


class _ExchangerConfig(BaseModel):
    """One token exchanger: how the inbound credential becomes a token for one downstream audience."""

    # A bring-your-own exchanger (a dotted-path type) reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    audience: str = Field(description="The downstream audience this exchanger issues tokens for, matched exactly")
    type: str = Field(
        default="passthrough",
        description=(
            "Exchanger: passthrough (forwards the inbound token unchanged; development only), rfc8693 (OAuth 2.0 Token Exchange at a "
            "token endpoint, made as the run's agent), or a dotted path to a TokenExchanger subclass"
        ),
    )
    scopes: list[str] = Field(default_factory=list, description="Scopes requested for the audience when a tool names none")
    rfc8693: _RFC8693ExchangerConfig | None = Field(
        default=None,
        description="Settings of an rfc8693 exchanger: its token endpoint and its default client. Required by that type, refused by any other",
    )

    @model_validator(mode="after")
    def _check_exchanger_settings(self) -> "_ExchangerConfig":
        """Fail at load time for an ``rfc8693`` exchanger with no block, and for the block under another type.

        The second is the one that matters: ``type`` defaults to ``passthrough``, so an entry that carries the
        block and forgot its type would forward the user's own token to the audience without a word.
        """
        where = f"identity.credentials.exchangers[]: the exchanger for audience '{self.audience}'"
        exchanges = self.type.lower() == "rfc8693"
        if exchanges and self.rfc8693 is None:
            raise AKConfigError(f"{where} is of type rfc8693 and has no rfc8693 block")
        if self.rfc8693 is not None and not exchanges:
            raise AKConfigError(f"{where} has an rfc8693 block and is of type {self.type}; set its type to rfc8693")
        return self


class _CredentialsConfig(BaseModel):
    """Credentials capability: the inbound credential of a run, kept encrypted for the run's tools. Presence enables it.

    Unknown keys are refused: a misspelt ``encryption_key`` silently ignored would keep credentials in plaintext.
    """

    model_config = ConfigDict(extra="forbid")

    store: _CredentialStoreConfig = Field(default_factory=_CredentialStoreConfig, description="Where credentials are kept")
    encryption_key: str | None = Field(
        default=None,
        description=(
            "Secret key name (resolved through the secret capability) of the base64url-encoded 32-byte AES-GCM key credentials "
            "are encrypted with. Required by every store but in_memory"
        ),
    )
    inbound_ttl: int = Field(
        default=300,
        gt=0,
        description="Seconds an inbound credential is kept for its run, at most; one that expires sooner is kept until it expires",
    )
    exchangers: list[_ExchangerConfig] = Field(default_factory=list, description="Token exchangers, one per downstream audience")


class _IdentityConfig(BaseModel):
    """Identity capability: the provider that authenticates callers and the role mapper. Presence enables it."""

    provider: _IdentityProviderConfig = Field(default_factory=_IdentityProviderConfig, description="The identity provider and its settings")
    role_mapper: _RoleMapperConfig | None = Field(
        default=None, description="Derives Principal.roles from the provider's facts; absent means no roles"
    )
    credentials: _CredentialsConfig | None = Field(
        default=None, description="Keeps the inbound credential of a run, encrypted, for the run's tools; absent keeps none"
    )


class _GrantConfig(BaseModel):
    """One grant of the static authorizer: every subject it names holds ``level`` on every agent it names.

    Unknown keys are refused: ``agent:`` written for ``agents:`` has to fail where it is written.
    """

    model_config = ConfigDict(extra="forbid")

    subjects: list[str] = Field(
        description=(
            "Who the grant applies to, one entry or a list: '*' (everyone, anonymous callers included), 'authenticated', "
            "'user:<subject>', 'group:<name>', 'role:<name>', or 'provider:<name>' (a name ending in ':' matches by prefix, "
            "so 'provider:messaging:' is every messaging sender)"
        )
    )
    agents: list[str] = Field(
        description="The agents the grant applies to, one entry or a list: an agent id, '*' (every agent), or 'tag:<name>' (the agents carrying the tag)"
    )
    level: AccessLevel = Field(description="The access level granted: read, write or admin. A principal holds the highest level its grants give")

    @field_validator("subjects", "agents", mode="before")
    @classmethod
    def _one_entry_is_a_list(cls, value: Any) -> Any:
        """Accept a bare string for a single subject or agent, the common case in a hand-written grant."""
        return [value] if isinstance(value, str) else value


class _ToolPolicyConfig(BaseModel):
    """An authorizer's tool policy for one agent: the tier of each tool, and the tools it allows or denies.

    Unknown keys are refused: a misspelt ``deny`` or ``tiers`` silently ignored would leave a tool more
    reachable than the configuration reads.
    """

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(description="The id of the agent the policy applies to")
    tiers: dict[str, AccessLevel] = Field(
        default_factory=dict,
        description=(
            "Tool name -> the lowest level that may call it (read, write or admin). A tool not listed keeps the tier it "
            "declares when it is one of Agent Kernel's own tools, and is read otherwise"
        ),
    )
    allow: list[str] | None = Field(
        default=None, description="When set, the only tools the agent offers, whatever the level; omitted, every tool the level reaches"
    )
    deny: list[str] = Field(default_factory=list, description="Tools the agent never offers, at any level; deny wins over allow")


class _TieredAuthorizerConfig(BaseModel):
    """What every built-in authorizer's section takes: the tool policy Open Agent Kernel applies to the level the
    authorizer answers (#603, spec 10.2).

    Unknown keys are refused: ``tool:`` written for ``tools:`` would drop every tier and deny list beneath
    it without a word.
    """

    model_config = ConfigDict(extra="forbid")

    tools: list[_ToolPolicyConfig] = Field(
        default_factory=list, description="The tool policy, one entry per agent: tiers, an allow-list and a deny list"
    )


class _StaticAuthorizerConfig(_TieredAuthorizerConfig):
    """Settings of the `static` authorizer: its policy, as grants and a per-agent tool policy."""

    grants: list[_GrantConfig] = Field(
        default_factory=list, description="Who holds which level on which agents. With none, every agent is denied to every principal"
    )


class _SubjectMappingConfig(BaseModel):
    """How a policy engine names who is asking: one template per subject form (#603, spec 10.2a).

    The defaults are Open Agent Kernel's own subject forms. Null says the engine has no such subject, and the
    form is never sent. Unknown keys are refused: a misspelt form would keep its default name without a word.
    """

    model_config = ConfigDict(extra="forbid")

    everyone: str | None = Field(
        default="*", description="The engine's name for everyone, anonymous callers included. Takes no placeholder. Null never sends it"
    )
    authenticated: str | None = Field(
        default="authenticated",
        description="The engine's name for any caller a provider or a messaging platform identified. Takes no placeholder. Null never sends it",
    )
    user: str | None = Field(
        default="user:{subject}",
        description=(
            "The engine's name for a user an identity provider authenticated. Placeholders: {subject}, {namespace} and {provider}. "
            "Never sent for a messaging or realtime sender. Null never sends it"
        ),
    )
    group: str | None = Field(
        default="group:{name}", description="The engine's name for a group the caller is in. Placeholder: {name}. Null never sends groups"
    )
    role: str | None = Field(
        default="role:{name}", description="The engine's name for a role the caller holds. Placeholder: {name}. Null never sends roles"
    )
    provider: str | None = Field(
        default="provider:{name}",
        description="The engine's name for the identity provider that vouched for the caller. Placeholder: {name}. Null never sends it",
    )


class _ResourceMappingConfig(BaseModel):
    """How a policy engine names what is asked about: an agent, and a tag agents carry (#603, spec 10.2a)."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(default="agent:{id}", description="The engine's name for an agent. Placeholder: {id}")
    tag: str | None = Field(
        default="tag:{name}",
        description="The engine's name for a tag, asked about for every tag an agent carries. Placeholder: {name}. Null when the engine holds no policy on tags",
    )


class _LevelMappingConfig(BaseModel):
    """What a policy engine calls each access level: the action, relation or permission asked about (#603, spec 10.2a)."""

    model_config = ConfigDict(extra="forbid")

    read: str | None = Field(default="read", description="The engine's name for the read level. Null when the engine has none, and it is never asked")
    write: str | None = Field(
        default="write", description="The engine's name for the write level. Null when the engine has none, and it is never asked"
    )
    admin: str | None = Field(
        default="admin", description="The engine's name for the admin level. Null when the engine has none, and it is never asked"
    )


class _ToolMappingConfig(BaseModel):
    """How a policy engine that decides tools itself is asked about one (#603, spec 10.2a)."""

    model_config = ConfigDict(extra="forbid")

    resource: str = Field(default="tool:{agent}/{tool}", description="The engine's name for a tool of an agent. Placeholders: {agent} and {tool}")
    action: str = Field(default="call", description="The engine's name for calling a tool. Placeholders: {agent} and {tool}")
    names: dict[str, str] = Field(
        default_factory=dict, description="Tool name -> the name the engine knows the tool by, used for {tool}. A tool not listed keeps its own name"
    )


class _AuthorizerMappingConfig(BaseModel):
    """The names a policy engine knows subjects, resources, levels and tools by (#603, spec 10.2a).

    The defaults are Open Agent Kernel's own, so an engine loaded with a policy written for OAK needs no mapping.
    New fields because the names are facts about an external system: nothing already configured can stand in
    for them. Their reader is ``AuthorizerMapping``.
    """

    model_config = ConfigDict(extra="forbid")

    subject: _SubjectMappingConfig = Field(default_factory=_SubjectMappingConfig, description="How the engine names who is asking")
    resource: _ResourceMappingConfig = Field(default_factory=_ResourceMappingConfig, description="How the engine names an agent and a tag")
    levels: _LevelMappingConfig = Field(default_factory=_LevelMappingConfig, description="What the engine calls the read, write and admin levels")
    tool: _ToolMappingConfig | None = Field(
        default=None,
        description=(
            "Present, the engine decides each tool call itself and is asked about a tool under these names. "
            "Absent, the engine answers levels and the section's tools policy decides tools"
        ),
    )


class _EngineAuthorizerConfig(_TieredAuthorizerConfig):
    """What the section of every policy-engine authorizer takes: the tool policy, and the engine's names (#603, spec 10.2a)."""

    mapping: _AuthorizerMappingConfig = Field(
        default_factory=_AuthorizerMappingConfig, description="The names the engine knows subjects, resources, levels and tools by"
    )

    def decides_tools_twice(self) -> bool:
        """Say whether the section states a tool policy beside ``mapping.tool``.

        Once the engine is asked about tools, a deny list here would be dropped without a word, so the block
        refuses the pair (``_AuthorizationConfig``, which knows the section's name for the error).
        """
        return bool(self.tools) and self.mapping.tool is not None


class _CasbinAuthorizerConfig(_EngineAuthorizerConfig):
    """Settings of the `casbin` authorizer: a Casbin model and policy file, read once when the process starts (#603, spec 10.3)."""

    model: str | None = Field(
        default=None,
        description=(
            "Path to a Casbin model file, for a policy with rules of its own shape; its request must be (subject, resource, action). "
            "Omitted, the model Open Agent Kernel packages: `p, <subject>, <resource>, <action>` rules, and `g, <subject>, <subject>` "
            "to give one subject what another holds"
        ),
    )
    policy: str = Field(
        description="Path to the Casbin policy file (CSV rules), read once at startup. A relative path is read from the working directory"
    )


class _OpenFGASubjectMappingConfig(_SubjectMappingConfig):
    """How OpenFGA names who is asking: the two defaults it cannot take as they are, and nothing else (#603, spec 10.4)."""

    everyone: str | None = Field(
        default=None,
        description=(
            "The object everyone is a member of, as type:id. Takes no placeholder. Null, the default, sends nothing: a model grants "
            "everyone with a public tuple of its own (user:*), which every question already reaches"
        ),
    )
    authenticated: str | None = Field(
        default="access:authenticated",
        description=(
            "The object any caller a provider or a messaging platform identified is a member of, as type:id. Takes no placeholder. "
            "Null never sends it"
        ),
    )


class _OpenFGAMappingConfig(_AuthorizerMappingConfig):
    """The names an OpenFGA model knows subjects, resources, levels and tools by, each object a type:id (#603, spec 10.4)."""

    subject: _OpenFGASubjectMappingConfig = Field(
        default_factory=_OpenFGASubjectMappingConfig,
        description="How the model names who is asking: the user, and each object the caller is a member of",
    )


class _OpenFGAAuthorizerConfig(_EngineAuthorizerConfig):
    """Settings of the `openfga` authorizer: the store it asks, and the names that store's model uses (#603, spec 10.4)."""

    api_url: str = Field(description="Address of the OpenFGA HTTP API, such as http://openfga:8080")
    store_id: str = Field(description="Id of the OpenFGA store that holds the policy")
    authorization_model_id: str | None = Field(
        default=None,
        description="Id of the authorization model to ask. Omitted, the store's latest: a model written later is used as soon as it is written",
    )
    api_token_key: str | None = Field(
        default=None,
        description=(
            "Name of the secret holding the API token sent with each request, resolved through SecretManager (the environment, then the "
            "configured secret provider). Omitted, no token is sent"
        ),
    )
    timeout: float = Field(
        default=5.0, gt=0.1, description="Seconds to wait for OpenFGA to answer one request; more than 0.1. A request is not retried"
    )
    membership_relation: str = Field(
        default="member",
        description=(
            "The relation between a caller and each group, role, provider and other object it is a member of. The caller's memberships "
            "are sent with each question under it, and never written to the store"
        ),
    )
    mapping: _OpenFGAMappingConfig = Field(
        default_factory=_OpenFGAMappingConfig, description="The names the store's model knows subjects, resources, levels and tools by"
    )


class _AuthZENSubjectPropertiesConfig(BaseModel):
    """The name each fact about a caller is sent under, as a property of an AuthZEN subject (#603, spec 10.5).

    A decision point decides on attributes, and its policy has names of its own for them (Cerbos reads a
    caller's roles from ``cerbos.roles``). The defaults are the facts' own names. Null leaves a fact out. New
    fields because the names are facts about an external system: nothing already configured can stand in for
    them. Unknown keys are refused: a misspelt fact would keep its default name without a word.
    """

    model_config = ConfigDict(extra="forbid")

    subjects: str | None = Field(
        default="subjects",
        min_length=1,
        description=(
            "The property holding every name the caller goes by, in the names of the mapping (user:alice, group:support, ...): what a "
            "policy written like static grants matches on. Null never sends it"
        ),
    )
    groups: str | None = Field(
        default="groups",
        min_length=1,
        description="The property holding the groups the caller is in, as its provider reported them. Null never sends it",
    )
    roles: str | None = Field(
        default="roles", min_length=1, description="The property holding the roles the configured role mapper gave the caller. Null never sends it"
    )
    provider: str | None = Field(
        default="provider",
        min_length=1,
        description="The property holding the identity provider that vouched for the caller, such as oidc or messaging:slack. Null never sends it",
    )
    namespace: str | None = Field(
        default="namespace",
        min_length=1,
        description=(
            "The property holding the scope the caller's subject is unique within (an OIDC issuer, a Slack team id). Left out for an "
            "anonymous caller, which has none. Null never sends it"
        ),
    )
    anonymous: str | None = Field(
        default="anonymous", min_length=1, description="The property saying whether nothing authenticated the caller, a boolean. Null never sends it"
    )

    @model_validator(mode="after")
    def _one_fact_per_name(self) -> "_AuthZENSubjectPropertiesConfig":
        """Refuse two facts under one name: the second would replace the first in the subject sent."""
        named: dict[str, str] = {}
        for fact, name in self.model_dump().items():
            if name is None:
                continue
            if name in named:
                raise ValueError(f"{named[name]} and {fact} would both be sent as '{name}': a property holds one of them")
            named[name] = fact
        return self


class _AuthZENAuthorizerConfig(_EngineAuthorizerConfig):
    """Settings of the `authzen` authorizer: the decision point it asks, and the names that decision point's policy uses (#603, spec 10.5)."""

    pdp_url: str = Field(
        description=(
            "Base address of the policy decision point, such as https://pdp.internal: the Authorization API 1.0 is asked under it, at "
            "/access/v1/evaluation and /access/v1/evaluations"
        )
    )
    token_key: str | None = Field(
        default=None,
        description=(
            "Name of the secret holding the token sent with each request as a bearer token, resolved through SecretManager (the environment, "
            "then the configured secret provider). Omitted, no token is sent"
        ),
    )
    timeout: float = Field(default=5.0, gt=0, description="Seconds to wait for the decision point to answer one request")
    batch_size: int = Field(
        default=50,
        ge=1,
        description=(
            "The most evaluations one request carries. A decision that needs more (a catalog listing over many agents) is asked in several "
            "requests. A decision point limits a request in its own way, which nothing here can read"
        ),
    )
    subject_properties: _AuthZENSubjectPropertiesConfig = Field(
        default_factory=_AuthZENSubjectPropertiesConfig,
        description="The name each fact about the caller is sent under, as a property of the subject; null leaves a fact out",
    )


class _AuthorizationConfig(BaseModel):
    """Authorization capability: which authorizer decides, and each built-in backend's settings. Presence enables it.

    A built-in backend keeps its settings in a section named after it (``static``, ``casbin``, ``openfga``, ``authzen``),
    and the block refuses any other key for one: a policy written beside ``type``, or under a misspelt section, would be
    dropped without a word. A bring-your-own authorizer (a dotted-path type) reads the settings of its own
    from ``model_extra``, and owns its policy.
    """

    model_config = ConfigDict(extra="allow")

    # The built-in backends, each with a section of its own name that its type requires.
    _SECTIONS: ClassVar[tuple[str, ...]] = ("static", "casbin", "openfga", "authzen")

    type: str = Field(
        default="static",
        description=(
            "Authorizer: static, casbin, openfga, authzen, or a dotted path to an Authorizer subclass. cedar is a reserved name, not shipped yet"
        ),
    )
    static: _StaticAuthorizerConfig | None = Field(default=None, description="Settings of the static authorizer: its grants and tool policy")
    casbin: _CasbinAuthorizerConfig | None = Field(
        default=None, description="Settings of the casbin authorizer: its model and policy files, its tool policy and the names its policy uses"
    )
    openfga: _OpenFGAAuthorizerConfig | None = Field(
        default=None, description="Settings of the openfga authorizer: the store it asks, its tool policy and the names the store's model uses"
    )
    authzen: _AuthZENAuthorizerConfig | None = Field(
        default=None,
        description="Settings of the authzen authorizer: the decision point it asks, its tool policy and the names the decision point's policy uses",
    )

    @model_validator(mode="after")
    def _check_authorizer_settings(self) -> "_AuthorizationConfig":
        """Fail at load time for a key the block does not take, or a built-in backend whose section is missing.

        A dotted-path authorizer is there to read the keys of its own, and validates them in its constructor.
        """
        unknown = sorted(self.model_extra or {})
        if unknown and "." not in self.type:
            names = ", ".join(f"authorization.{key}" for key in unknown)
            takes = f"type, {', '.join(self._SECTIONS[:-1])} and {self._SECTIONS[-1]}"
            raise AKConfigError(f"{names} is not a setting of the authorization block; it takes {takes}")
        backend = self.type.lower()
        if backend in self._SECTIONS and getattr(self, backend) is None:
            raise AKConfigError(f"authorization.type {backend} requires the authorization.{backend} block")
        for name in self._SECTIONS:
            section = getattr(self, name)
            # Raised here, where the section's name is known: an error from inside the section would not say which.
            if isinstance(section, _EngineAuthorizerConfig) and section.decides_tools_twice():
                raise AKConfigError(f"authorization.{name}.tools and authorization.{name}.mapping.tool both decide tools; keep one")
        return self


class _RegistryStoreConfig(BaseModel):
    """What the registry's store blocks share: a descriptor does not expire.

    The connection models these blocks reuse carry a ``ttl``. The registry cannot honour one: nothing
    registers a hosted agent again while its process runs, so an expiry would drop running agents from the
    catalog, A2A, MCP and AG-UI. A value is refused at load rather than accepted and left to do that.
    """

    STORE: ClassVar[str]

    @field_validator("ttl", check_fields=False)
    @classmethod
    def _reject_ttl(cls, value: int) -> int:
        """Fail a configured TTL with why the registry takes none, instead of expiring the agents it lists."""
        if value:
            raise AKConfigError(
                f"registry.{cls.STORE}.ttl is not supported: agent descriptors do not expire, since nothing registers "
                "a running agent again. Remove the setting; an agent that was retired is deleted from the store by its id"
            )
        return value


class _RegistryRedisConfig(_RegistryStoreConfig, _RedisConfig):
    STORE: ClassVar[str] = "redis"
    ttl: int = Field(default=0, description="Not supported for the agent registry: descriptors do not expire. Must stay 0")
    prefix: str = Field(default="ak:registry:", description="Key prefix for Redis agent registry storage")


class _RegistryValkeyConfig(_RegistryStoreConfig, _ValkeyConfig):
    STORE: ClassVar[str] = "valkey"
    ttl: int = Field(default=0, description="Not supported for the agent registry: descriptors do not expire. Must stay 0")
    prefix: str = Field(default="ak:registry:", description="Key prefix for Valkey agent registry storage")


class _RegistryDynamoDBConfig(_RegistryStoreConfig, _DynamoDBConfig):
    STORE: ClassVar[str] = "dynamodb"
    table_name: str = Field(
        default="ak-agent-registry",
        description="DynamoDB table name for the agent registry. Table should have a partition key named 'agent_id' (S) and no sort key",
    )
    ttl: int = Field(default=0, description="Not supported for the agent registry: descriptors do not expire. Must stay 0")


class _RegistryAgentOverlayConfig(BaseModel):
    """The catalog fields a deployment sets for one agent, over what the agent's code declares.

    Every field is optional; one left out keeps the value the adapter or `Module.describe` gave it.
    Unknown keys are refused rather than ignored: a misspelt `surfaces` or `visibility` would
    otherwise leave an agent more exposed than the configuration reads.
    """

    model_config = ConfigDict(extra="forbid")

    version: str | None = Field(default=None, description="The agent's version, as its catalog entry and A2A card report it")
    description: str | None = Field(default=None, description="Catalog text for people and other agents; never the agent's instructions")
    owner: str | None = Field(default=None, description="The subject that owns the agent")
    tags: list[str] | None = Field(default=None, description="Free-form labels; a grant's 'tag:<name>' selects the agents carrying one")
    visibility: Literal["private", "internal", "public"] | None = Field(default=None, description="Who may see the agent in the catalog")
    surfaces: list[AgentSurface] | None = Field(
        default=None,
        description=(
            "The protocol surfaces the agent is served on (rest, a2a, mcp, agui); [] is no surface. Omitted keeps what the "
            "agent's code declared with Module.describe, which is every surface when it declared none"
        ),
    )
    identity: AgentIdentitySpec | None = Field(default=None, description="How the agent identifies itself when it acts as a principal")


class _RegistryConfig(BaseModel):
    """Agent registry: where agent descriptors are kept, and the per-agent catalog overlay.

    Absent, or with the default type, descriptors live in the memory of the process that hosts the
    agents. A store-backed type shares them, so a process lists agents another process hosts.

    Unknown keys are refused, as they are under an agent: ``agent:`` written for ``agents:`` would
    otherwise drop every restriction beneath it without a word. A bring-your-own registry is built with
    no arguments, so nothing else reads a key of its own here.
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(
        default="in_memory",
        description="Agent registry backend: a built-in short name (in_memory, redis, valkey, dynamodb) or a dotted path to an AgentRegistry subclass",
    )
    redis: _RegistryRedisConfig | None = None
    valkey: _RegistryValkeyConfig | None = None
    dynamodb: _RegistryDynamoDBConfig | None = None
    agents: dict[str, _RegistryAgentOverlayConfig] = Field(
        default_factory=dict, description="Catalog fields set per agent id, over the ones the agent's code declares"
    )


class _AGUIStateConfig(BaseModel):
    """Opt-in for the AG-UI shared-state tools (`get_agui_state` / `update_agui_state`)."""

    enabled: bool = Field(default=False, description="Expose the AG-UI state tools to agents")
    agents: list[str] | None = Field(default=None, description="Agent names the tools attach to; omitted = all agents")


class _AGUIClientContextConfig(BaseModel):
    """Opt-in for the read-only AG-UI client-context tools (forwarded props and context)."""

    enabled: bool = Field(
        default=False,
        description="Expose the read-only AG-UI client-context tools (forwarded props and context) to agents",
    )
    agents: list[str] | None = Field(default=None, description="Agent names the tools attach to; omitted = all agents")


class _AGUIConfig(_SurfaceConfig):
    """Parameterizes a mounted AGUIRequestHandler. Mounting the handler is what enables AG-UI;
    this block never switches the surface on. The two nested blocks do switch on agent-facing tools."""

    SURFACE: ClassVar[str] = "agui"

    prefix: str = Field(default="/agui", description="Route prefix for the AG-UI surface")
    default_agent: str | None = Field(default=None, description="Agent served on the bare prefix route")
    state: _AGUIStateConfig = Field(default_factory=_AGUIStateConfig)
    client_context: _AGUIClientContextConfig = Field(default_factory=_AGUIClientContextConfig)


class _CostGatewayConfig(BaseModel):
    """The LLM gateway every model call goes through, and its admin API (#954)."""

    # A dotted-path gateway reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    type: str = Field(description="LLM gateway: litellm, agentgateway, or a dotted path to an LLMGateway subclass")
    base_url: str = Field(description="The gateway's model endpoint")
    admin_url: str = Field(
        default="",
        description="The gateway's admin API; empty uses base_url (LiteLLM). Required for Agentgateway: its admin port, e.g. http://agentgateway:15000",
    )
    admin_key: str = Field(default="", description="Admin credential; empty reads the secret named by admin_key_key. Agentgateway takes none")
    admin_key_key: str = Field(default="LLM_GATEWAY_ADMIN_KEY", description="Secret name the admin credential is read from when admin_key is empty")


class _CostBudgetDefaultConfig(BaseModel):
    """The budget each new user is given."""

    model_config = ConfigDict(extra="forbid")

    max_budget: float = Field(gt=0, description="Spend limit in the gateway's currency (USD for both built-ins)")
    duration: str = Field(description="Budget period in the gateway's own format (LiteLLM: 30d, 1mo; Agentgateway: 720h, 30d)")


class _CostBudgetConfig(BaseModel):
    """The default budget, and who may change a user's budget."""

    model_config = ConfigDict(extra="forbid")

    default: _CostBudgetDefaultConfig | None = Field(default=None, description="Budget given to each new user; absent = new users have no budget")
    authorizer: str | None = Field(default=None, description="Dotted path to a BudgetChangeAuthorizer; absent = every budget change is refused")


class _CostKeyStoreBackendConfig(_CredentialStoreBackendConfig):
    """What the user-key store's backend blocks share: a user's gateway key is kept until it is replaced."""

    SECTION: ClassVar[str] = "cost.key_store"
    TTL_REASON: ClassVar[str] = "a user's gateway key does not expire. Remove the setting"


class _CostKeyRedisConfig(_CostKeyStoreBackendConfig, _CredentialRedisConfig):
    ttl: int = Field(default=0, description="Not supported for the user-key store: a user's gateway key does not expire. Must stay 0")
    prefix: str = Field(default="ak:cost:key:", description="Key prefix for Redis user-key storage")


class _CostKeyValkeyConfig(_CostKeyStoreBackendConfig, _CredentialValkeyConfig):
    ttl: int = Field(default=0, description="Not supported for the user-key store: a user's gateway key does not expire. Must stay 0")
    prefix: str = Field(default="ak:cost:key:", description="Key prefix for Valkey user-key storage")


class _CostKeyDynamoDBConfig(_CostKeyStoreBackendConfig, _CredentialDynamoDBConfig):
    table_name: str = Field(default="ak-cost-keys", description="DynamoDB table for user keys: partition key 'user_key' (S), no sort key")
    ttl: int = Field(default=0, description="Not supported for the user-key store: a user's gateway key does not expire. Must stay 0")


class _CostKeyStoreConfig(BaseModel):
    """Where each user's gateway key is kept, encrypted."""

    # A bring-your-own store (a dotted-path type) reads its own settings from ``model_extra``.
    model_config = ConfigDict(extra="allow")

    type: str = Field(default="in_memory", description="User-key store: in_memory, redis, valkey, dynamodb, or a dotted path to a UserKeyStore")
    encryption_key: str | None = Field(
        default=None,
        description="Secret name holding the base64url 32-byte key user keys are encrypted with; required by shared stores",
    )
    redis: _CostKeyRedisConfig | None = None
    valkey: _CostKeyValkeyConfig | None = None
    dynamodb: _CostKeyDynamoDBConfig | None = None


class _CostConfig(BaseModel):
    """Cost management through an LLM gateway (#954): per-user gateway keys, budgets and usage.

    The gateway meters, prices and enforces budgets; Agent Kernel provisions each user's key, sets the default
    budget, and reads usage back.
    """

    model_config = ConfigDict(extra="forbid")

    gateway: _CostGatewayConfig = Field(description="The LLM gateway every model call goes through")
    budget: _CostBudgetConfig = Field(default_factory=_CostBudgetConfig, description="Default budget and who may change budgets")
    key_store: _CostKeyStoreConfig = Field(default_factory=_CostKeyStoreConfig, description="Where per-user gateway keys are kept, encrypted")


class AKConfig(YamlBaseSettingsModified):
    """Root configuration, loaded from config.yaml and `AK_`-prefixed environment variables."""

    session: _SessionStoreConfig = Field(
        description="Agent session / memory related configurations",
        default_factory=_SessionStoreConfig,
    )
    api: _APIConfig = Field(description="REST API related configurations", default_factory=_APIConfig)
    websocket_api: _WebSocketAPIConfig = Field(description="WebSocket API related configurations", default_factory=_WebSocketAPIConfig)
    a2a: _A2AConfig = Field(description="Agent to Agent related configurations", default_factory=_A2AConfig)
    mcp: _MCPConfig = Field(
        description="Model Context Protocol related configurations",
        default_factory=_MCPConfig,
    )
    slack: _SlackConfig = Field(description="Slack related configurations", default_factory=_SlackConfig)
    livekit: _LiveKitConfig = Field(description="LiveKit related configurations", default_factory=_LiveKitConfig)
    whatsapp: _WhatsAppConfig = Field(description="WhatsApp related configurations", default_factory=_WhatsAppConfig)
    messenger: _MessengerConfig = Field(description="Facebook Messenger related configurations", default_factory=_MessengerConfig)
    instagram: _InstagramConfig = Field(description="Instagram Business API related configurations", default_factory=_InstagramConfig)
    telegram: _TelegramConfig = Field(description="Telegram Bot related configurations", default_factory=_TelegramConfig)
    teams: _TeamsConfig = Field(description="Microsoft Teams related configurations", default_factory=_TeamsConfig)
    gmail: _GmailConfig = Field(description="Gmail related configurations", default_factory=_GmailConfig)
    multimodal: _MultimodalConfig = Field(description="Multimodal attachment memory configurations", default_factory=_MultimodalConfig)
    thread: _ThreadStoreConfig | None = Field(
        default=None,
        description="Conversation Thread Support configurations (store backend, naming). The feature is served by mounting AgentThreadRequestHandler; this block only parameterizes it.",
    )

    agui: _AGUIConfig = Field(description="AG-UI integration configurations", default_factory=_AGUIConfig)
    schedule: _ScheduleConfig | None = Field(
        default=None,
        description="Scheduling capability configurations (trigger provider, task store, tool scoping). Absent = the capability is disabled.",
    )

    okf: _OKFConfig | None = Field(
        default=None,
        description="Open Knowledge Format capability configurations (bundles and the agents that consume, produce, or curate them). Absent = the capability is disabled.",
    )

    trace: _TraceConfig = Field(description="Tracing related configurations", default_factory=_TraceConfig)
    guardrail: _GuardrailConfig = Field(description="Guardrail related configurations", default_factory=_GuardrailConfig)
    sandbox: _SandboxConfig = Field(description="Sandbox capability configurations", default_factory=_SandboxConfig)
    secret: _SecretConfig = Field(description="Secret resolution configurations", default_factory=_SecretConfig)
    identity: _IdentityConfig | None = Field(
        default=None,
        description="Identity capability configurations (the provider that authenticates callers, the role mapper). Absent = every request is the anonymous principal.",
    )
    authorization: _AuthorizationConfig | None = Field(
        default=None,
        description="Authorization capability configurations (the authorizer that decides who may use which agent and tool, and the settings of each built-in backend). Absent = nothing is restricted.",
    )
    registry: _RegistryConfig | None = Field(
        default=None,
        description="Agent registry configurations (the backend that keeps agent descriptors, the per-agent catalog overlay). Absent = an in-memory registry with no overlay.",
    )
    cost: _CostConfig | None = Field(
        default=None,
        description="Cost management through an LLM gateway: per-user gateway keys, budgets, usage. Absent = the capability is disabled.",
    )
    a2ui: _A2UIConfig = Field(description="A2UI labelling capability configurations", default_factory=_A2UIConfig)
    execution: _ExecutionConfig = Field(description="Execution mode and queue related configurations", default_factory=_ExecutionConfig)
    logging: _LoggingConfig = Field(description="Logging related configurations", default_factory=_LoggingConfig)
    library_version: str = Field(default=_get_ak_version(), description="Library version")

    _instance: ClassVar[Optional["AKConfig"]] = None
    # Reentrant because configure_from_config() calls AKConfig.get() again
    _instance_lock: ClassVar[RLock] = RLock()

    @classmethod
    def get(cls) -> "AKConfig":
        """Return the AKConfig singleton, creating it on first access.

        Loading lazily keeps `import agentkernel` free of config.yaml reads, so
        processes that never touch the configuration (e.g. the CLI test harness)
        never load it. Logging is configured together with the first load since
        its settings come from this config.
        """
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    # Set before configuring logging: configure_from_config()
                    # re-enters get() and must see the instance
                    cls._instance = AKConfig()
                    try:
                        from .logger import AKLogger

                        AKLogger.configure_from_config()
                    except Exception:
                        cls._instance = None
                        raise
        return cls._instance

    @classmethod
    def _reset(cls):
        """Clear the cached singleton so the next get() reloads the config.

        Logging is not reconfigured on reload: AKLogger keeps its _initialized
        guard, matching the previous configure-once-at-import behavior.
        """
        cls._instance = None
