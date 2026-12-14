"""The static identity provider, plus acting for an end user.

An application that serves its own users calls Agent Kernel with one service credential. To have a run (and its
gateway spend) charged to one of its users, it names that user in `X-On-Behalf-Of`. Only a caller in the `apps`
group may do so. The run's principal is then the end user, in a namespace of their own (`end-users`), with the
application kept as its `actor`. The application can therefore never act as a principal of config.yaml.
"""

import re
from typing import Any

from agentkernel.core.model import Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity import AuthenticationError, RequestContext
from agentkernel.identity.provider.static import StaticIdentityProvider


class OnBehalfProvider(StaticIdentityProvider):
    """Authenticates as the static provider does; a trusted app may name the end user a request is for."""

    name = "on_behalf"
    HEADER = "x-on-behalf-of"
    TRUSTED_GROUP = "apps"
    END_USER_NAMESPACE = "end-users"
    _SUBJECT = re.compile(r"[a-z0-9._-]{1,64}")

    def __init__(self, config: Any) -> None:
        """
        :param config: The `identity.provider` block; its `static.principals` list the callers, as for `static`.
        :raises AKConfigError: If the block lists no principals.
        """
        if config.static is None:
            raise AKConfigError(
                "identity.provider: on_behalf.OnBehalfProvider needs the identity.provider.static block"
            )
        super().__init__({key: entry.model_dump() for key, entry in config.static.principals.items()})

    async def authenticate(self, credential: str, context: RequestContext | None = None) -> Principal:
        caller = await super().authenticate(credential, context)
        subject = (context.headers or {}).get(self.HEADER) if context is not None else None
        if subject is None:
            return caller
        # The reasons are logged; the caller is only ever told "Unauthorized".
        if self.TRUSTED_GROUP not in caller.groups:
            raise AuthenticationError(f"{caller.subject} may not act for an end user")
        if not self._SUBJECT.fullmatch(subject):
            raise AuthenticationError(f"'{subject}' is not an end user id")
        return Principal(subject=subject, provider=self.name, namespace=self.END_USER_NAMESPACE, actor=caller)
