"""RFC8693TokenExchanger: OAuth 2.0 Token Exchange at a token endpoint, made as the run's agent (#603, spec 10.7)."""

import asyncio
import base64
import logging
import math
import re
import time
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import quote_plus, urlsplit

import httpx

from ...core.model import AgentIdentitySpec, Principal
from ...core.util.factory import AKConfigError
from ...secret import SecretManager, SecretNotFoundError
from ..errors import CredentialError
from .exchange import IssuedToken, TokenExchanger

if TYPE_CHECKING:
    from ...core.config import _ExchangerConfig


class RFC8693TokenExchanger(TokenExchanger):
    """Exchanges the run's inbound credential for a token for one audience, at an authorization server's token endpoint.

    The request is the token exchange grant of RFC 8693: the inbound credential as the ``subject_token``, the
    audience and the scopes asked for, and nothing else of the run. No ``actor_token`` is sent: the agent acts
    through the client the exchange is made as, and the authorization server records it as the party the token
    was issued to.

    That client is the agent's own, the one its descriptor's ``identity`` declares (``client_id``, and
    ``client_secret_key`` naming its secret), so an authorization server decides per agent what it may exchange.
    An agent that declares none exchanges as the default client of the exchanger's entry, when it names one. An
    agent that declares half a client is refused: it is never given the default in place of the one that was
    meant. A client's secret is read through ``SecretManager`` for each exchange, so one that is rotated is
    picked up; the default client's is also read once when the exchanger is built, to find a missing one at startup.

    The client authenticates by HTTP Basic, its id and its secret form-encoded before they are Base64-encoded
    as RFC 6749 section 2.3.1 has it (an authorization server that follows it decodes them again), or in the
    request body when the entry says ``client_auth: post``.

    The issued token expires ``expires_in`` seconds from now. Without one it expires when its own ``exp`` claim
    says, read without verifying it, and without either it expires now, so the broker hands it over and keeps no
    copy. What the broker may keep is a token of its own for the audience, so ``cacheable`` is true.

    A refusal is a ``CredentialError`` carrying the endpoint's ``error`` code and nothing else of its answer; the
    description is logged at debug level, with the subject token and the client's secret struck out should it
    quote them. A request that gets no answer raises what the HTTP client raised, which the broker reports by its
    type. One synchronous HTTP client is kept and asked on a worker thread, and a redirect is not followed: the
    subject token and the client's secret go to the endpoint that was named.
    """

    cacheable: ClassVar[bool] = True
    GRANT_TYPE: ClassVar[str] = "urn:ietf:params:oauth:grant-type:token-exchange"
    SETTING: ClassVar[str] = "identity.credentials.exchangers[].rfc8693"

    # What an `error` must look like to be repeated: a short code. Anything else an endpoint writes there stays unread.
    _ERROR_CODE: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_.-]{1,64}")
    # How much of a refusal's description the debug log keeps.
    _LOGGED: ClassVar[int] = 500
    _log = logging.getLogger("ak.identity.credential.rfc8693")

    def __init__(self, config: "_ExchangerConfig", *, secrets: SecretManager | None = None, transport: httpx.BaseTransport | None = None):
        """
        :param config: The exchanger's entry in ``identity.credentials.exchangers``, with its ``rfc8693`` block.
        :param secrets: The secret manager client secrets are read through; the process-wide one when omitted.
        :param transport: An httpx transport for tests; None uses the network.
        :raises AKConfigError: Naming the setting, for an entry with no ``rfc8693`` block, a token endpoint that is
            not an address, or a default client whose secret cannot be read. Nothing is sent to the endpoint.
        """
        super().__init__(config)
        settings = config.rfc8693
        if settings is None:
            raise AKConfigError(
                f"identity.credentials.exchangers[]: the exchanger for audience '{self.audience}' is of type rfc8693 and has no rfc8693 block"
            )
        self._endpoint = self._address(settings.token_endpoint)
        self._client_auth = settings.client_auth
        self._subject_token_type = settings.subject_token_type
        self._requested_token_type = settings.requested_token_type
        self._secrets = secrets
        self._default: tuple[str, str] | None = None
        if settings.client_id is not None and settings.client_secret_key is not None:
            self._default = (settings.client_id, settings.client_secret_key)
            self._check_default_secret(settings.client_secret_key)
        # One client for the life of the exchanger, as the authzen authorizer keeps one: building a client costs
        # milliseconds and a new connection a handshake. It is synchronous, so it belongs to no event loop.
        self._client = httpx.Client(timeout=settings.timeout, follow_redirects=False, transport=transport)

    async def exchange(self, inbound: str, audience: str, scopes: list[str], actor: Principal | None, agent: AgentIdentitySpec) -> IssuedToken:
        # Off the event loop: the client is synchronous, and reading a client's secret may be a call to a secret store.
        return await asyncio.to_thread(self._exchange, inbound, audience, list(scopes), agent)

    def _exchange(self, inbound: str, audience: str, scopes: list[str], agent: AgentIdentitySpec) -> IssuedToken:
        """Make one exchange.

        :raises CredentialError: If there is no client to ask as, the endpoint refuses, or its answer holds no token.
        """
        client_id, client_secret = self._asking_as(agent, audience)
        form = {
            "grant_type": self.GRANT_TYPE,
            "subject_token": inbound,
            "subject_token_type": self._subject_token_type,
            "audience": audience,
        }
        if scopes:
            form["scope"] = " ".join(scopes)
        if self._requested_token_type is not None:
            form["requested_token_type"] = self._requested_token_type
        headers = {"Accept": "application/json"}
        if self._client_auth == "basic":
            headers["Authorization"] = self._basic(client_id, client_secret)
        else:
            form["client_id"] = client_id
            form["client_secret"] = client_secret
        response = self._client.post(self._endpoint, data=form, headers=headers)
        if response.status_code != httpx.codes.OK:
            raise self._refusal(response, audience, inbound, client_secret)
        answer = self._json(response)
        if not isinstance(answer, dict):
            raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer that is not a JSON object")
        token = answer.get("access_token")
        if not isinstance(token, str) or not token:
            raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer with no token")
        token_type = answer.get("token_type")
        return IssuedToken(
            access_token=token,
            expires_at=self._expires_at(answer.get("expires_in"), token),
            token_type=token_type if isinstance(token_type, str) and token_type else "Bearer",
        )

    def _asking_as(self, agent: AgentIdentitySpec, audience: str) -> tuple[str, str]:
        """Return the client an exchange for an agent is made as: its id and its secret.

        :raises CredentialError: Naming the agent, when it declares half a client, when neither it nor the entry
            names one, or when the client's secret cannot be read.
        """
        if agent.client_id or agent.client_secret_key:
            if not agent.client_secret_key:
                raise CredentialError(
                    f"agent '{agent.subject}' declares a client_id and no client_secret_key: its identity needs both to exchange a token"
                )
            if not agent.client_id:
                raise CredentialError(
                    f"agent '{agent.subject}' declares a client_secret_key and no client_id: its identity needs both to exchange a token"
                )
            return agent.client_id, self._secret_of(agent.client_secret_key, audience, f"agent '{agent.subject}'")
        if self._default is None:
            raise CredentialError(
                f"the token exchange for audience '{audience}' has no client to ask as: agent '{agent.subject}' declares none in its identity, "
                "and the exchanger names no default"
            )
        client_id, secret_key = self._default
        return client_id, self._secret_of(secret_key, audience, "the exchanger's default client")

    def _secret_of(self, key: str, audience: str, whose: str) -> str:
        """Read a client's secret for one exchange.

        :raises CredentialError: Naming the secret, never its value, when it is missing, empty or cannot be read.
        """
        secret: str | None = None
        problem = ""
        try:
            secret = self._read(key)
        except SecretNotFoundError:
            problem = f"secret '{key}' not found"
        except ValueError:
            # The key is not repeated: one that is no name may be the secret itself, written where its name belongs.
            problem = "its client_secret_key is not the name of a secret"
        except Exception as e:
            problem = type(e).__name__
        if not problem and not secret:
            problem = f"secret '{key}' is empty"
        if problem or secret is None:
            # Raised outside the handlers, so what the secret store raised is neither the cause nor the context.
            raise CredentialError(f"the token exchange for audience '{audience}' has no client secret for {whose}: {problem}")
        return secret

    def _check_default_secret(self, key: str) -> None:
        """Refuse, while the exchanger is built, a default client whose secret is missing, empty or not a secret's name."""
        where = f"{self.SETTING}.client_secret_key for audience '{self.audience}'"
        secret: str | None = None
        problem = ""
        try:
            secret = self._read(key)
        except SecretNotFoundError as e:
            problem = f": secret '{key}' not found: {e}"
        except ValueError:
            problem = " is not the name of a secret"
        if not problem and not secret:
            problem = f": secret '{key}' is empty"
        if problem:
            raise AKConfigError(f"{where}{problem}")

    def _read(self, key: str) -> str | None:
        """Read a secret through the manager handed over, else the process-wide one as it is now."""
        manager = self._secrets if self._secrets is not None else SecretManager.current()
        return manager.get(key)

    @staticmethod
    def _basic(client_id: str, client_secret: str) -> str:
        """Return the HTTP Basic header of a client, as RFC 6749 section 2.3.1 has it.

        The id and the secret are each form-encoded before they are joined and Base64-encoded. An authorization
        server that follows the RFC (Keycloak does) decodes them again, so a secret sent as it is would arrive as
        another one wherever it holds a ``+`` or a ``%``.
        """
        pair = f"{quote_plus(client_id)}:{quote_plus(client_secret)}"
        return "Basic " + base64.b64encode(pair.encode("ascii")).decode("ascii")

    def _expires_at(self, expires_in: Any, token: str) -> float:
        """Return when an issued token expires: by ``expires_in``, else by its own ``exp``, else now."""
        now = time.time()
        lifetime = self._finite(expires_in)
        if lifetime is not None:
            return now + lifetime
        # Read without verifying it: the claim decides how long a copy is kept, and nothing else.
        exp = self._finite(self._expiry(token))
        return exp if exp is not None else now

    @staticmethod
    def _finite(value: Any) -> float | None:
        """Return a JSON number as a float, or None for anything else: a boolean, a string, and a number that is not finite."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        """Return the JSON a response holds, or None when it holds none."""
        try:
            return response.json()
        except ValueError:
            return None

    def _refusal(self, response: httpx.Response, audience: str, inbound: str, client_secret: str) -> CredentialError:
        """Return the error for an answer that is not a token: the endpoint's error code when it gave one, else the status.

        The description an endpoint adds is logged at debug level and is no part of the error: it is written for
        whoever sets the exchange up, and may quote what was sent.
        """
        body = self._json(response)
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, str) or not self._ERROR_CODE.fullmatch(error):
            return CredentialError(f"the token exchange for audience '{audience}' failed: HTTP {response.status_code}")
        description = body.get("error_description")
        if isinstance(description, str) and description:
            # Struck out before the text is cut, so neither can be left in part.
            for quoted, named in ((inbound, "<subject token>"), (client_secret, "<client secret>")):
                if quoted:
                    description = description.replace(quoted, named)
            self._log.debug(
                f"The token endpoint refused the exchange for audience '{audience}' (HTTP {response.status_code}, {error}): "
                f"{description[: self._LOGGED]}"
            )
        return CredentialError(f"the token exchange for audience '{audience}' was refused: {error}")

    def _address(self, token_endpoint: str) -> str:
        """Return the token endpoint, refusing one that is no address or that carries credentials."""
        try:
            address = urlsplit(token_endpoint)
            credentials = address.username is not None or address.password is not None
            usable = address.scheme in ("http", "https") and bool(address.hostname) and not address.fragment
        except ValueError:
            credentials, usable = False, False
        if credentials:
            # Not repeated in the message: it holds a password.
            raise AKConfigError(
                f"{self.SETTING}.token_endpoint for audience '{self.audience}' carries credentials: "
                "name the client in client_id and its secret in client_secret_key"
            )
        if not usable:
            raise AKConfigError(
                f"{self.SETTING}.token_endpoint ('{token_endpoint}') for audience '{self.audience}' is not an http or https address with no fragment"
            )
        return token_endpoint
