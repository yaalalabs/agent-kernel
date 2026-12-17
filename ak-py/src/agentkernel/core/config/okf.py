"""The ``okf`` section: Open Knowledge Format bundles and the agents that use them."""

from pydantic import BaseModel, Field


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
