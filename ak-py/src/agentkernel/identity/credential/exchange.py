"""Token exchange (#603): how the inbound credential of a run becomes a token for one downstream audience.

Two exchangers ship. ``passthrough`` forwards the inbound token as it came, for development, so the seam is
exercised end to end. ``rfc8693`` (``rfc8693.py``, design 13.2) is OAuth 2.0 Token Exchange at a token endpoint,
made as the run's agent. A deployment that needs another flow brings one by dotted path; the names of the flows a
later release will ship are reserved and refused.
"""

import base64
import binascii
import json
import logging
import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ...core.model import AgentIdentitySpec, Principal
from ...core.util.factory import AKConfigError, require_extra, resolve_dotted

if TYPE_CHECKING:
    from ...core.config import _CredentialsConfig, _ExchangerConfig


class IssuedToken(BaseModel):
    """A token an exchanger issued for one audience. Its ``repr`` leaves the token out."""

    model_config = ConfigDict(frozen=True)

    access_token: str = Field(repr=False, description="The token, sent to the audience as its bearer credential")
    expires_at: float = Field(description="When the token expires, in UNIX epoch seconds")
    token_type: str = Field(default="Bearer", description="How the token is presented")


class TokenExchanger(ABC):
    """Turns a run's inbound credential into a token for one audience.

    Built from its ``identity.credentials.exchangers[]`` entry: ``audience`` is what the broker matches a request
    against, exactly, and ``scopes`` what it asks for when a tool names none. A bring-your-own exchanger reads
    settings of its own from ``config.model_extra``. An exchanger never logs a token.
    """

    cacheable: ClassVar[bool] = True
    """Whether the broker may cache what this exchanger issues. False for a token that is the inbound one."""

    def __init__(self, config: "_ExchangerConfig"):
        """
        :param config: The exchanger's entry in ``identity.credentials.exchangers``.
        """
        self.audience = config.audience
        self.scopes = list(config.scopes)

    @abstractmethod
    async def exchange(self, inbound: str, audience: str, scopes: list[str], actor: Principal | None, agent: AgentIdentitySpec) -> IssuedToken:
        """
        :param inbound: The run's inbound credential.
        :param audience: The audience the token is for.
        :param scopes: The scopes asked for.
        :param actor: The agent acting for the user, for an exchange that records who acts (RFC 8693 ``actor_token``).
        :param agent: How the run's agent identifies itself: its subject, always set, and the client it exchanges
            as (``client_id``, and ``client_secret_key`` naming its secret) when its descriptor declares one.
        :return: The issued token.
        """

    def issued_to(self, agent: AgentIdentitySpec) -> str:
        """
        Says who a token exchanged for an agent is issued to, as far as this exchanger decides it. The broker
        keeps the tokens it caches apart by the answer, so one issued to a client is never served to a run that
        exchanges as another: after an agent is given another client, or while two deployments that share a
        credential store name different ones.

        :param agent: How the run's agent identifies itself.
        :return: The client's id; empty when the exchanger asks as nobody in particular. The default is the
            client the agent declares. An exchanger that falls back to a client of its own names that one.
        """
        return agent.client_id or ""

    def issued_by(self) -> str:
        """
        Says where and how a token exchanged here is issued, beyond the client it is issued to: the issuer this
        exchanger asks and what it asks for. The broker keeps the tokens it caches apart by the answer too, so
        two deployments that share a credential store and name the same client, but exchange at different
        endpoints or for another type of token, never serve each other's tokens.

        :return: A description of the issuing settings; empty by default, for an exchanger with none.
        """
        return ""

    @staticmethod
    def _expiry(token: str) -> float | None:
        """
        Reads the ``exp`` claim of a JWT without verifying it. Nothing may trust the claim beyond deciding how long
        a copy of the token is kept: whoever takes the token verifies it.

        :param token: A token.
        :return: The expiry in epoch seconds, or None when the token is not a JWT or carries no numeric ``exp``.
        """
        parts = token.split(".")
        if len(parts) != 3:
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        except (binascii.Error, ValueError):
            return None
        exp = payload.get("exp") if isinstance(payload, dict) else None
        return float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None


