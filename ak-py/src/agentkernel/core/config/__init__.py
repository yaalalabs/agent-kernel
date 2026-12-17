"""AKConfig, the root configuration, built from the section models in this package's modules."""

import importlib.metadata
from threading import RLock
from typing import ClassVar, Optional

from pydantic import Field

from ..util.config_yaml_util import YamlBaseSettingsModified

# Every section model is re-exported: callers import private models such as _ExecutionConfig from here
from .authorization import (
    _AuthorizationConfig,
    _AuthorizerMappingConfig,
    _AuthZENAuthorizerConfig,
    _AuthZENSubjectPropertiesConfig,
    _CasbinAuthorizerConfig,
    _EngineAuthorizerConfig,
    _LevelMappingConfig,
    _OpenFGAAuthorizerConfig,
    _OpenFGAMappingConfig,
    _OpenFGASubjectMappingConfig,
    _ResourceMappingConfig,
    _StaticAuthorizerConfig,
    _SubjectMappingConfig,
    _TieredAuthorizerConfig,
    _ToolMappingConfig,
)
from .backends import _CosmosDBConfig, _DynamoDBConfig, _FirestoreConfig, _RedisConfig, _ValkeyConfig
from .execution import (
    _ExecutionConfig,
    _InMemoryQueueConfig,
    _InputQueueConfig,
    _KafkaQueueConfig,
    _NatsQueueConfig,
    _OutputQueueConfig,
    _PubSubQueueConfig,
    _QueuesConfig,
    _RealtimeConfig,
    _ResponseStoreConfig,
    _ResponseStoreDynamoDBConfig,
    _ResponseStoreRedisConfig,
    _ResponseStoreValkeyConfig,
    _ServiceBusQueueConfig,
)
from .identity import (
    _ClaimPathsConfig,
    _CognitoProviderConfig,
    _CredentialDynamoDBConfig,
    _CredentialRedisConfig,
    _CredentialsConfig,
    _CredentialStoreBackendConfig,
    _CredentialStoreConfig,
    _CredentialValkeyConfig,
    _EntraProviderConfig,
    _ExchangerConfig,
    _FirebaseProviderConfig,
    _GrantConfig,
    _IdentityConfig,
    _IdentityProviderConfig,
    _RFC8693ExchangerConfig,
    _RoleMapperConfig,
    _StaticPrincipalConfig,
    _StaticProviderConfig,
    _ToolPolicyConfig,
)
from .messaging import _GmailConfig, _InstagramConfig, _LiveKitConfig, _MessengerConfig, _SlackConfig, _TeamsConfig, _TelegramConfig, _WhatsAppConfig
from .multimodal import _MultimodalConfig, _MultimodalStorageDynamoDBConfig, _MultimodalStorageRedisConfig
from .observability import _GuardrailConfig, _GuardrailParamConfig, _LoggingConfig, _LogLevelConfig, _TraceConfig
from .okf import _OKFConfig, _OKFDatabaseConfig
from .registry import (
    _RegistryAgentOverlayConfig,
    _RegistryConfig,
    _RegistryDynamoDBConfig,
    _RegistryRedisConfig,
    _RegistryStoreConfig,
    _RegistryValkeyConfig,
)
from .sandbox import (
    _E2B_KERNELS,
    _ExecutionBrokerConfig,
    _SandboxBedrockAgentCoreConfig,
    _SandboxBoxdConfig,
    _SandboxConfig,
    _SandboxDaytonaConfig,
    _SandboxDockerConfig,
    _SandboxE2BConfig,
    _SandboxEC2SSMConfig,
    _SandboxIdentityConfig,
    _SandboxKubernetesConfig,
    _SandboxLocalSubprocessConfig,
    _SandboxPackageInstallConfig,
    _SandboxPolicyConfig,
    _SandboxProfileConfig,
    _SandboxProviderPackageConfig,
    _SandboxProviderRuntimeConfig,
)
from .schedule import (
    _ScheduleConfig,
    _ScheduleEventBridgeConfig,
    _ScheduleProviderConfig,
    _ScheduleStoreConfig,
    _ScheduleStoreDynamoDBConfig,
    _ScheduleStoreRedisConfig,
    _ScheduleStoreValkeyConfig,
)
from .secret import _SecretConfig, _SecretKubernetesConfig, _SecretProviderConfig
from .session import _SessionCacheConfig, _SessionConnectionStoreConfig, _SessionStoreConfig
from .surfaces import (
    _A2AConfig,
    _A2UIConfig,
    _AGUIClientContextConfig,
    _AGUIConfig,
    _AGUIStateConfig,
    _APIConfig,
    _MCPConfig,
    _RoutesConfig,
    _SurfaceConfig,
    _WebSocketAPIConfig,
)
from .thread import (
    _ThreadCosmosDBConfig,
    _ThreadDynamoDBConfig,
    _ThreadFirestoreConfig,
    _ThreadNamingConfig,
    _ThreadRedisConfig,
    _ThreadStoreConfig,
    _ThreadValkeyConfig,
)


def _get_ak_version() -> str:
    try:
        return importlib.metadata.version("agentkernel")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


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
                        from ..logger import AKLogger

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
