"""The ``registry`` section: the agent registry store and the per-agent catalog overlay."""

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..model import AgentIdentitySpec, AgentSurface
from ..util.factory import AKConfigError
from .backends import _DynamoDBConfig, _RedisConfig, _ValkeyConfig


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