class PassthroughTokenExchanger(TokenExchanger):
    """Forwards the inbound token unchanged. For development only, and says so when it is built.

    The token is reported to expire with the inbound credential: at its ``exp`` claim when one can be read, and
    never later than ``inbound_ttl`` from now. It is never cached: the token is the user's own, and a copy in the
    store would outlive the run it was kept for.
    """

    cacheable: ClassVar[bool] = False
    _log = logging.getLogger("ak.identity.credential.exchange")

    def __init__(self, config: "_ExchangerConfig", inbound_ttl: int):
        """
        :param config: The exchanger's entry.
        :param inbound_ttl: ``identity.credentials.inbound_ttl``.
        """
        super().__init__(config)
        self._inbound_ttl = inbound_ttl
        self._log.warning(f"passthrough exchanger configured for {config.audience}: the inbound token is forwarded as-is; dev only")

    async def exchange(self, inbound: str, audience: str, scopes: list[str], actor: Principal | None, agent: AgentIdentitySpec) -> IssuedToken:
        # The identity provider verified the token when the run's request was authenticated; its `exp` only caps how long a copy is kept.
        expires_at = time.time() + self._inbound_ttl
        exp = self._expiry(inbound)
        return IssuedToken(access_token=inbound, expires_at=min(exp, expires_at) if exp is not None else expires_at)


class TokenExchangerFactory:
    """Builds the exchangers ``identity.credentials.exchangers`` lists."""

    RESERVED: ClassVar[tuple[str, ...]] = ("entra_obo", "id_jag")
    """Exchange flows a later release will ship; refused now, so a configuration written for one fails loudly."""

    @staticmethod
    def create(config: "_ExchangerConfig", inbound_ttl: int) -> TokenExchanger:
        """
        :param config: One entry of ``identity.credentials.exchangers``. ``type`` is ``passthrough`` or ``rfc8693``,
            matched whatever its case, or a dotted path to a ``TokenExchanger`` subclass, built with the entry.
        :param inbound_ttl: ``identity.credentials.inbound_ttl``.
        :return: The exchanger.
        :raises AKConfigError: If the type is reserved, unknown, or a dotted path that does not resolve to one, or
            the exchanger's own settings cannot be used.
        :raises ImportError: If the type needs an extra that is not installed, naming the extra.
        """
        key = config.type.lower()
        if key == "passthrough":
            return PassthroughTokenExchanger(config, inbound_ttl)
        if key == "rfc8693":
            with require_extra("auth", "identity.credentials.exchangers[].type: rfc8693"):
                from .rfc8693 import RFC8693TokenExchanger

            return RFC8693TokenExchanger(config)
        if key in TokenExchangerFactory.RESERVED:
            raise AKConfigError(f"identity.credentials.exchangers[].type: {key} is not shipped yet; use a dotted path")
        if "." not in config.type:
            raise AKConfigError(
                f"unknown token exchanger type '{config.type}'; expected passthrough, rfc8693 or a dotted path to a TokenExchanger subclass"
            )
        return resolve_dotted(config.type, base=TokenExchanger)(config)

    @staticmethod
    def create_all(config: "_CredentialsConfig") -> dict[str, TokenExchanger]:
        """
        :param config: The ``identity.credentials`` block.
        :return: Each exchanger by the audience it serves.
        :raises AKConfigError: If an entry cannot be built, or two entries serve one audience.
        """
        exchangers: dict[str, TokenExchanger] = {}
        for entry in config.exchangers:
            if entry.audience in exchangers:
                raise AKConfigError(f"identity.credentials.exchangers lists two exchangers for audience '{entry.audience}'")
            exchangers[entry.audience] = TokenExchangerFactory.create(entry, config.inbound_ttl)
        return exchangers
