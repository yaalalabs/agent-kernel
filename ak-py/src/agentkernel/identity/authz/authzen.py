"""AuthZENAuthorizer: levels and tool decisions asked of an Authorization API 1.0 decision point (#603, spec 10.5)."""

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlsplit

import httpx

from ...core.config import _AuthorizerMappingConfig, _AuthZENSubjectPropertiesConfig
from ...core.model import AccessLevel
from ...core.util.factory import AKConfigError
from ...secret import SecretManager, SecretNotFoundError
from ..errors import AuthorizerError
from ..http import ServiceHttp
from .engine import EngineAuthorizer, EngineQuestion
from .mapping import AuthorizerMapping
from .tags import AgentTags
from .tiered import PolicyTable

if TYPE_CHECKING:
    from ...core.config import _AuthorizationConfig


class SubjectProperties(PolicyTable):
    """The facts about a caller that travel with each question, under the names a decision point's policy reads them by."""

    def __init__(self, names: _AuthZENSubjectPropertiesConfig | Mapping[str, Any] | None, section: str):
        """
        :param names: The section's ``subject_properties``, as its configuration model or a plain mapping: the
            property each fact is sent as, null for one that is not sent. None is every default.
        :param section: The section it was read from (``authorization.authzen``), named in errors.
        :raises AKConfigError: Naming the setting, for a fact the section does not have, an empty name, or two
            facts under one name.
        """
        config = self._entry(
            {} if names is None else names, _AuthZENSubjectPropertiesConfig, f"{section}.subject_properties", "set of property names"
        )
        self._names: dict[str, str] = {fact: name for fact, name in config.model_dump().items() if name is not None}

    def of(self, question: EngineQuestion) -> dict[str, Any]:
        """Return the properties of the subject a question is asked about.

        :param question: The question; its principal holds the facts, its subjects the names it goes by.
        :return: Each fact that is sent and that the caller has, by its property name. A fact with no value
            (the namespace of an anonymous caller) is left out, not sent as null.
        """
        principal = question.principal
        facts: dict[str, Any] = {
            "subjects": [subject.value for subject in question.subjects],
            "groups": [group for group in principal.groups if group],
            "roles": [role for role in principal.roles if role],
            "provider": principal.provider,
            "namespace": principal.namespace,
            "anonymous": principal.is_anonymous,
        }
        return {name: facts[fact] for fact, name in self._names.items() if facts[fact] is not None}


