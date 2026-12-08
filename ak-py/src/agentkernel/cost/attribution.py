"""Who an LLM call is charged to (#954, spec.md "Attribution")."""

from typing import ClassVar

from ..core.base import Agent, Session
from ..core.model import Principal
from .errors import GatewayAttributionError
from .model import Attribution


class AttributionResolver:
    """Builds an Attribution from the run in progress, or from what the caller names outside one."""

    ANONYMOUS_USER_ID: ClassVar[str] = "anonymous"

    @staticmethod
    def user_id_of(principal: Principal | None) -> str:
        """
        The gateway user a principal is charged as: `{issuer}|{subject}`, the key core's ownership checks use.
        Every anonymous caller shares one user (design.md decision 2).
        :param principal: The run's principal, or None.
        :return: The user id.
        """
        if principal is None or principal.is_anonymous:
            return AttributionResolver.ANONYMOUS_USER_ID
        # Only the anonymous principal has no namespace (the OIDC issuer), so a signed-in id always has two parts.
        return f"{principal.namespace}|{principal.subject}"

    @classmethod
    def current(cls, *, user_id: str | None = None, session_id: str | None = None) -> Attribution:
        """
        The attribution of a call made now.
        :param user_id: The user to charge; wins over the run's principal (a call outside a run).
        :param session_id: The session to record; wins over the current session.
        :return: The attribution.
        :raises GatewayAttributionError: With no run in progress and no explicit user: the call is not sent.
        """
        session = Session.current()
        if user_id is None:
            # A run always publishes a principal (an anonymous run publishes Principal.anonymous()), so a session
            # without one is not in a run: fail closed rather than charge the shared anonymous user.
            principal = session.get_principal() if session is not None else None
            if principal is None:
                raise GatewayAttributionError("an LLM call outside a run needs an explicit user_id to be attributed")
            user_id = cls.user_id_of(principal)
        agent = Agent.current()
        return Attribution(
            user_id=user_id,
            session_id=session_id or (session.id if session else None),
            agent_id=agent.name if agent else None,
            request_id=session.get_request_id() if session else None,
        )
