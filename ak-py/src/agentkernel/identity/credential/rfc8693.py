"""RFC8693TokenExchanger: OAuth 2.0 Token Exchange at a token endpoint, made as the run's agent (#603, spec 10.7)."""

import asyncio
import base64
import json
import logging
import math
import re
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import quote, quote_plus, urlsplit

import httpx

from ...core.model import AgentIdentitySpec, Principal
from ...core.util.factory import AKConfigError
from ...secret import SecretManager, SecretNotFoundError
from ..errors import CredentialError
from ..http import ServiceHttp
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

    The answer is held to what was asked for. A tool sends the token as a bearer token, so an answer whose
    ``issued_token_type`` is another type than the one requested (an access token unless the entry names one),
    or whose access token is not a ``Bearer`` one (``N_A``, ``DPoP``), is a failure and no token.

    A refusal is a ``CredentialError`` carrying the endpoint's ``error`` code and nothing else of its answer; the
    description is logged at debug level, with the subject token and the client's secret struck out should it
    quote them, raw or as they were sent. An ``error`` that repeats any of what was sent is no code and is not
    repeated. A request that gets no answer raises what the HTTP client raised, which the broker reports by its
    type. One synchronous HTTP client is kept and asked on a worker thread. It keeps no cookie, so nothing an
    answer set travels with the next caller's token, and a redirect is not followed: the subject token and the
    client's secret go to the endpoint that was named.
    """

    cacheable: ClassVar[bool] = True
    GRANT_TYPE: ClassVar[str] = "urn:ietf:params:oauth:grant-type:token-exchange"
    ACCESS_TOKEN_TYPE: ClassVar[str] = "urn:ietf:params:oauth:token-type:access_token"
    SETTING: ClassVar[str] = "identity.credentials.exchangers[].rfc8693"

    # What an `error` must look like to be repeated: a short code. Anything else an endpoint writes there stays unread.
    _ERROR_CODE: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_.-]{1,64}")
    # The fewest characters of a credential an error may share with it before it is no longer repeated.
    _SHARED_RUN: ClassVar[int] = 8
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
        if ServiceHttp.is_plain_to_another_host(self._endpoint):
            # Not refused: a mesh or a tunnel may encrypt the hop, which nothing here can see.
            self._log.warning(
                f"{self.SETTING}.token_endpoint for audience '{self.audience}' is plain http to another host: the caller's token and the "
                "client's secret are sent unencrypted unless the network between them encrypts. Use https outside development"
            )
        self._client_auth = settings.client_auth
        self._subject_token_type = settings.subject_token_type
        self._requested_token_type = settings.requested_token_type
        self._secrets = secrets
        self._default: tuple[str, str] | None = None
        if settings.client_id is not None and settings.client_secret_key is not None:
            self._default = (settings.client_id, settings.client_secret_key)
            self._check_default_secret(settings.client_secret_key)
        # One client for the life of the exchanger, as the authzen authorizer keeps one: building a client costs
        # milliseconds and a new connection a handshake. It is synchronous, so it belongs to no event loop, and
        # every caller shares it, so it keeps no cookie an answer sets.
        self._client = httpx.Client(timeout=settings.timeout, follow_redirects=False, transport=transport, cookies=ServiceHttp.no_cookies())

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
        # What must not come back in an error or a log line, under the name it is struck out as.
        sent = {inbound: "<subject token>", client_secret: "<client secret>"}
        if self._client_auth == "basic":
            headers["Authorization"] = self._basic(client_id, client_secret)
            sent[headers["Authorization"].removeprefix("Basic ")] = "<client secret>"
        else:
            form["client_id"] = client_id
            form["client_secret"] = client_secret
        response = self._client.post(self._endpoint, data=form, headers=headers)
        if response.status_code != httpx.codes.OK:
            raise self._refusal(response, audience, sent)
        answer = self._json(response)
        if not isinstance(answer, dict):
            raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer that is not a JSON object")
        token = answer.get("access_token")
        if not isinstance(token, str) or not token:
            raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer with no token")
        return IssuedToken(
            access_token=token, expires_at=self._expires_at(answer.get("expires_in"), token), token_type=self._token_type(answer, audience)
        )

    def _token_type(self, answer: dict[str, Any], audience: str) -> str:
        """Return how the issued token is presented, refusing an answer that is not what was asked for.

        RFC 8693 section 2.2.1 has the endpoint say what it issued (``issued_token_type``) and how it is used
        (``token_type``: ``Bearer``, or ``N_A`` for a token that is no access token). A tool sends what it gets as
        a bearer token, so an ID token handed back for an access token, or a token bound to a proof nobody here
        makes, must not reach it. An endpoint that leaves a field out is not refused for that alone.

        :raises CredentialError: For a token of another type than the one asked for, or one presented in any way
            but as a bearer token: ``N_A`` (no access token) is accepted only when something else than an access
            token was asked for by name. Neither field is repeated: both are the endpoint's to write.
        """
        wanted = self._requested_token_type or self.ACCESS_TOKEN_TYPE
        issued = answer.get("issued_token_type")
        if isinstance(issued, str) and issued and issued != wanted:
            raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer whose token is not of the type asked for")
        token_type = answer.get("token_type")
        if not isinstance(token_type, str) or not token_type:
            return "Bearer"
        # Compared without case, as RFC 6749 section 7.1 reads a token type.
        presented = token_type.lower()
        if presented == "bearer" or (presented == "n_a" and wanted != self.ACCESS_TOKEN_TYPE):
            return token_type
        raise CredentialError(f"the token exchange for audience '{audience}' failed: an answer whose token is not a bearer token")

    def issued_by(self) -> str:
        # The endpoint, the type of token it is shown and the type asked for: each changes what is issued.
        return json.dumps([self._endpoint, self._subject_token_type, self._requested_token_type or self.ACCESS_TOKEN_TYPE])

    def issued_to(self, agent: AgentIdentitySpec) -> str:
        # The client `_asking_as` exchanges as: the agent's own when it declares one, else the entry's default.
        if agent.client_id is not None or agent.client_secret_key is not None:
            return agent.client_id if agent.client_id and agent.client_secret_key else ""
        return self._default[0] if self._default is not None else ""

    def _asking_as(self, agent: AgentIdentitySpec, audience: str) -> tuple[str, str]:
        """Return the client an exchange for an agent is made as: its id and its secret.

        :raises CredentialError: Naming the agent, when it declares half a client, when neither it nor the entry
            names one, or when the client's secret cannot be read.
        """
        # By presence, not by truth: an empty id is a client the agent declares, and never a reason to use the default.
        if agent.client_id is not None or agent.client_secret_key is not None:
            if agent.client_id and not agent.client_secret_key:
                said = "a client_id and no client_secret_key"
            elif agent.client_secret_key and not agent.client_id:
                said = "a client_secret_key and no client_id"
            elif not agent.client_id:
                said = "a client with an empty client_id or client_secret_key"
            else:
                return agent.client_id, self._secret_of(agent.client_secret_key or "", audience, f"agent '{agent.subject}'")
            raise CredentialError(f"agent '{agent.subject}' declares {said}: its identity needs both to exchange a token")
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

    def _refusal(self, response: httpx.Response, audience: str, sent: dict[str, str]) -> CredentialError:
        """Return the error for an answer that is not a token: the endpoint's error code when it gave one, else the status.

        The description an endpoint adds is logged at debug level and is no part of the error: it is written for
        whoever sets the exchange up, and may quote what was sent.

        :param response: The endpoint's answer.
        :param audience: The audience the exchange was for.
        :param sent: The credentials the request carried, each with the name it is struck out as.
        """
        body = self._json(response)
        error = body.get("error") if isinstance(body, dict) else None
        on_the_wire = self._as_sent(sent)
        # A code is short and code-shaped, and so is an opaque token or a secret: one the endpoint echoes there is
        # not repeated, whole or in part.
        if not isinstance(error, str) or not self._ERROR_CODE.fullmatch(error) or self._repeats(error, on_the_wire):
            return CredentialError(f"the token exchange for audience '{audience}' failed: HTTP {response.status_code}")
        description = body.get("error_description")
        if isinstance(description, str) and description:
            # Struck out before the text is cut, so none can be left in part; the longest first, so a form that
            # holds another (the encoded one, where nothing needed encoding) is not left half replaced.
            for form in sorted(on_the_wire, key=len, reverse=True):
                description = description.replace(form, on_the_wire[form])
            self._log.debug(
                f"The token endpoint refused the exchange for audience '{audience}' (HTTP {response.status_code}, {error}): "
                f"{description[: self._LOGGED]}"
            )
        return CredentialError(f"the token exchange for audience '{audience}' was refused: {error}")

    @classmethod
    def _repeats(cls, error: str, forms: Iterable[str]) -> bool:
        """Say whether an error holds any of what was sent: a whole credential, one it is part of, or a run of
        ``_SHARED_RUN`` characters of one inside other text (``prefix-opaque-token`` for ``opaque-token-1``).

        A code held back by mistake costs its diagnostic only: the message falls back to the HTTP status.

        :param error: The ``error`` the endpoint answered with, already code-shaped.
        :param forms: Each credential in every form it was sent in.
        """
        run = cls._SHARED_RUN
        for form in forms:
            if error in form or form in error:
                return True
            if any(form[start : start + run] in error for start in range(len(form) - run + 1)):
                return True
        return False

    @staticmethod
    def _as_sent(sent: dict[str, str]) -> dict[str, str]:
        """Return each credential in every form it travelled or may be quoted in: as it is, and form-encoded.

        A body carries a secret form-encoded (``+`` for a space, ``%2B`` for a plus), and an endpoint that
        quotes its input may quote either form.
        """
        forms: dict[str, str] = {}
        for value, named in sent.items():
            if not value:
                continue
            for form in (value, quote_plus(value), quote(value, safe="")):
                forms.setdefault(form, named)
        return forms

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
                f"{self.SETTING}.token_endpoint{ServiceHttp.quoted(token_endpoint)} for audience '{self.audience}' "
                "is not an http or https address with no fragment"
            )
        return token_endpoint
