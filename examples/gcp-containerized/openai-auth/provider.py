"""A bring-your-own identity provider for an app behind GCP API Gateway: it authenticates the caller, not the gateway.

API Gateway checks the caller's Google identity token (the `authorizer` block of deploy/main.tf), then calls Cloud
Run as itself. So the `Authorization` header Cloud Run receives carries the gateway's own token, and the caller's
header arrives as `X-Forwarded-Authorization`. The built-in `oidc` provider reads only `Authorization`: it would
check the gateway's token and refuse it. This provider is the `oidc` provider pointed at the forwarded header.

`identity.provider.type` in config.yaml names it by its dotted path, and Open Agent Kernel builds it once with the
whole `identity.provider` block: the `issuer`, `audience` and `jwks_uri` of Google's identity tokens, the values
the gateway's authorizer checks.
"""

from typing import Any

from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import AuthenticationError, OIDCIdentityProvider, RequestAuthenticator, RequestContext


class ForwardedCallerProvider(OIDCIdentityProvider):
    """Validates the caller's Google identity token from `X-Forwarded-Authorization`, where API Gateway puts it."""

    # The value of `Principal.provider` for every caller it authenticates.
    name = "google"

    FORWARDED_HEADER = "x-forwarded-authorization"  # request header names arrive lowercased

    def __init__(self, config: Any):
        """
        :param config: The `identity.provider` block: `issuer`, `audience` and `jwks_uri` as the `oidc` provider
            takes them, and `claims` when the subject or the groups are read from other claims.
        :raises AKConfigError: When `issuer` or `audience` is missing, while the app starts.
        """
        if not config.issuer or not config.audience:
            raise AKConfigError(
                "identity.provider.issuer and identity.provider.audience must name the tokens API Gateway accepts"
            )
        super().__init__(
            config.issuer,
            config.audience,
            jwks_uri=config.jwks_uri,
            algorithms=config.algorithms,
            leeway=config.leeway,
            required_claims=config.required_claims,
            subject_claim=config.claims.subject,
            groups_claim=config.claims.groups,
        )

    async def authenticate(self, credential: str, context: RequestContext | None = None) -> Principal:
        """Return the principal of the caller whose token API Gateway forwarded.

        `credential` is whatever `Authorization` carries, the gateway's own token on the gateway's path; it is not
        looked at, since the caller is the one in the forwarded header. That token is checked as the `oidc`
        provider checks any token: signature, issuer, audience and expiry. A request with no `Authorization`
        header is never handed to a provider: it runs as the anonymous principal, which config.yaml's
        `authorization` block grants nothing.

        :raises AuthenticationError: When the request carries no forwarded bearer token, or the token is refused.
        """
        headers = (context.headers if context is not None else None) or {}
        token = RequestAuthenticator.bearer_token(headers.get(self.FORWARDED_HEADER))
        if token is None:
            raise AuthenticationError(
                "no X-Forwarded-Authorization bearer token: the request did not come through API Gateway"
            )
        return await super().authenticate(token, context)
