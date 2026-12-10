"""OpenFGAAuthorizer: levels and tool decisions asked of an OpenFGA store (#603, spec 10.4)."""

import asyncio
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlsplit

from openfga_sdk import ClientConfiguration
from openfga_sdk.client.models import ClientBatchCheckItem, ClientBatchCheckRequest, ClientTuple
from openfga_sdk.configuration import RetryParams
from openfga_sdk.credentials import CredentialConfiguration, Credentials
from openfga_sdk.exceptions import ApiException
from openfga_sdk.sync import OpenFgaClient
from openfga_sdk.validation import is_well_formed_ulid_string

from ...core.config import _OpenFGAMappingConfig
from ...core.model import AccessLevel
from ...core.util.factory import AKConfigError
from ...secret import SecretManager, SecretNotFoundError
from ..errors import AuthorizerError
from ..http import ServiceHttp
from .engine import EngineAuthorizer, EngineQuestion
from .mapping import AuthorizerMapping, Subject
from .tags import AgentTags

if TYPE_CHECKING:
    from ...core.config import _AuthorizationConfig


class OpenFGAAuthorizer(EngineAuthorizer):
    """Decides by asking an OpenFGA store: a question is a check, and the questions of one decision one batch check.

    The caller's user is the user of each check. Everything else the caller is (authenticated, its groups, its
    roles, its identity provider) travels with the check as contextual tuples, ``(user, member, group:<name>)``,
    so a membership comes from the request and is never written to the store. A caller with no user of its own,
    the anonymous principal or a messaging sender, is asked as a placeholder user of the same type: a public
    tuple (``user:*``) still reaches it, and no subject can render to it.

    An object is a ``type:id``. The type is the template's. The id is percent-encoded where OpenFGA would
    refuse it or read it as something else (``%``, ``:``, ``#``, ``*``, whitespace and control characters), so
    a store names the provider ``messaging:slack`` as ``provider:messaging%3Aslack``; ``encode`` gives the name
    for any other.

    A listing is one batch of checks over the candidates, and not OpenFGA's list-objects call. That call stops
    at a maximum and a deadline the server sets, without saying it did, and it lists every object of the type
    where the candidates are the registry's agents: a known, short list, for which a check each is exact.

    The reference model for the default names is packaged beside this module (``openfga_model.fga``, and
    ``openfga_model.json`` as the API takes it). An existing model is used as it is, through ``mapping``. A
    subject form or a tag the model has no type for is set to null there: OpenFGA refuses a question that names
    a type or a relation its model does not have, and a refused question is an ``AuthorizerError`` here, never
    a no.

    The SDK's synchronous client is asked on a worker thread, since one authorizer serves more than one event
    loop. The batch check needs OpenFGA 1.8 or later.
    """

    name: ClassVar[str] = "openfga"
    SECTION: ClassVar[str] = "authorization.openfga"
    MAPPING_MODEL = _OpenFGAMappingConfig
    PACKAGED_MODEL: ClassVar[Path] = Path(__file__).with_name("openfga_model.fga")
    # The contextual tuples one request carries, the API's own limit.
    MAX_MEMBERSHIPS: ClassVar[int] = 100
    # The id of the user a caller with none of its own is asked as. `%` is always encoded, so an encoded id
    # holds one only before two hex digits, and no subject renders to this.
    PLACEHOLDER_ID: ClassVar[str] = "%no-user"

    # Every template that names an object, which OpenFGA takes as a type and an id.
    _OBJECTS: ClassVar[tuple[str, ...]] = (
        "subject.everyone",
        "subject.authenticated",
        "subject.user",
        "subject.group",
        "subject.role",
        "subject.provider",
        "resource.agent",
        "resource.tag",
        "tool.resource",
    )
    # What an id cannot hold as it is: the escape character, what OpenFGA refuses (a second colon, whitespace,
    # a control character) and what it would read as something else (`#` as a relation, `*` as everyone).
    _UNSAFE: ClassVar[re.Pattern[str]] = re.compile(r"[%:#*\s\x00-\x1f\x7f-\x9f]")
    _RELATION: ClassVar[re.Pattern[str]] = re.compile(r"[^:#@\s]{1,50}")
    # The mapping's settings that name a relation.
    _RELATIONS: ClassVar[tuple[str, ...]] = ("levels.read", "levels.write", "levels.admin", "tool.action")
    _log = logging.getLogger("ak.identity.authz.openfga")

    def __init__(
        self,
        api_url: str,
        store_id: str,
        *,
        authorization_model_id: str | None = None,
        api_token_key: str | None = None,
        timeout: float = 5.0,
        membership_relation: str = "member",
        mapping: _OpenFGAMappingConfig | Mapping[str, Any] | None = None,
        tools: Iterable[Any] = (),
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
        secrets: SecretManager | None = None,
    ):
        """
        :param api_url: Address of the OpenFGA HTTP API.
        :param store_id: Id of the store that holds the policy.
        :param authorization_model_id: Id of the model to ask. Omitted, the store's latest.
        :param api_token_key: Name of the secret holding the API token. Omitted, no token is sent.
        :param timeout: Seconds to wait for one request; more than 0.1.
        :param membership_relation: The relation between a caller and each object it is a member of.
        :param mapping: The section's ``mapping``: the names the store's model uses. Omitted, the packaged model's.
        :param tools: The section's ``tools`` entries, as configuration models or mappings.
        :param system_tiers: The tiers OAK's own tools declare, by agent id; the configured system tools' when omitted.
        :param tags: Reads the tags of the agents asked about; the current runtime's registry when omitted.
        :param secrets: The secret manager the token is read through; the process-wide one when omitted.
        :raises AKConfigError: Naming the setting, for an address, an id, a timeout, a relation or a token secret
            that cannot be used, a name with no type, or a user template set to null. Nothing is sent to OpenFGA.
        """
        super().__init__(section=self.SECTION, mapping=mapping, tools=tools, system_tiers=system_tiers, tags=tags)
        self._mapping.require_typed(*self._OBJECTS)
        user = self._mapping.subject("user:any")
        if user is None:
            raise AKConfigError(
                f"{self.SECTION}.mapping.subject.user is null: OpenFGA is asked about a user, and the type of that user is the template's"
            )
        self._placeholder = f"{AuthorizerMapping.typed(user.value)[0]}:{self.PLACEHOLDER_ID}"
        # Every name that is asked about as a relation and known now: the membership relation, each mapped level,
        # and the action of a tool call when it is the same for every tool.
        relations = {"membership_relation": membership_relation}
        relations.update({f"mapping.{setting}": self._mapping.literal(setting) for setting in self._RELATIONS})
        for setting, relation in relations.items():
            if relation is not None and not self._RELATION.fullmatch(relation):
                raise AKConfigError(
                    f"{self.SECTION}.{setting} ('{relation}') is not a relation OpenFGA can hold: "
                    "1 to 50 characters, none of them ':', '#', '@' or whitespace"
                )
        self._membership_relation = membership_relation
        self._client = self._client_for(api_url, store_id, authorization_model_id, api_token_key, timeout, secrets)

    @classmethod
    def from_config(
        cls,
        config: "_AuthorizationConfig",
        *,
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
        secrets: SecretManager | None = None,
    ) -> "OpenFGAAuthorizer":
        """Build the authorizer from an ``authorization`` block of type ``openfga``.

        :param config: The authorization block; its ``openfga`` section is required by the config validator.
        :param system_tiers: As the constructor.
        :param tags: As the constructor.
        :param secrets: As the constructor.
        :return: The authorizer.
        :raises AKConfigError: If the block has no ``openfga`` section, or as the constructor.
        """
        section = config.openfga
        if section is None:
            raise AKConfigError("authorization.type openfga requires the authorization.openfga block")
        return cls(
            section.api_url,
            section.store_id,
            authorization_model_id=section.authorization_model_id,
            api_token_key=section.api_token_key,
            timeout=section.timeout,
            membership_relation=section.membership_relation,
            mapping=section.mapping,
            tools=section.tools,
            system_tiers=system_tiers,
            tags=tags,
            secrets=secrets,
        )

    @classmethod
    def encode(cls, name: str) -> str:
        """Return a ``type:id`` name as OpenFGA is asked about it, which is how a tuple in the store names it.

        The id is percent-encoded, as UTF-8 and in capitals, where it holds ``%``, ``:``, ``#``, ``*``,
        whitespace or a control character; any other character stays as it is, and so does the type. No two
        names share an encoding.

        :param name: A name rendered from one of the mapping's templates, such as ``provider:messaging:slack``.
        :return: The name OpenFGA knows it by, such as ``provider:messaging%3Aslack``.
        :raises ValueError: If the name has no type.
        """
        kind, identifier = AuthorizerMapping.typed(name)
        return f"{kind}:{cls._UNSAFE.sub(cls._escaped, identifier)}"

    @staticmethod
    def _escaped(found: re.Match[str]) -> str:
        return "".join(f"%{byte:02X}" for byte in found.group().encode("utf-8"))

    async def _allowed(self, question: EngineQuestion) -> bool:
        return (await self._allowed_many([question]))[0]

    async def _allowed_many(self, questions: Sequence[EngineQuestion]) -> list[bool]:
        # Off the event loop, in one hop: the client is synchronous, and splits a batch into the requests the server takes.
        return await asyncio.to_thread(self._answers, list(questions))

    def _answers(self, questions: list[EngineQuestion]) -> list[bool]:
        """Ask one batch check, and return the answer to each question in the order given.

        :raises AuthorizerError: If the request fails, a check is refused, or an answer is missing. What OpenFGA
            said of a refusal is logged at debug level and is no part of the error.
        """
        callers: dict[tuple[Subject, ...], tuple[str, list[ClientTuple]]] = {}
        checks: list[ClientBatchCheckItem] = []
        for position, question in enumerate(questions):
            if question.subjects not in callers:
                callers[question.subjects] = self._caller(question.subjects)
            user, memberships = callers[question.subjects]
            checks.append(
                ClientBatchCheckItem(
                    user=user,
                    relation=question.action,
                    object=self.encode(question.resource),
                    # What an answer is matched to its check by: the answers are a map, in no order.
                    correlation_id=str(position),
                    contextual_tuples=memberships,
                )
            )
        results: list[Any] = []
        failure: str | None = None
        try:
            results = list(self._client.batch_check(ClientBatchCheckRequest(checks=checks)).result)
        except ApiException as e:
            failure = self._described(e)
            self._log.debug(f"OpenFGA refused a request: {e.error_message}")
        except Exception as e:
            failure = type(e).__name__
        if failure is not None:
            # Raised outside the handlers, so what the client raised is neither the cause nor the context:
            # its text holds the names that were asked about, and may hold what was sent with them.
            raise AuthorizerError(f"{self.name} could not answer: {failure}")
        refused = next((result.error for result in results if result.error is not None), None)
        if refused is not None:
            # A check OpenFGA would not evaluate (a type or a relation its model does not have) is not a no.
            self._log.debug(f"OpenFGA refused a check: {refused.message}")
            code = refused.input_error or refused.internal_error
            raise AuthorizerError(f"{self.name} could not answer: a check was refused{f' ({code})' if code else ''}")
        answered = {result.correlation_id: result.allowed for result in results}
        if len(results) != len(checks) or any(str(position) not in answered for position in range(len(checks))):
            raise AuthorizerError(f"{self.name} could not answer: {len(results)} answers to {len(checks)} checks")
        return [answered[str(position)] is True for position in range(len(checks))]

    def _caller(self, subjects: tuple[Subject, ...]) -> tuple[str, list[ClientTuple]]:
        """Return who a caller is to OpenFGA: the user of its checks, and the tuples saying what that user is a member of.

        :raises AuthorizerError: If the caller is a member of more than one request carries.
        """
        user = next((self.encode(subject.value) for subject in subjects if subject.kind == "user"), self._placeholder)
        held = [self.encode(subject.value) for subject in subjects if subject.kind != "user"]
        if len(held) > self.MAX_MEMBERSHIPS:
            # Not decided on some of them: a model may refuse on a membership as well as grant on one.
            raise AuthorizerError(
                f"{self.name} could not answer: the caller holds {len(held)} memberships and an OpenFGA request carries at most {self.MAX_MEMBERSHIPS}"
            )
        return user, [ClientTuple(user=user, relation=self._membership_relation, object=name) for name in held]

    @staticmethod
    def _described(failure: ApiException) -> str:
        """A failed request as an error may name it: the kind, the HTTP status and OpenFGA's code, and none of its text."""
        details = [f"HTTP {failure.status}"] if failure.status else []
        if failure.code:
            details.append(str(failure.code))
        return f"{type(failure).__name__} ({', '.join(details)})" if details else type(failure).__name__

    @classmethod
    def _client_for(
        cls, api_url: str, store_id: str, authorization_model_id: str | None, api_token_key: str | None, timeout: float, secrets: SecretManager | None
    ) -> OpenFgaClient:
        """Build the synchronous client, refusing each setting it could not use. Nothing is sent until the first question."""
        try:
            address = urlsplit(api_url)
            credentials = address.username is not None or address.password is not None
            reachable = address.scheme in ("http", "https") and bool(address.hostname)
        except ValueError:
            credentials, reachable = False, False
        if credentials:
            # Not repeated in the message: it holds a password. The SDK would drop it and ask with no token.
            raise AKConfigError(f"{cls.SECTION}.api_url carries credentials: name the secret that holds the API token in {cls.SECTION}.api_token_key")
        if not reachable:
            raise AKConfigError(f"{cls.SECTION}.api_url{ServiceHttp.quoted(api_url)} is not an http or https address")
        cls._issued("store_id", store_id)
        if authorization_model_id is not None:
            cls._issued("authorization_model_id", authorization_model_id)
        milliseconds = round(timeout * 1000)
        if milliseconds <= 100:
            # The SDK takes milliseconds, and reads a value of a hundred or less as seconds.
            raise AKConfigError(f"{cls.SECTION}.timeout must be more than 0.1 seconds; it is {timeout}")
        credentials = None
        if api_token_key is not None:
            credentials = Credentials(method="api_token", configuration=CredentialConfiguration(api_token=cls._token(api_token_key, secrets)))
            if ServiceHttp.is_plain_to_another_host(api_url):
                # Not refused: a mesh or a tunnel may encrypt the hop, which nothing here can see.
                cls._log.warning(
                    f"{cls.SECTION}.api_url is plain http to another host: the API token is sent unencrypted unless the network between "
                    "them encrypts. Use https outside development"
                )
        configuration = ClientConfiguration(
            # Without the slash it ends in: the client joins a path that begins with one.
            api_url=api_url.rstrip("/"),
            store_id=store_id,
            authorization_model_id=authorization_model_id,
            credentials=credentials,
            timeout_millisec=milliseconds,
            # One attempt. The SDK's default is three more, each waiting out a `Retry-After` of up to half an hour
            # on the worker thread: a decision would outlast its timeout many times over, and a store that is
            # already overloaded would be asked four times. A decision that cannot be had fails, as any other.
            retry_params=RetryParams(max_retry=0),
        )
        # And none below it: urllib3, which the SDK's synchronous client sends through, tries a connection three
        # more times unless told otherwise, so a server that does not answer would hold the worker thread for
        # four times the timeout. Not a constructor argument of the configuration.
        configuration.retries = 0
        try:
            configuration.is_valid()
        except Exception as e:
            raise AKConfigError(f"{cls.SECTION}: the OpenFGA client does not take these settings: {type(e).__name__}: {e}") from e
        return OpenFgaClient(configuration)

    @classmethod
    def _issued(cls, setting: str, value: str) -> None:
        """Refuse a store or model id that is not one OpenFGA issues."""
        if not is_well_formed_ulid_string(value):
            raise AKConfigError(f"{cls.SECTION}.{setting} ('{value}') is not an id OpenFGA issues: a ULID, 26 characters")

    @classmethod
    def _token(cls, name: str, secrets: SecretManager | None) -> str:
        """Read the API token from the secret a setting names. The value never appears in a message."""
        manager = secrets if secrets is not None else SecretManager.current()
        try:
            token = manager.get(name)
        except SecretNotFoundError as e:
            raise AKConfigError(f"{cls.SECTION}.api_token_key: secret '{name}' not found: {e}") from e
        except ValueError as e:
            raise AKConfigError(f"{cls.SECTION}.api_token_key: '{name}' is not a secret key: {e}") from e
        if not token:
            raise AKConfigError(f"{cls.SECTION}.api_token_key: secret '{name}' is empty")
        return token
