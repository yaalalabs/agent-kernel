"""The ``secret`` section: secret resolution providers."""

from pydantic import BaseModel, Field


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
