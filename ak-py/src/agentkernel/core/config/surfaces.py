"""The protocol surface sections: ``api``, ``websocket_api``, ``a2a``, ``mcp``, ``agui`` and ``a2ui``."""

from typing import Any, ClassVar

from pydantic import BaseModel, Field, model_validator

from ..util.factory import AKConfigError
from .backends import _DynamoDBConfig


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