class AuthZENAuthorizer(EngineAuthorizer):
    """Decides by asking a policy decision point over the OpenID Authorization API 1.0 (AuthZEN).

    A question is an access evaluation, and the questions of one decision are one batch (the evaluations
    endpoint), sent in requests of ``batch_size``. A decision point that does not serve the batch endpoint,
    which is optional, is asked one evaluation at a time from the first refusal on.

    The subject is the caller's user: the type and the id of the ``user`` template, split at its first colon.
    What else the caller is travels as the subject's properties, under the names ``subject_properties`` gives:
    every name it goes by in the mapping's names (``subjects``), its groups, its roles, its provider, its
    namespace and whether it is anonymous. Nothing is written to the decision point, and no context is sent.

    A caller with no user of its own, the anonymous principal or a messaging sender, is asked as a placeholder
    subject of the same type (``PLACEHOLDER_ID``), and its platform id is not sent at all: a policy that names
    a user by id must not reach a sender whose unverified platform id happens to be that user's. Who such a
    caller is, the policy reads from the properties. The id is reserved, not enforced: a policy that grants it
    grants every caller with no user.

    A resource is the type and the id of its name in the mapping, and an action the mapping's name for a level
    or a tool call. The decision is the answer's ``decision``; what comes with it (its ``context``) is not
    read, so a decision point that reports an evaluation it could not make as a no is taken at its word.

    One synchronous HTTP client is kept and asked on a worker thread, since one authorizer serves more than
    one event loop. The API is asked at its default paths under ``pdp_url``; the decision point's metadata is
    not read, and a redirect is not followed.
    """

    name: ClassVar[str] = "authzen"
    SECTION: ClassVar[str] = "authorization.authzen"
    # The API's default paths (section 10.1 of the specification), under the decision point's address.
    EVALUATION_PATH: ClassVar[str] = "/access/v1/evaluation"
    EVALUATIONS_PATH: ClassVar[str] = "/access/v1/evaluations"
    # The id of the subject a caller with no user of its own is asked as.
    PLACEHOLDER_ID: ClassVar[str] = "%no-user"

    # The templates whose names are taken apart into a type and an id.
    _TYPED: ClassVar[tuple[str, ...]] = ("subject.user", "resource.agent", "resource.tag", "tool.resource")
    # How a server says it has no such endpoint. The specification names none for a batch that is not served.
    _NO_ENDPOINT: ClassVar[frozenset[int]] = frozenset({404, 405, 501})
    # How much of a refusal's text the debug log keeps.
    _LOGGED: ClassVar[int] = 500
    _log = logging.getLogger("ak.identity.authz.authzen")

    def __init__(
        self,
        pdp_url: str,
        *,
        token_key: str | None = None,
        timeout: float = 5.0,
        batch_size: int = 50,
        subject_properties: _AuthZENSubjectPropertiesConfig | Mapping[str, Any] | None = None,
        mapping: _AuthorizerMappingConfig | Mapping[str, Any] | None = None,
        tools: Iterable[Any] = (),
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        """
        :param pdp_url: Base address of the decision point; the API is asked under it.
        :param token_key: Name of the secret holding the bearer token. Omitted, no token is sent.
        :param timeout: Seconds to wait for one request; more than 0.
        :param batch_size: The most evaluations one request carries; at least 1.
        :param subject_properties: The section's ``subject_properties``: the name each fact about the caller is
            sent under. Omitted, the facts' own names.
        :param mapping: The section's ``mapping``: the names the decision point's policy uses. Omitted, Open
            Agent Kernel's own.
        :param tools: The section's ``tools`` entries, as configuration models or mappings.
        :param system_tiers: The tiers OAK's own tools declare, by agent id; the configured system tools' when omitted.
        :param tags: Reads the tags of the agents asked about; the current runtime's registry when omitted.
        :param secrets: The secret manager the token is read through; the process-wide one when omitted.
        :param transport: An httpx transport for tests; None uses the network.
        :raises AKConfigError: Naming the setting, for an address, a timeout, a batch size, a token secret or a
            property name that cannot be used, a name with no type, or a user template set to null. Nothing is
            sent to the decision point.
        """
        super().__init__(section=self.SECTION, mapping=mapping, tools=tools, system_tiers=system_tiers, tags=tags)
        self._mapping.require_typed(*self._TYPED)
        user = self._mapping.subject("user:any")
        if user is None:
            raise AKConfigError(
                f"{self.SECTION}.mapping.subject.user is null: a decision point is asked about a subject, and the type of that subject is the template's"
            )
        self._user_type = AuthorizerMapping.typed(user.value)[0]
        self._properties = SubjectProperties(subject_properties, self.SECTION)
        address = self._address(pdp_url)
        if ServiceHttp.is_plain_to_another_host(address):
            # Not refused: a mesh or a tunnel may encrypt the hop, which nothing here can see.
            self._log.warning(
                f"{self.SECTION}.pdp_url is plain http to another host: who is asking, the token and the decisions travel unencrypted "
                "unless the network between them encrypts. Use https outside development"
            )
        self._evaluation_url = f"{address}{self.EVALUATION_PATH}"
        self._evaluations_url = f"{address}{self.EVALUATIONS_PATH}"
        if timeout <= 0:
            raise AKConfigError(f"{self.SECTION}.timeout must be more than 0 seconds; it is {timeout}")
        if batch_size < 1:
            raise AKConfigError(f"{self.SECTION}.batch_size must be at least 1; it is {batch_size}")
        self._batch_size = batch_size
        # Sent with every request, and held here so that they do not depend on the client that sends them.
        self._headers = {"Accept": "application/json"}
        if token_key is not None:
            self._headers["Authorization"] = f"Bearer {self._token(token_key, secrets)}"
        # One client for the life of the authorizer: building one costs milliseconds and a new connection a
        # handshake, and a level is asked for every run. It is synchronous, so it belongs to no event loop,
        # and its connection pool is safe to share between the worker threads that ask through it. Every
        # caller shares it, so it keeps no cookie an answer sets.
        self._client = httpx.Client(timeout=timeout, follow_redirects=False, transport=transport, cookies=ServiceHttp.no_cookies())
        self._batched = True
        self._batched_lock = threading.Lock()

    @classmethod
    def from_config(
        cls,
        config: "_AuthorizationConfig",
        *,
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
        secrets: SecretManager | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> "AuthZENAuthorizer":
        """Build the authorizer from an ``authorization`` block of type ``authzen``.

        :param config: The authorization block; its ``authzen`` section is required by the config validator.
        :param system_tiers: As the constructor.
        :param tags: As the constructor.
        :param secrets: As the constructor.
        :param transport: As the constructor.
        :return: The authorizer.
        :raises AKConfigError: If the block has no ``authzen`` section, or as the constructor.
        """
        section = config.authzen
        if section is None:
            raise AKConfigError("authorization.type authzen requires the authorization.authzen block")
        return cls(
            section.pdp_url,
            token_key=section.token_key,
            timeout=section.timeout,
            batch_size=section.batch_size,
            subject_properties=section.subject_properties,
            mapping=section.mapping,
            tools=section.tools,
            system_tiers=system_tiers,
            tags=tags,
            secrets=secrets,
            transport=transport,
        )

    async def _allowed(self, question: EngineQuestion) -> bool:
        return (await self._allowed_many([question]))[0]

    async def _allowed_many(self, questions: Sequence[EngineQuestion]) -> list[bool]:
        # Off the event loop, in one hop for the whole decision: the client is synchronous.
        return await asyncio.to_thread(self._answers, list(questions))

    def _answers(self, questions: list[EngineQuestion]) -> list[bool]:
        """Ask the questions of one decision, in requests of the batch size, and answer them in the order given.

        :raises AuthorizerError: If a request fails or is answered with something that is not a decision.
        """
        answers: list[bool] = []
        for start in range(0, len(questions), self._batch_size):
            answers.extend(self._asked_together(questions[start : start + self._batch_size]))
        return answers

    def _asked_together(self, questions: list[EngineQuestion]) -> list[bool]:
        """Ask what one request carries: a batch, or each question by itself where there is one or no batch endpoint."""
        if len(questions) > 1 and self._batched:
            decisions = self._evaluations(questions)
            if decisions is not None:
                return decisions
        return [self._evaluation(question) for question in questions]

    def _evaluation(self, question: EngineQuestion) -> bool:
        """Ask one access evaluation."""
        response = self._post(self._evaluation_url, {"subject": self._subject(question), **self._action_on(question)})
        return self._decision(self._object(response))

    def _evaluations(self, questions: list[EngineQuestion]) -> list[bool] | None:
        """Ask one batch of access evaluations.

        :return: The decisions, in the order asked; None when the decision point has no batch endpoint.
        """
        # The caller once, as the default of every evaluation. A question about someone else carries its own.
        subject = self._subject(questions[0])
        evaluations = []
        for question in questions:
            evaluation = self._action_on(question)
            asked_about = self._subject(question)
            if asked_about != subject:
                evaluation["subject"] = asked_about
            evaluations.append(evaluation)
        # The default semantic, stated: one that stopped at the first yes or no would leave answers out.
        body = {"subject": subject, "evaluations": evaluations, "options": {"evaluations_semantic": "execute_all"}}
        response = self._post(self._evaluations_url, body)
        if response.status_code in self._NO_ENDPOINT:
            self._found_no_batch(response.status_code)
            return None
        answers = self._object(response).get("evaluations")
        if not isinstance(answers, list):
            raise AuthorizerError(f"{self.name} could not answer: an answer with no evaluations")
        if len(answers) != len(questions):
            raise AuthorizerError(f"{self.name} could not answer: {len(answers)} answers to {len(questions)} evaluations")
        return [self._decision(answer) for answer in answers]

    def _found_no_batch(self, status: int) -> None:
        """Remember that the decision point serves no batch endpoint, and say so once."""
        with self._batched_lock:
            if self._batched:
                self._batched = False
                self._log.warning(
                    f"The decision point has no batch endpoint (HTTP {status} from {self.EVALUATIONS_PATH}): "
                    "it is asked one evaluation at a time from now on"
                )

    def _subject(self, question: EngineQuestion) -> dict[str, Any]:
        """Return who a question is asked about: the caller's user, or the placeholder, with what else the caller is."""
        user = next((subject.value for subject in question.subjects if subject.kind == "user"), None)
        kind, identifier = AuthorizerMapping.typed(user) if user is not None else (self._user_type, self.PLACEHOLDER_ID)
        subject: dict[str, Any] = {"type": kind, "id": identifier}
        properties = self._properties.of(question)
        if properties:
            subject["properties"] = properties
        return subject

    @staticmethod
    def _action_on(question: EngineQuestion) -> dict[str, Any]:
        """Return the action and the resource of a question, the resource as its type and its id."""
        kind, identifier = AuthorizerMapping.typed(question.resource)
        return {"action": {"name": question.action}, "resource": {"type": kind, "id": identifier}}

    def _post(self, url: str, body: dict[str, Any]) -> httpx.Response:
        """Send one request, under an id of its own that a failure here is matched to the decision point's log by.

        :raises AuthorizerError: If no answer came back, naming the kind of failure.
        """
        response: httpx.Response | None = None
        failure = ""
        try:
            response = self._client.post(url, json=body, headers={**self._headers, "X-Request-ID": uuid.uuid4().hex})
        except Exception as e:
            failure = type(e).__name__
        if response is None:
            # Raised outside the handler, so what the client raised is neither the cause nor the context: its
            # text holds the address, and may hold what was sent.
            raise AuthorizerError(f"{self.name} could not answer: {failure}")
        return response

    def _object(self, response: httpx.Response) -> dict[str, Any]:
        """Return the JSON object a decision point answered with.

        :raises AuthorizerError: For any status but 200, with the status and none of the body, which is logged
            at debug level; and for a body that is not a JSON object.
        """
        if response.status_code != httpx.codes.OK:
            request_id = response.request.headers.get("X-Request-ID")
            self._log.debug(f"The decision point answered HTTP {response.status_code} to request {request_id}: {response.text[: self._LOGGED]}")
            raise AuthorizerError(f"{self.name} could not answer: HTTP {response.status_code}")
        answer: Any = None
        try:
            answer = response.json()
        except ValueError:
            pass
        if not isinstance(answer, dict):
            raise AuthorizerError(f"{self.name} could not answer: an answer that is not a JSON object")
        return answer

    @classmethod
    def _decision(cls, answer: Any) -> bool:
        """Return the decision of one evaluation's answer.

        :raises AuthorizerError: If it holds no boolean ``decision``: such an answer is not a no.
        """
        decision = answer.get("decision") if isinstance(answer, dict) else None
        if not isinstance(decision, bool):
            raise AuthorizerError(f"{cls.name} could not answer: an answer with no decision")
        return decision

    @classmethod
    def _address(cls, pdp_url: str) -> str:
        """Return the address the API's paths are appended to, refusing one that is no base address of a decision point."""
        try:
            address = urlsplit(pdp_url)
            credentials = address.username is not None or address.password is not None
            usable = address.scheme in ("http", "https") and bool(address.hostname) and not address.query and not address.fragment
        except ValueError:
            credentials, usable = False, False
        if credentials:
            # Not repeated in the message: it holds a password.
            raise AKConfigError(f"{cls.SECTION}.pdp_url carries credentials: name the secret that holds the token in {cls.SECTION}.token_key")
        if not usable:
            raise AKConfigError(f"{cls.SECTION}.pdp_url{ServiceHttp.quoted(pdp_url)} is not an http or https address with no query and no fragment")
        return pdp_url.rstrip("/")

    @classmethod
    def _token(cls, name: str, secrets: SecretManager | None) -> str:
        """Read the bearer token from the secret a setting names. The value never appears in a message."""
        manager = secrets if secrets is not None else SecretManager.current()
        try:
            token = manager.get(name)
        except SecretNotFoundError as e:
            raise AKConfigError(f"{cls.SECTION}.token_key: secret '{name}' not found: {e}") from e
        except ValueError as e:
            raise AKConfigError(f"{cls.SECTION}.token_key: '{name}' is not a secret key: {e}") from e
        if not token:
            raise AKConfigError(f"{cls.SECTION}.token_key: secret '{name}' is empty")
        return token
