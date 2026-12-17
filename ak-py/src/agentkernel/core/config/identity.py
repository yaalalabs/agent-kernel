"""The ``identity`` section: identity providers, the role mapper, credentials and token exchange, grants and tool policies."""

from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..model import AccessLevel
from ..util.factory import AKConfigError
from .backends import _DynamoDBConfig, _RedisConfig, _ValkeyConfig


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

    @field_validator("ttl", check_fields=False)
    @classmethod
    def _reject_ttl(cls, value: int) -> int:
        """Fail a configured TTL with why the credential store takes none."""
        if value:
            raise AKConfigError(
                f"identity.credentials.store.{cls.STORE}.ttl is not supported: each credential expires with the token it "
                "holds. Remove the setting; identity.credentials.inbound_ttl caps how long an inbound credential is kept"
            )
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
