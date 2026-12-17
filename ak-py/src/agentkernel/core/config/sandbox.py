"""The ``sandbox`` section: sandbox providers, profiles, policies and the execution broker."""

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .execution import _QueuesConfig, _ResponseStoreConfig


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
