"""The ``authorization`` section: the tiered, static, Casbin, OpenFGA and AuthZEN authorizers and their mappings."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..util.factory import AKConfigError
from .identity import _GrantConfig, _ToolPolicyConfig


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
