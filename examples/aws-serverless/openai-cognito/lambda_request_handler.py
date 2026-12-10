from typing import Any

from agentkernel.aws import Lambda


@Lambda.register("/whoami", method="GET")
def whoami_route(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """The caller, as the authorizer Lambda established it from the Cognito access token."""
    principal = Lambda.principal(event)
    return {
        "subject": principal.subject,
        "provider": principal.provider,
        "namespace": principal.namespace,
        "groups": sorted(principal.groups),
        "username": principal.claims.get("username"),
        "client_id": principal.claims.get("client_id"),
    }


# Accepts each chat request and puts it on the SQS input queue; the agent runner Lambda runs the agent.
handler = Lambda.handler
