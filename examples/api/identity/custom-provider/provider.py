"""A bring-your-own identity provider: signed API keys for services.

`identity.provider.type` in config.yaml names this class by its dotted path. Open Agent Kernel builds it
once, with the whole `identity.provider` block, and from then on every surface (REST, A2A, MCP, AG-UI,
WebSocket, the CLI) authenticates through it: no route knows what kind of credential it is.

A key is `ak_<key id>_<signature>`, where the signature is an HMAC-SHA256 of the key id under a signing
secret. The provider holds the secret and the list of key ids it still accepts, so a key is checked
without a database, and one is revoked by removing its id from config.yaml.

Mint a key for an id listed in config.yaml (the signing secret is read from the environment):

    API_KEY_SIGNING_SECRET=<secret> python provider.py reporting
"""

import hashlib
import hmac
import re
import sys
from typing import Any

from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import AuthenticationError, IdentityProvider, RequestContext
from agentkernel.secret import SecretManager, SecretNotFoundError


class ApiKeyProvider(IdentityProvider):
    """Authenticates `ak_<key id>_<signature>` keys and yields a service principal for each."""

    # The value of `Principal.provider` for everyone this provider authenticates. A grant of the
    # `authorization` block can name them all as `provider:api_key`.
    name = "api_key"

    PREFIX = "ak"
    _KEY_ID = re.compile(r"[a-z0-9-]{1,64}")

    def __init__(self, config: Any):
        """
        :param config: The `identity.provider` block. A provider selected by dotted path reads the
            settings of its own from `config.model_extra`: here `signing_secret`, `key_issuer` and `keys`.
        :raises AKConfigError: Naming the setting that cannot be used. Raised while the app starts,
            so a provider that could authenticate nobody never serves a request.
        """
        settings = config.model_extra or {}
        secret_name = settings.get("signing_secret")
        if not isinstance(secret_name, str) or not secret_name:
            raise AKConfigError("identity.provider.signing_secret must name the secret that holds the signing secret")
        try:
            # Resolved through the secret capability: an environment variable by default, a managed
            # store (AWS SSM, Kubernetes Secrets) when config.yaml selects one. Never written in YAML.
            secret = SecretManager.current().get(secret_name)
        except SecretNotFoundError as error:
            raise AKConfigError(f"identity.provider.signing_secret: secret '{secret_name}' not found") from error
        if not secret:
            raise AKConfigError(f"identity.provider.signing_secret: secret '{secret_name}' is empty")
        self._secret = secret.encode("utf-8")

        self._issuer = settings.get("key_issuer")
        if not isinstance(self._issuer, str) or not self._issuer:
            raise AKConfigError(
                "identity.provider.key_issuer must name who issues the keys; it becomes each principal's namespace"
            )

        keys = settings.get("keys")
        if not isinstance(keys, dict) or not keys:
            raise AKConfigError("identity.provider.keys lists no key id; list at least one")
        for key_id in keys:
            if not isinstance(key_id, str) or not self._KEY_ID.fullmatch(key_id):
                raise AKConfigError(
                    f"identity.provider.keys: '{key_id}' is not a key id (lowercase letters, digits and hyphens)"
                )
        # The facts kept for each key id, which become the principal's claims.
        self._keys: dict[str, dict[str, Any]] = {key_id: dict(facts or {}) for key_id, facts in keys.items()}

    async def authenticate(self, credential: str, context: RequestContext | None = None) -> Principal:
        """Return the service principal of a key this provider signed and still accepts.

        :raises AuthenticationError: For anything else. The reason is written to the server's log;
            the caller is only ever told "Unauthorized".
        """
        prefix, _, rest = credential.partition("_")
        key_id, _, signature = rest.partition("_")
        if prefix != self.PREFIX or not self._KEY_ID.fullmatch(key_id) or not signature:
            raise AuthenticationError("the credential is not an API key")
        # Compared in constant time, and before the key id is looked up, so neither a wrong
        # signature nor an unknown key id can be told apart by how long the answer takes.
        signed = hmac.compare_digest(signature.encode("utf-8"), self._signature(self._secret, key_id).encode("utf-8"))
        facts = self._keys.get(key_id)
        if not signed or facts is None:
            raise AuthenticationError(
                "the API key is not signed by this deployment, or its key id is no longer accepted"
            )
        # A provider returns the facts it can vouch for and never writes `roles`: those come from
        # the configured role mapper, which reads the `tier` claim here.
        return Principal(
            subject=key_id,
            kind="service",
            provider=self.name,
            namespace=self._issuer,
            claims={"key_id": key_id, **facts},
        )

    @classmethod
    def mint(cls, key_id: str, secret: str) -> str:
        """Return the API key for a key id, signed with the secret."""
        if not cls._KEY_ID.fullmatch(key_id):
            raise ValueError(f"'{key_id}' is not a key id (lowercase letters, digits and hyphens)")
        return f"{cls.PREFIX}_{key_id}_{cls._signature(secret.encode('utf-8'), key_id)}"

    @staticmethod
    def _signature(secret: bytes, key_id: str) -> str:
        return hmac.new(secret, key_id.encode("utf-8"), hashlib.sha256).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: API_KEY_SIGNING_SECRET=<secret> python provider.py <key id>")
    print(ApiKeyProvider.mint(sys.argv[1], SecretManager.current().get("API_KEY_SIGNING_SECRET")))
