"""`OpenFGAAuthorizer`: the `openfga` authorizer, which asks an OpenFGA store (#603, spec 10.4).

It is an `EngineAuthorizer` whose questions go to OpenFGA's batch check: the caller's user is the user of each
check, and its groups, roles and providers travel with it as contextual tuples. The contract suites run over
`FakeOpenFGA`, a stand-in for the SDK's synchronous client that holds tuples in memory and applies OpenFGA's own
rules for a name (ported from `pkg/tuple/tuple.go` and the API's field rules, OpenFGA 1.23), so a name the real
server would refuse is refused here. The rest is what only this backend has: how a caller with no user is asked,
how a name OpenFGA cannot take is encoded, the batch, and each way it fails.

The classes at the end run the same contracts, and what only a server can show, against a real OpenFGA when
`AK_TEST_OPENFGA_URL` names one:

    docker run -d --rm -p 8080:8080 openfga/openfga run
    AK_TEST_OPENFGA_URL=http://localhost:8080 uv run pytest tests/test_authorizer_openfga.py -k Live

Each of them creates a store of its own and deletes it afterwards.

The whole file needs the `openfga` extra. What needs no SDK (the config section, the factory naming the missing
extra) is in `test_config.py` and `test_authorizer_static.py`.
"""

import asyncio
import json
import logging
import os
import re
import threading
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("openfga_sdk", reason="the openfga extra is not installed")

from openfga_sdk.client.models.batch_check_response import ClientBatchCheckResponse  # noqa: E402
from openfga_sdk.client.models.batch_check_single_response import ClientBatchCheckSingleResponse  # noqa: E402
from openfga_sdk.exceptions import FgaValidationException, ServiceException, UnauthorizedException, ValidationException  # noqa: E402
from openfga_sdk.models.check_error import CheckError  # noqa: E402

from agentkernel.core.config import _AuthorizationConfig, _OpenFGAMappingConfig  # noqa: E402
from agentkernel.core.model import AccessLevel, AgentDescriptor, Principal  # noqa: E402
from agentkernel.core.util.factory import AKConfigError  # noqa: E402
from agentkernel.identity.authz.base import Decision  # noqa: E402
from agentkernel.identity.authz.engine import EngineAuthorizer, EngineQuestion  # noqa: E402
from agentkernel.identity.authz.factory import AuthorizerFactory  # noqa: E402
from agentkernel.identity.authz.mapping import AuthorizerMapping  # noqa: E402
from agentkernel.identity.authz.openfga import OpenFGAAuthorizer  # noqa: E402
from agentkernel.identity.authz.tags import AgentTags  # noqa: E402
from agentkernel.identity.authz.testing import AuthorizerContract, EngineToolContract  # noqa: E402
from agentkernel.identity.errors import AuthorizerError  # noqa: E402

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
SECTION = "authorization.openfga"
LOGGER = "ak.identity.authz.openfga"
API_URL = "http://openfga.test:8080"
STORE_ID = "01JDF0T9Z8Q5X8V4N7K2M6R3WY"
MODEL_ID = "01JDF0T9Z8Q5X8V4N7K2M6R3WZ"

ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support"], roles=["operator"])
ERIN = Principal(subject="erin", provider="oidc", namespace="https://idp.example")
ANONYMOUS = Principal.anonymous()
SLACK_SENDER = Principal(subject="U042", provider="messaging:slack", namespace="T123")

# An existing model's names: none of them Open Agent Kernel's, and a membership relation of its own.
REMAPPED = {
    "subject": {
        "authenticated": "segment:signed-in",
        "user": "employee:{namespace}|{subject}",
        "group": "team:{name}",
        "role": "position:{name}",
        "provider": "idp:{name}",
    },
    "resource": {"agent": "assistant:{id}", "tag": "collection:{name}"},
    "levels": {"read": "viewer", "write": "editor", "admin": "owner"},
}
REMAPPED_WITH_TOOLS = {**REMAPPED, "tool": {"resource": "capability:{agent}.{tool}", "action": "invoke", "names": {"refund": "payments.refund"}}}
# What the packaged model's types and relations are called in that existing model.
REMAPPED_TYPES = {
    "user": "employee",
    "access": "segment",
    "group": "team",
    "role": "position",
    "provider": "idp",
    "agent": "assistant",
    "tag": "collection",
    "tool": "capability",
}
REMAPPED_RELATIONS = {"member": "belongs", "read": "viewer", "write": "editor", "admin": "owner", "call": "invoke"}


def _packaged_json() -> dict:
    """The packaged reference model as the API takes it."""
    return json.loads(OpenFGAAuthorizer.PACKAGED_MODEL.with_suffix(".json").read_text())


def _renamed(node, types=REMAPPED_TYPES, relations=REMAPPED_RELATIONS):
    """A model with its types and relations renamed: the packaged model as an enterprise would have written it."""
    if isinstance(node, list):
        return [_renamed(item, types, relations) for item in node]
    if not isinstance(node, dict):
        return node
    renamed = {}
    for key, value in node.items():
        if key == "type" and isinstance(value, str):
            renamed[key] = types[value]
        elif key == "relation" and isinstance(value, str):
            renamed[key] = relations[value]
        elif key == "relations":
            renamed[key] = {relations[name]: _renamed(definition, types, relations) for name, definition in value.items()}
        else:
            renamed[key] = _renamed(value, types, relations)
    return renamed


def _types(model: dict) -> dict[str, set[str]]:
    """The types of a model, each with its relations."""
    return {definition["type"]: set(definition.get("relations", {})) for definition in model["type_definitions"]}


def _packaged_model() -> dict[str, set[str]]:
    return _types(_packaged_json())


REMAPPED_MODEL = _types(_renamed(_packaged_json()))


class FakeOpenFGA:
    """The SDK's synchronous client over tuples held in memory, with OpenFGA's own rules for a name.

    A tuple gives its relation on its object to its user, to every user of a type through ``type:*``, and to the
    members of an object through ``type:id#relation``, a member being whoever a stored or contextual tuple says
    is one. A level implies nothing here: the contracts load a row for each level a grant implies.

    A name OpenFGA refuses is refused the way it does: the whole request (an HTTP 400) for what the API's field
    rules catch, and the one check, as an error in its place among the answers, for what the server finds when
    it reads the tuple against the model. Answers come back in another order than the checks went out, as a
    map's do.
    """

    _RELATION = re.compile(r"^[^:#@\s]{1,50}$")
    _OBJECT = re.compile(r"^[^\s]{2,256}$")
    _CORRELATION = re.compile(r"^[\w-]{1,36}$")
    MAX_CONTEXTUAL_TUPLES = 100

    def __init__(self, model: dict[str, set[str]] | None = None):
        """
        :param model: The types of the store's model, each with its relations. Omitted, the packaged model's.
        """
        self.model = model if model is not None else _packaged_model()
        self.tuples: set[tuple[str, str, str]] = set()
        self.calls: list[list] = []
        self.threads: list[int] = []

    def write(self, user: str, relation: str, object_: str) -> None:
        """Store a tuple, as an operator's tooling would: one OpenFGA would not take is a mistake of the test."""
        problem = self._malformed(user, relation, object_) or self._unknown(user, relation, object_)
        if problem is not None:
            raise ValueError(f"OpenFGA would not store ({user}, {relation}, {object_}): {problem}")
        self.tuples.add((user, relation, object_))

    def batch_check(self, body, options=None) -> ClientBatchCheckResponse:
        self.calls.append(list(body.checks))
        self.threads.append(threading.get_ident())
        identifiers = [check.correlation_id for check in body.checks]
        if len(set(identifiers)) != len(identifiers):
            raise FgaValidationException("Duplicate correlation_id provided")
        results = []
        for check in body.checks:
            contextual = [(held.user, held.relation, held.object) for held in check.contextual_tuples or []]
            asked = [(check.user, check.relation, check.object), *contextual]
            malformed = next((problem for triple in asked if (problem := self._malformed(*triple))), None)
            if malformed or not self._CORRELATION.match(check.correlation_id or "") or len(contextual) > self.MAX_CONTEXTUAL_TUPLES:
                raise self._refused(malformed or "the request is not one the API takes")
            unknown = next((problem for triple in asked if (problem := self._unknown(*triple))), None)
            error = CheckError(input_error="validation_error", message=unknown) if unknown else None
            allowed = None if unknown else self._check(check.user, check.relation, check.object, contextual)
            results.append(ClientBatchCheckSingleResponse(allowed=allowed, request=check, correlation_id=check.correlation_id, error=error))
        return ClientBatchCheckResponse(list(reversed(results)))

    def _check(self, user: str, relation: str, object_: str, contextual: list[tuple[str, str, str]]) -> bool:
        held = self.tuples | set(contextual)
        everyone = f"{user.partition(':')[0]}:*"
        for granted, granted_relation, granted_object in held:
            if (granted_relation, granted_object) != (relation, object_):
                continue
            if granted in (user, everyone):
                return True
            group, hash_, membership = granted.partition("#")
            if hash_ and (user, membership, group) in held:
                return True
        return False

    @classmethod
    def _malformed(cls, user: str, relation: str, object_: str) -> str | None:
        """What the API's field rules refuse, for the whole request."""
        if not cls._OBJECT.match(object_):
            return f"invalid TupleKey.Object: '{object_}' does not match {cls._OBJECT.pattern}"
        if not cls._RELATION.match(relation):
            return f"invalid TupleKey.Relation: '{relation}' does not match {cls._RELATION.pattern}"
        if not user or len(user.encode()) > 512:
            return "invalid TupleKey.User: value length must be at most 512 bytes"
        return None

    def _unknown(self, user: str, relation: str, object_: str) -> str | None:
        """What the server refuses once it reads the tuple against the model, for the one check."""
        name, _, user_relation = user.partition("#")
        if not self._is_object(name) or (user_relation and not self._RELATION.match(user_relation)):
            return "the 'user' field is malformed"
        if not self._is_object(object_):
            return "invalid 'object' field format"
        for kind in (name.partition(":")[0], object_.partition(":")[0]):
            if kind not in self.model:
                return f"type '{kind}' not found"
        if user_relation and user_relation not in self.model[name.partition(":")[0]]:
            return f"relation '{name.partition(':')[0]}#{user_relation}' not found"
        if relation not in self.model[object_.partition(":")[0]]:
            return f"relation '{object_.partition(':')[0]}#{relation}' not found"
        return None

    @staticmethod
    def _is_object(name: str) -> bool:
        """`IsValidObject`: one colon with a type before it and an id after, no `#`, no space, no control character."""
        kind, colon, identifier = name.partition(":")
        if not (kind and colon and identifier) or ":" in identifier:
            return False
        return not any(char in "# " or unicodedata.category(char) == "Cc" for char in name)

    @staticmethod
    def _refused(message: str) -> ValidationException:
        refusal = ValidationException(status=400, reason="Bad Request")
        refusal.parsed_exception = SimpleNamespace(code="validation_error", message=message)
        return refusal


def _no_tiers(agent_id: str) -> dict[str, AccessLevel]:
    return {}


def _tags(descriptors=()) -> AgentTags:
    return AgentTags(lambda: list(descriptors))


def _names(mapping=None) -> AuthorizerMapping:
    return AuthorizerMapping(mapping, SECTION, _OpenFGAMappingConfig)


def _authorizer(store: FakeOpenFGA | None = None, **kwargs) -> OpenFGAAuthorizer:
    """An authorizer asking ``store`` in place of a server."""
    kwargs.setdefault("system_tiers", _no_tiers)
    kwargs.setdefault("tags", _tags())
    authorizer = OpenFGAAuthorizer(API_URL, STORE_ID, **kwargs)
    authorizer._client = store if store is not None else FakeOpenFGA()
    return authorizer


def _tuples(contract, mapping=None, membership="member") -> list[tuple[str, str, str]]:
    """A contract's policy as the tuples an operator would have written into OpenFGA.

    A row's subject is the user of a tuple when it is a user, and the members of its object otherwise. A grant
    to everyone writes no row under a mapping that never sends ``everyone``: OpenFGA's own form of it is the
    public tuple of the user type, written here.
    """
    user_type = AuthorizerMapping.typed(_names(mapping).subject("user:x").value)[0]
    marker = f"{user_type}:everyone"
    public = _names({**(mapping or {}), "subject": {**(mapping or {}).get("subject", {}), "everyone": marker}})
    tuples = []
    for subject, action, resource in contract.policy_rows(public):
        if subject == marker:
            user = f"{user_type}:*"
        elif AuthorizerMapping.typed(subject)[0] == user_type:
            user = OpenFGAAuthorizer.encode(subject)
        else:
            user = f"{OpenFGAAuthorizer.encode(subject)}#{membership}"
        tuples.append((user, action, OpenFGAAuthorizer.encode(resource)))
    return tuples


def _loaded(contract, mapping=None, model=None, membership="member") -> FakeOpenFGA:
    """A fake store holding a contract's policy."""
    store = FakeOpenFGA(model)
    for held in _tuples(contract, mapping, membership):
        store.write(*held)
    return store


def _asked(store: FakeOpenFGA) -> list[tuple[str, str, str]]:
    return [(check.user, check.relation, check.object) for call in store.calls for check in call]


def _held(check) -> list[tuple[str, str, str]]:
    """The contextual tuples one check travelled with."""
    return [(held.user, held.relation, held.object) for held in check.contextual_tuples or []]


class TestOpenFGAContract(AuthorizerContract):
    @pytest.fixture
    def authorizer(self):
        return _authorizer(_loaded(self), tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestOpenFGAContractFromConfig(AuthorizerContract):
    """The same policy asked through an `authorization` block, the way a deployment states it."""

    @pytest.fixture
    def authorizer(self):
        block = _AuthorizationConfig.model_validate({"type": "openfga", "openfga": {"api_url": API_URL, "store_id": STORE_ID, "tools": self.TOOLS}})
        authorizer = OpenFGAAuthorizer.from_config(block, system_tiers=_no_tiers, tags=_tags(self.DESCRIPTORS))
        authorizer._client = _loaded(self)
        return authorizer


class TestOpenFGAContractInAnExistingModelsNames(AuthorizerContract):
    """A store whose model was written before Open Agent Kernel arrived: only the `mapping` says what is what."""

    @pytest.fixture
    def authorizer(self):
        store = _loaded(self, REMAPPED, REMAPPED_MODEL, membership="belongs")
        return _authorizer(store, mapping=REMAPPED, membership_relation="belongs", tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestOpenFGAToolContract(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        return _authorizer(_loaded(self, {"tool": {}}), mapping={"tool": {}}, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))


class TestOpenFGAToolContractInAnExistingModelsNames(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        store = _loaded(self, REMAPPED_WITH_TOOLS, REMAPPED_MODEL, membership="belongs")
        return _authorizer(
            store, mapping=REMAPPED_WITH_TOOLS, membership_relation="belongs", system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS)
        )


class TestThePackagedModel:
    def test_it_ships_beside_the_backend_in_both_forms(self):
        import agentkernel.identity.authz.openfga as backend

        assert OpenFGAAuthorizer.PACKAGED_MODEL == Path(backend.__file__).with_name("openfga_model.fga")
        assert OpenFGAAuthorizer.PACKAGED_MODEL.is_file()
        assert OpenFGAAuthorizer.PACKAGED_MODEL.with_suffix(".json").is_file()

    def test_the_form_the_api_takes_says_what_the_readable_one_says(self):
        # The JSON is `fga model transform` of the DSL; this catches one edited without the other.
        dsl = OpenFGAAuthorizer.PACKAGED_MODEL.read_text()
        types: dict[str, set[str]] = {}
        for line in dsl.splitlines():
            if match := re.match(r"^type (\S+)$", line):
                current = types.setdefault(match.group(1), set())
            elif match := re.match(r"^\s+define (\S+):", line):
                current.add(match.group(1))

        assert types == _packaged_model()
        assert json.loads(OpenFGAAuthorizer.PACKAGED_MODEL.with_suffix(".json").read_text())["schema_version"] == "1.1"

    def test_it_has_every_type_and_relation_the_default_names_ask_about(self):
        model = _packaged_model()
        names = _names({"tool": {}})

        assert model["agent"] == model["tag"] == {action for _, action in names.levels()} == {"read", "write", "admin"}
        assert model["tool"] == {names.tool("billing", "refund")[1]} == {"call"}
        assert {kind for kind, relations in model.items() if relations == {"member"}} == {"group", "role", "provider", "access"}
        assert model["user"] == set()

    GRANTED_TO = "[user, user:*, group#member, role#member, provider#member, access#member]"

    def test_the_readable_form_grants_each_level_to_every_subject_form_and_the_levels_imply_the_ones_below(self):
        defined: dict[str, list[str]] = {}
        for line in OpenFGAAuthorizer.PACKAGED_MODEL.read_text().splitlines():
            if match := re.match(r"^type (\S+)$", line):
                current = defined.setdefault(match.group(1), [])
            elif line.strip().startswith("define "):
                current.append(line.strip())

        levels = [f"define admin: {self.GRANTED_TO}", f"define write: {self.GRANTED_TO} or admin", f"define read: {self.GRANTED_TO} or write"]
        assert defined["agent"] == defined["tag"] == levels
        assert defined["tool"] == [f"define call: {self.GRANTED_TO}"]
        assert all(defined[kind] == ["define member: [user]"] for kind in ("group", "role", "provider", "access"))

    def test_the_form_the_api_takes_grants_and_implies_the_same(self):
        definitions = {definition["type"]: definition for definition in _packaged_json()["type_definitions"]}
        granted_to = [
            {"type": "user"},
            {"type": "user", "wildcard": {}},
            {"type": "group", "relation": "member"},
            {"type": "role", "relation": "member"},
            {"type": "provider", "relation": "member"},
            {"type": "access", "relation": "member"},
        ]

        def implied(definition: dict, relation: str) -> list[str]:
            """The relations that also give ``relation``, beside a tuple of its own."""
            rule = definition["relations"][relation]
            return [child["computedUserset"]["relation"] for child in rule.get("union", {}).get("child", []) if "computedUserset" in child]

        for kind in ("agent", "tag"):
            assigned = {name: metadata["directly_related_user_types"] for name, metadata in definitions[kind]["metadata"]["relations"].items()}
            assert assigned == {"admin": granted_to, "write": granted_to, "read": granted_to}
            assert [implied(definitions[kind], level) for level in ("admin", "write", "read")] == [[], ["admin"], ["write"]]
        assert definitions["tool"]["metadata"]["relations"]["call"]["directly_related_user_types"] == granted_to
        for kind in ("group", "role", "provider", "access"):
            assert definitions[kind]["metadata"]["relations"]["member"]["directly_related_user_types"] == [{"type": "user"}]

    def test_it_is_an_engine_authorizer_named_openfga(self):
        authorizer = _authorizer()

        assert isinstance(authorizer, EngineAuthorizer)
        assert authorizer.name == "openfga"
        # A listing is one batch of checks over the candidates, which is exact; OpenFGA's own list call is capped.
        assert authorizer.capabilities.lists_resources is False


class TestWhoACallerIsToOpenFGA:
    """The check's user is the caller's user; everything else the caller is travels with the check and is never stored."""

    @pytest.mark.asyncio
    async def test_a_user_is_asked_about_with_its_memberships_as_contextual_tuples(self):
        store = FakeOpenFGA()
        store.write("group:support#member", "write", "agent:faq")
        before = set(store.tuples)

        assert await _authorizer(store).agent_level(ALICE, "faq") == WRITE

        [checks] = store.calls
        assert {check.user for check in checks} == {"user:alice"}
        assert all(
            _held(check)
            == [
                ("user:alice", "member", "access:authenticated"),
                ("user:alice", "member", "group:support"),
                ("user:alice", "member", "role:operator"),
                ("user:alice", "member", "provider:oidc"),
            ]
            for check in checks
        )
        assert store.tuples == before

    @pytest.mark.asyncio
    async def test_everyone_is_not_sent_since_a_public_tuple_already_reaches_every_user(self):
        store = FakeOpenFGA()
        store.write("user:*", "read", "agent:faq")

        authorizer = _authorizer(store)

        assert [await authorizer.agent_level(principal, "faq") for principal in (ALICE, ERIN, ANONYMOUS, SLACK_SENDER)] == [READ] * 4
        assert not any("*" in name for check in store.calls[0] for triple in _held(check) for name in triple)

    @pytest.mark.asyncio
    async def test_the_anonymous_principal_is_asked_as_a_user_no_subject_can_be(self):
        store = FakeOpenFGA()
        store.write("user:anonymous", "admin", "agent:faq")  # a real user who happens to be called that

        assert await _authorizer(store).agent_level(ANONYMOUS, "faq") is None

        [checks] = store.calls
        assert {check.user for check in checks} == {"user:%no-user"}
        assert _held(checks[0]) == [("user:%no-user", "member", "provider:anonymous")]

    @pytest.mark.asyncio
    async def test_a_messaging_sender_is_never_the_user_its_platform_id_names(self):
        store = FakeOpenFGA()
        store.write("user:U042", "admin", "agent:faq")  # a user grant for that subject
        store.write("provider:messaging%3A#member", "read", "agent:faq")

        assert await _authorizer(store).agent_level(SLACK_SENDER, "faq") == READ

        [checks] = store.calls
        assert {check.user for check in checks} == {"user:%no-user"}
        assert _held(checks[0]) == [
            ("user:%no-user", "member", "access:authenticated"),
            ("user:%no-user", "member", "provider:messaging%3Aslack"),
            ("user:%no-user", "member", "provider:messaging%3A"),
        ]

    @pytest.mark.asyncio
    async def test_no_subject_renders_to_the_placeholder_user(self):
        # The percent sign is always encoded, so an id can hold one only before two hex digits.
        store = FakeOpenFGA()
        store.write("user:%no-user", "admin", "agent:faq")  # nobody should write this; it shows what would reach it
        impostor = Principal(subject="%no-user", provider="oidc", namespace="https://idp.example")

        assert await _authorizer(store).agent_level(impostor, "faq") is None
        assert {check.user for check in store.calls[0]} == {"user:%25no-user"}

    @pytest.mark.asyncio
    async def test_a_subject_that_is_a_star_is_not_the_public_wildcard(self):
        store = FakeOpenFGA()
        store.write("user:*", "read", "agent:faq")
        store.write("user:%2A", "admin", "agent:billing")
        star = Principal(subject="*", provider="oidc", namespace="https://idp.example")

        authorizer = _authorizer(store)

        assert await authorizer.agent_level(star, "billing") == ADMIN  # the tuple written for that subject
        assert await authorizer.agent_level(star, "faq") == READ  # and what everyone holds
        assert {check.user for call in store.calls for check in call} == {"user:%2A"}

    @pytest.mark.asyncio
    async def test_the_placeholder_is_of_the_type_the_user_template_names(self):
        store = FakeOpenFGA(REMAPPED_MODEL)
        store.write("employee:*", "viewer", "assistant:faq")

        authorizer = _authorizer(store, mapping=REMAPPED, membership_relation="belongs")

        assert await authorizer.agent_level(ANONYMOUS, "faq") == READ
        assert {check.user for check in store.calls[0]} == {"employee:%no-user"}

    @pytest.mark.asyncio
    async def test_everyone_travels_as_a_membership_when_the_mapping_names_it(self):
        store = FakeOpenFGA()
        store.write("access:everyone#member", "read", "agent:faq")

        authorizer = _authorizer(store, mapping={"subject": {"everyone": "access:everyone"}})

        assert await authorizer.agent_level(ANONYMOUS, "faq") == READ
        assert _held(store.calls[0][0])[0] == ("user:%no-user", "member", "access:everyone")

    @pytest.mark.asyncio
    async def test_a_form_set_to_null_is_never_sent(self):
        store = FakeOpenFGA()
        store.write("group:support#member", "write", "agent:faq")

        authorizer = _authorizer(store, mapping={"subject": {"authenticated": None, "group": None, "provider": None}})

        assert await authorizer.agent_level(ALICE, "faq") is None  # the store's grant is to a group this deployment never sends
        assert _held(store.calls[0][0]) == [("user:alice", "member", "role:operator")]

    @pytest.mark.asyncio
    async def test_the_membership_relation_is_the_models_own(self):
        store = FakeOpenFGA(REMAPPED_MODEL)
        store.write("team:support#belongs", "editor", "assistant:faq")

        authorizer = _authorizer(store, mapping=REMAPPED, membership_relation="belongs")

        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert {relation for check in store.calls[0] for _, relation, _ in _held(check)} == {"belongs"}

    @pytest.mark.asyncio
    async def test_a_caller_with_as_many_memberships_as_a_request_carries_is_answered(self):
        store = FakeOpenFGA()
        store.write("group:g97#member", "read", "agent:faq")
        # Authenticated, the provider and 98 groups: the hundred a request carries.
        crowded = Principal(subject="max", provider="oidc", namespace="https://idp.example", groups=[f"g{index}" for index in range(98)])

        assert await _authorizer(store).agent_level(crowded, "faq") == READ
        assert len(_held(store.calls[0][0])) == 100

    @pytest.mark.asyncio
    async def test_a_caller_with_more_is_refused_and_not_decided_on_some_of_them(self):
        store = FakeOpenFGA()
        store.write("group:g0#member", "read", "agent:faq")  # among the hundred a truncated request would carry
        crowded = Principal(subject="max", provider="oidc", namespace="https://idp.example", groups=[f"g{index}" for index in range(99)])

        with pytest.raises(AuthorizerError) as refused:
            await _authorizer(store).agent_level(crowded, "faq")

        assert str(refused.value) == "openfga could not answer: the caller holds 101 memberships and an OpenFGA request carries at most 100"
        assert store.calls == []


class TestNamesOpenFGACannotTake:
    """An id is percent-encoded where OpenFGA would refuse it or read it as something else; the type is left alone."""

    @pytest.mark.parametrize(
        ("name", "encoded"),
        [
            ("user:alice", "user:alice"),
            ("provider:messaging:slack", "provider:messaging%3Aslack"),  # a second colon is refused
            ("provider:messaging:", "provider:messaging%3A"),
            ("group:eng#member", "group:eng%23member"),  # a `#` would be read as a relation of the object
            ("group:Domain Admins", "group:Domain%20Admins"),
            ("group:tab\tbed", "group:tab%09bed"),
            ("group:line\nfeed", "group:line%0Afeed"),
            ("group:no break", "group:no%C2%A0break"),  # whitespace of any script
            ("group:bell\u0007", "group:bell%07"),
            ("group:c1\u0085", "group:c1%C2%85"),
            ("user:*", "user:%2A"),  # the id of the public wildcard
            ("user:a*b", "user:a%2Ab"),
            ("user:100%", "user:100%25"),  # the escape character itself, so no two names share an encoding
            ("user:%3A", "user:%253A"),
            ("user:auth0|62f1@example.com", "user:auth0|62f1@example.com"),
            ("employee:https://idp.example|erin", "employee:https%3A//idp.example|erin"),
            ("group:Ventas_España", "group:Ventas_España"),  # a letter of any script is a letter
            ("tool:billing/refund", "tool:billing/refund"),
            ("odd*type%:id", "odd*type%:id"),  # the type is the template's own text, and is left as it is
        ],
    )
    def test_an_id_is_encoded_only_where_it_must_be(self, name, encoded):
        assert OpenFGAAuthorizer.encode(name) == encoded
        assert FakeOpenFGA._is_object(encoded)

    def test_no_two_names_share_an_encoding(self):
        names = ["user:a:b", "user:a%3Ab", "user:a%253Ab", "user:a b", "user:a%20b", "user:*", "user:%2A", "user:%", "user:%25"]

        assert len({OpenFGAAuthorizer.encode(name) for name in names}) == len(names)

    @pytest.mark.asyncio
    async def test_a_provider_with_a_colon_is_asked_about_under_its_encoded_name(self):
        store = FakeOpenFGA()
        store.write("provider:messaging%3Aslack#member", "write", "agent:faq")

        assert await _authorizer(store).agent_level(SLACK_SENDER, "faq") == WRITE

    @pytest.mark.asyncio
    async def test_an_agent_a_tag_and_a_tool_are_encoded_like_a_subject(self):
        store = FakeOpenFGA()
        store.write("group:support#member", "read", "agent:acme%3Abilling")
        store.write("group:support#member", "admin", "tag:tier%201")
        store.write("role:operator#member", "call", "tool:acme%3Abilling/issue%20refund")
        descriptors = [AgentDescriptor(id="acme:billing", name="billing", tags=["tier 1"])]

        authorizer = _authorizer(store, mapping={"tool": {}}, tags=_tags(descriptors))

        assert await authorizer.agent_level(ALICE, "acme:billing") == ADMIN
        assert await authorizer.check_tool(ALICE, "acme:billing", "issue refund") == Decision(allowed=True)
        assert {object_ for _, _, object_ in _asked(store)} == {"agent:acme%3Abilling", "tag:tier%201", "tool:acme%3Abilling/issue%20refund"}

    @pytest.mark.asyncio
    async def test_a_level_and_a_tool_action_are_sent_as_the_mapping_names_them(self):
        store = FakeOpenFGA(REMAPPED_MODEL)
        store.write("team:support#belongs", "viewer", "assistant:faq")
        store.write("team:support#belongs", "invoke", "capability:faq.payments.refund")

        authorizer = _authorizer(store, mapping=REMAPPED_WITH_TOOLS, membership_relation="belongs")

        assert (await authorizer.check_tool(ALICE, "faq", "refund")).allowed
        assert {relation for _, relation, _ in _asked(store)} == {"owner", "editor", "viewer", "invoke"}


class TestAsking:
    @pytest.mark.asyncio
    async def test_a_level_is_one_batch_check_off_the_event_loop(self):
        store = FakeOpenFGA()
        store.write("group:support#member", "read", "tag:frontline")
        descriptors = [AgentDescriptor(id="faq", name="faq", tags=["frontline"])]

        assert await _authorizer(store, tags=_tags(descriptors)).agent_level(ALICE, "faq") == READ

        # Every level, on the agent and on its tag: six checks in one request.
        assert sorted(_asked(store)) == sorted(
            ("user:alice", level, resource) for level in ("admin", "write", "read") for resource in ("agent:faq", "tag:frontline")
        )
        assert len(store.calls) == 1
        assert store.threads != [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_a_single_question_takes_the_same_path(self):
        store = FakeOpenFGA()
        store.write("user:alice", "read", "agent:faq")
        question = EngineQuestion(principal=ALICE, subjects=_names().subjects(ALICE), action="read", resource="agent:faq")

        assert await _authorizer(store)._allowed(question) is True
        assert _asked(store) == [("user:alice", "read", "agent:faq")]
        assert store.threads != [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_each_answer_is_matched_to_its_check_and_not_to_its_place(self):
        # The answers of a batch are a map, in no order; here they come back reversed.
        store = FakeOpenFGA()
        store.write("user:alice", "read", "agent:faq")
        authorizer = _authorizer(store)

        assert await authorizer.agent_level(ALICE, "faq") == READ
        assert await authorizer.visible_agents(ALICE, ["billing", "faq", "vault"]) == ["faq"]

    @pytest.mark.asyncio
    async def test_a_listing_is_one_batch_of_checks_over_the_candidates(self):
        store = FakeOpenFGA()
        store.write("group:support#member", "read", "agent:faq")
        candidates = [f"agent-{index}" for index in range(20)] + ["faq"]

        assert await _authorizer(store).visible_agents(ALICE, candidates) == ["faq"]

        # Sixty-three checks handed to the client in one call, which splits them into the requests the server takes.
        assert [len(call) for call in store.calls] == [63]
        assert not hasattr(store, "list_objects")

    @pytest.mark.asyncio
    async def test_a_run_whose_tools_openfga_decides_is_two_requests(self):
        # Admitted at a level, then every tool in one batch: the gate hands the level over with the tools.
        store = FakeOpenFGA()
        store.write("group:support#member", "write", "agent:billing")
        store.write("role:operator#member", "call", "tool:billing/refund")
        authorizer = _authorizer(store, mapping={"tool": {}})

        level = await authorizer.agent_level(ALICE, "billing")
        decisions = await authorizer.check_tools(ALICE, "billing", ["refund", "export", "lookup"], level)

        assert {tool: decision.allowed for tool, decision in decisions.items()} == {"refund": True, "export": False, "lookup": False}
        assert decisions["export"].reason == "Tool 'export' is refused by the openfga policy"
        assert len(store.calls) == 2

    def test_one_authorizer_answers_on_more_than_one_event_loop(self):
        # The gate asks on the server's loop for a run, and on a short-lived loop of its own for a synchronous caller.
        store = FakeOpenFGA()
        store.write("group:support#member", "read", "agent:faq")
        authorizer = _authorizer(store)
        answers = []

        def ask():
            answers.append(asyncio.run(authorizer.agent_level(ALICE, "faq")))

        workers = [threading.Thread(target=ask) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        assert answers == [READ] * 4
        assert asyncio.run(authorizer.agent_level(ALICE, "faq")) == READ


class _Failing(FakeOpenFGA):
    """A client whose every request fails the same way."""

    def __init__(self, failure: Exception):
        super().__init__()
        self.failure = failure

    def batch_check(self, body, options=None):
        raise self.failure


class TestWhenOpenFGACannotAnswer:
    """Nothing is approved, and the error names the engine and the kind of failure: never a name, a tuple or a token."""

    @pytest.mark.asyncio
    async def test_a_refused_request_is_an_authorizer_error_with_the_status_and_openfgas_code(self, caplog):
        store = FakeOpenFGA()

        with caplog.at_level(logging.DEBUG, logger="ak.identity.authz.openfga"), pytest.raises(AuthorizerError) as failed:
            await _authorizer(store).agent_level(ALICE, "x" * 300)  # an object of more than 256 characters

        assert str(failed.value) == "openfga could not answer: ValidationException (HTTP 400, validation_error)"
        assert failed.value.__cause__ is None and failed.value.__context__ is None
        # What OpenFGA said is there for whoever turns debug on, and nowhere else.
        assert "OpenFGA refused a request: invalid TupleKey.Object" in caplog.text

    @pytest.mark.asyncio
    async def test_a_name_the_model_does_not_have_fails_the_question_and_does_not_answer_no(self):
        # The packaged model has no `view` relation: OpenFGA answers such a check with an error in its place.
        store = FakeOpenFGA()
        store.write("user:alice", "admin", "agent:faq")

        with pytest.raises(AuthorizerError) as failed:
            await _authorizer(store, mapping={"levels": {"read": "view"}}).agent_level(ALICE, "faq")

        assert str(failed.value) == "openfga could not answer: a check was refused (validation_error)"

    @pytest.mark.asyncio
    async def test_a_subject_form_the_model_has_no_type_for_fails_every_question(self):
        # An existing model with no `access` type: the form is to be set to null, not left to fail quietly.
        model = {kind: relations for kind, relations in _packaged_model().items() if kind != "access"}
        store = FakeOpenFGA(model)
        store.write("user:alice", "read", "agent:faq")

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: a check was refused \(validation_error\)$"):
            await _authorizer(store).agent_level(ALICE, "faq")

        assert await _authorizer(store, mapping={"subject": {"authenticated": None}}).agent_level(ALICE, "faq") == READ

    @pytest.mark.asyncio
    async def test_what_openfga_said_is_logged_for_whoever_turns_debug_on_and_is_not_in_the_error(self, caplog):
        store = FakeOpenFGA()

        with caplog.at_level(logging.DEBUG, logger="ak.identity.authz.openfga"), pytest.raises(AuthorizerError) as failed:
            await _authorizer(store, mapping={"levels": {"read": "view"}}).agent_level(ALICE, "faq")

        assert "relation 'agent#view' not found" in caplog.text
        assert "agent#view" not in str(failed.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "described"),
        [
            (UnauthorizedException(status=401, reason="Unauthorized"), "UnauthorizedException (HTTP 401)"),
            (ServiceException(status=503, reason="Service Unavailable"), "ServiceException (HTTP 503)"),
            (ConnectionError("refused, with Bearer s3cret in the headers"), "ConnectionError"),
            (TimeoutError("no answer in 5s from http://openfga.internal"), "TimeoutError"),
        ],
        ids=["a-rejected-token", "a-server-error", "an-unreachable-server", "a-timeout"],
    )
    async def test_a_failed_request_is_an_authorizer_error_that_carries_none_of_it(self, failure, described):
        with pytest.raises(AuthorizerError) as failed:
            await _authorizer(_Failing(failure)).agent_level(ALICE, "faq")

        assert str(failed.value) == f"openfga could not answer: {described}"
        assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_an_answer_that_is_missing_fails_the_whole_question(self):
        class _Forgetful(FakeOpenFGA):
            def batch_check(self, body, options=None):
                return ClientBatchCheckResponse(super().batch_check(body, options).result[1:])

        store = _Forgetful()
        store.write("user:alice", "admin", "agent:faq")

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: 2 answers to 3 checks$"):
            await _authorizer(store).agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    async def test_only_an_answer_of_true_approves(self):
        class _Vague(FakeOpenFGA):
            def batch_check(self, body, options=None):
                answers = [
                    ClientBatchCheckSingleResponse(allowed="yes", request=check, correlation_id=check.correlation_id, error=None)
                    for check in body.checks
                ]
                return ClientBatchCheckResponse(answers)

        assert await _authorizer(_Vague()).agent_level(ALICE, "faq") is None

    @pytest.mark.asyncio
    async def test_a_listing_and_a_tool_decision_fail_the_same_way(self):
        authorizer = _authorizer(_Failing(ServiceException(status=500, reason="Internal Server Error")), mapping={"tool": {}})

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: ServiceException \(HTTP 500\)$"):
            await authorizer.visible_agents(ALICE, ["faq"])
        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: ServiceException \(HTTP 500\)$"):
            await authorizer.check_tools(ALICE, "faq", ["refund"], READ)


class TestSettingsThatCannotBeUsed:
    """Each is refused when the authorizer is built, naming the setting."""

    @pytest.mark.parametrize("api_url", ["openfga.internal:8080", "ftp://openfga.internal", "http://", "http://:8080", ""])
    def test_an_api_url_that_is_not_an_http_address(self, api_url):
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(api_url, STORE_ID)

        assert str(refused.value) == f"authorization.openfga.api_url ('{api_url}') is not an http or https address"

    @pytest.mark.parametrize("api_url", ["https://bob:s3cret@[bad]", "bob:s3cret@fga.example"], ids=["cannot-be-read", "no-scheme"])
    def test_an_api_url_that_is_no_address_and_may_hold_a_password_is_not_repeated(self, api_url):
        # Neither can be read for its credentials, so it is not repeated whole either.
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(api_url, STORE_ID)

        assert str(refused.value) == "authorization.openfga.api_url is not an http or https address"

    @pytest.mark.parametrize("api_url", ["https://bob:s3cret@fga.example", "https://bob@fga.example", "ftp://bob:s3cret@fga.example"])
    def test_an_api_url_that_carries_credentials_and_is_not_repeated(self, api_url):
        # The SDK would drop them and ask with no token, so every question would be refused with nothing said here.
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(api_url, STORE_ID)

        assert str(refused.value) == (
            "authorization.openfga.api_url carries credentials: name the secret that holds the API token in authorization.openfga.api_token_key"
        )

    @pytest.mark.parametrize("store_id", ["my-store", "", STORE_ID[:-1]])
    def test_a_store_id_that_is_not_one(self, store_id):
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, store_id)

        assert str(refused.value) == f"authorization.openfga.store_id ('{store_id}') is not an id OpenFGA issues: a ULID, 26 characters"

    def test_a_model_id_that_is_not_one(self):
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, STORE_ID, authorization_model_id="latest")

        assert str(refused.value) == "authorization.openfga.authorization_model_id ('latest') is not an id OpenFGA issues: a ULID, 26 characters"

    @pytest.mark.parametrize("timeout", [0, 0.1, -1])
    def test_a_timeout_the_client_would_read_as_seconds(self, timeout):
        # The SDK takes milliseconds, and reads a value of a hundred or less as seconds.
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.timeout must be more than 0\.1 seconds"):
            OpenFGAAuthorizer(API_URL, STORE_ID, timeout=timeout)

    @pytest.mark.parametrize("relation", ["", "group#member", "is member", "a:b", "x" * 51])
    def test_a_membership_relation_openfga_could_not_hold(self, relation):
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.membership_relation \('.*'\) is not a relation OpenFGA can hold"):
            OpenFGAAuthorizer(API_URL, STORE_ID, membership_relation=relation)

    def test_a_token_whose_secret_is_not_set(self, monkeypatch):
        monkeypatch.delenv("OPENFGA_API_TOKEN", raising=False)

        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.api_token_key: secret 'OPENFGA_API_TOKEN' not found"):
            OpenFGAAuthorizer(API_URL, STORE_ID, api_token_key="OPENFGA_API_TOKEN")

    def test_a_token_key_that_is_not_the_name_of_a_secret(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.api_token_key: 'the token itself' is not a secret key"):
            OpenFGAAuthorizer(API_URL, STORE_ID, api_token_key="the token itself")

    def test_a_token_whose_secret_is_empty(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return ""

        monkeypatch.delenv("OPENFGA_API_TOKEN", raising=False)

        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, STORE_ID, api_token_key="OPENFGA_API_TOKEN", secrets=SecretManager(provider=_Vault(), cache_ttl=0))

        assert str(refused.value) == "authorization.openfga.api_token_key: secret 'OPENFGA_API_TOKEN' is empty"

    @pytest.mark.parametrize("level", ["read", "write", "admin"])
    @pytest.mark.parametrize("relation", ["can read", "viewer#x", "a:b", "x" * 51])
    def test_a_level_named_as_no_relation_openfga_could_hold(self, level, relation):
        # A level is asked about as a relation. One OpenFGA cannot hold would pass here and fail every decision.
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"levels": {level: relation}})

        assert str(refused.value) == (
            f"authorization.openfga.mapping.levels.{level} ('{relation}') is not a relation OpenFGA can hold: "
            "1 to 50 characters, none of them ':', '#', '@' or whitespace"
        )

    @pytest.mark.parametrize("action", ["can call", "call#x", "a:b"])
    def test_a_tool_action_named_as_no_relation_openfga_could_hold(self, action):
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"tool": {"action": action}})

        assert str(refused.value).startswith(f"authorization.openfga.mapping.tool.action ('{action}') is not a relation OpenFGA can hold: ")

    def test_a_tool_action_that_is_a_template_is_rendered_per_tool_and_not_checked_here(self):
        OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"tool": {"action": "{tool}"}})
        OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"levels": {"read": "viewer", "write": None, "admin": "owner"}})  # a null level is not asked

    def test_a_user_template_set_to_null(self):
        with pytest.raises(AKConfigError) as refused:
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"subject": {"user": None}})

        assert str(refused.value) == (
            "authorization.openfga.mapping.subject.user is null: OpenFGA is asked about a user, and the type of that user is the template's"
        )

    @pytest.mark.parametrize(
        ("setting", "mapping"),
        [
            ("subject.everyone", {"subject": {"everyone": "*"}}),
            ("subject.authenticated", {"subject": {"authenticated": "authenticated"}}),
            ("subject.user", {"subject": {"user": "{subject}"}}),
            ("subject.group", {"subject": {"group": "{name}"}}),
            ("subject.role", {"subject": {"role": "roles/{name}"}}),
            ("subject.provider", {"subject": {"provider": "{name}:provider"}}),
            ("resource.agent", {"resource": {"agent": "{id}"}}),
            ("resource.tag", {"resource": {"tag": "tag-{name}"}}),
            ("tool.resource", {"tool": {"resource": "{agent}/{tool}"}}),
        ],
    )
    def test_a_name_with_no_type_since_openfga_names_an_object_by_type_and_id(self, setting, mapping):
        with pytest.raises(
            AKConfigError, match=rf"^authorization\.openfga\.mapping\.{re.escape(setting)} \('.*'\) must begin with a type and a colon"
        ):
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping=mapping)

    def test_a_setting_only_the_client_refuses_is_refused_under_the_section(self):
        # The client checks what it is built with as well: here a timeout beyond the ten minutes it takes.
        with pytest.raises(
            AKConfigError, match=r"^authorization\.openfga: the OpenFGA client does not take these settings: FgaValidationException: timeout_millisec"
        ):
            OpenFGAAuthorizer(API_URL, STORE_ID, timeout=601)

    def test_a_mapping_that_cannot_be_used_names_the_openfga_section(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.mapping\.levels\.read is empty"):
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"levels": {"read": ""}})

    def test_a_tool_policy_beside_a_tool_mapping_names_the_openfga_section(self):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.openfga\.tools and authorization\.openfga\.mapping\.tool both decide tools; keep one"
        ):
            OpenFGAAuthorizer(API_URL, STORE_ID, mapping={"tool": {}}, tools=[{"agent": "faq", "deny": ["purge"]}])


class TestTheClient:
    """What the SDK's client is built with. Nothing is sent until the first question."""

    def test_it_is_the_synchronous_client_for_the_store_and_the_address(self):
        from openfga_sdk.sync import OpenFgaClient

        authorizer = OpenFGAAuthorizer("https://fga.example/", STORE_ID)
        settings = authorizer._client._client_configuration

        assert isinstance(authorizer._client, OpenFgaClient)
        # Without the slash it ends in: the client joins a path that begins with one.
        assert (settings.api_url, settings.store_id) == ("https://fga.example", STORE_ID)
        assert settings.authorization_model_id is None  # the store's latest model
        assert settings.timeout_millisec == 5000
        assert settings.credentials is None

    def test_a_request_is_not_retried(self):
        # The SDK's default is three more attempts, each waiting out a `Retry-After`: a decision would then take
        # many times the timeout, and an overloaded OpenFGA four times the questions.
        assert OpenFGAAuthorizer(API_URL, STORE_ID)._client._client_configuration.retry_params.max_retry == 0

    @pytest.mark.parametrize("api_url", ["http://openfga.internal:8080", "http://10.0.0.7:8080"])
    def test_a_token_sent_over_plain_http_to_another_host_is_warned_about_when_it_is_built(self, api_url, monkeypatch, caplog):
        monkeypatch.setenv("OPENFGA_API_TOKEN", "s3cret")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            OpenFGAAuthorizer(api_url, STORE_ID, api_token_key="OPENFGA_API_TOKEN")

        assert [record.getMessage() for record in caplog.records] == [
            "authorization.openfga.api_url is plain http to another host: the API token is sent unencrypted unless the network between "
            "them encrypts. Use https outside development"
        ]

    @pytest.mark.parametrize(
        ("api_url", "token"),
        [("https://fga.example", True), ("http://localhost:8080", True), ("http://127.0.0.1:8080", True), ("http://openfga.internal:8080", False)],
        ids=["https", "localhost", "loopback", "no-token"],
    )
    def test_https_this_machine_and_a_store_with_no_token_are_not_warned_about(self, api_url, token, monkeypatch, caplog):
        monkeypatch.setenv("OPENFGA_API_TOKEN", "s3cret")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            OpenFGAAuthorizer(api_url, STORE_ID, api_token_key="OPENFGA_API_TOKEN" if token else None)

        assert caplog.records == []

    def test_a_model_id_and_a_timeout_are_handed_to_it(self):
        settings = OpenFGAAuthorizer(API_URL, STORE_ID, authorization_model_id=MODEL_ID, timeout=2.5)._client._client_configuration

        assert (settings.authorization_model_id, settings.timeout_millisec) == (MODEL_ID, 2500)

    def test_the_token_is_read_from_the_secret_the_setting_names(self, monkeypatch):
        monkeypatch.setenv("OPENFGA_API_TOKEN", "s3cret")

        credentials = OpenFGAAuthorizer(API_URL, STORE_ID, api_token_key="OPENFGA_API_TOKEN")._client._client_configuration.credentials

        assert (credentials.method, credentials.configuration.api_token) == ("api_token", "s3cret")

    def test_the_token_is_read_through_the_secret_manager_handed_over(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return {"FGA_TOKEN": "from-the-vault"}.get(key)

        monkeypatch.delenv("FGA_TOKEN", raising=False)
        vault = SecretManager(provider=_Vault(), cache_ttl=0)
        block = _AuthorizationConfig.model_validate(
            {"type": "openfga", "openfga": {"api_url": API_URL, "store_id": STORE_ID, "api_token_key": "FGA_TOKEN"}}
        )

        for authorizer in (
            OpenFGAAuthorizer(API_URL, STORE_ID, api_token_key="FGA_TOKEN", secrets=vault),
            OpenFGAAuthorizer.from_config(block, secrets=vault),
        ):
            assert authorizer._client._client_configuration.credentials.configuration.api_token == "from-the-vault"

    def test_the_defaults_are_openfgas_names_not_the_generic_ones(self):
        names = OpenFGAAuthorizer(API_URL, STORE_ID)._mapping

        assert names.subject("*") is None
        assert names.subject("authenticated").value == "access:authenticated"
        assert names.subject("user:alice").value == "user:alice"


class TestTheFactory:
    @pytest.fixture(autouse=True)
    def _fresh_factory(self):
        AuthorizerFactory.reset()
        yield
        AuthorizerFactory.reset()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["openfga", "OpenFGA"])
    async def test_the_openfga_type_builds_the_authorizer_from_its_section(self, name):
        block = _AuthorizationConfig.model_validate(
            {
                "type": name,
                "openfga": {
                    "api_url": API_URL,
                    "store_id": STORE_ID,
                    "authorization_model_id": MODEL_ID,
                    "timeout": 3,
                    "membership_relation": "belongs",
                    "mapping": {"subject": {"group": "team:{name}"}, "resource": {"agent": "assistant:{id}", "tag": None}},
                    "tools": [{"agent": "faq", "tiers": {"purge": "admin"}}],
                },
            }
        )

        authorizer = AuthorizerFactory.create(block)

        assert isinstance(authorizer, OpenFGAAuthorizer)
        settings = authorizer._client._client_configuration
        assert (settings.api_url, settings.store_id, settings.authorization_model_id, settings.timeout_millisec) == (
            API_URL,
            STORE_ID,
            MODEL_ID,
            3000,
        )
        store = FakeOpenFGA(
            {
                "user": set(),
                "team": {"belongs"},
                "role": {"belongs"},
                "provider": {"belongs"},
                "access": {"belongs"},
                "assistant": {"read", "write", "admin"},
            }
        )
        store.write("team:support#belongs", "write", "assistant:faq")
        authorizer._client = store
        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert (await authorizer.check_tool(ALICE, "faq", "purge")).reason == "Tool 'purge' requires level admin; the current principal has write"

    def test_a_block_without_the_section_cannot_be_built_from(self):
        block = _AuthorizationConfig.model_construct(type="openfga", openfga=None)

        with pytest.raises(AKConfigError, match=r"authorization\.type openfga requires the authorization\.openfga block"):
            OpenFGAAuthorizer.from_config(block)

    def test_the_identity_package_exports_it(self):
        import agentkernel.identity as identity

        assert identity.OpenFGAAuthorizer is OpenFGAAuthorizer


class StubOpenFGA:
    """The batch check endpoint of an OpenFGA HTTP API, served on this machine for the SDK's own client to call.

    Everything above replaces the client with `FakeOpenFGA`, so the SDK's own work is not run there: building the
    request, splitting a batch into the requests a server takes, and matching the answers back to the checks.
    This stub answers a check with a yes when its (user, relation, object) is one it was told to allow, and
    keeps each request as it arrived.
    """

    def __init__(self):
        self.allowed: set[tuple[str, str, str]] = set()
        self.status = 200
        self.requests: list[tuple[str, dict, dict[str, str]]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # the test output is not a server log
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.requests.append((self.path, body, {name.lower(): value for name, value in self.headers.items()}))
                if stub.status != 200:
                    payload = json.dumps({"code": "unavailable", "message": "the store is busy"}).encode()
                else:
                    answers = {
                        check["correlation_id"]: {
                            "allowed": (check["tuple_key"]["user"], check["tuple_key"]["relation"], check["tuple_key"]["object"]) in stub.allowed
                        }
                        for check in body["checks"]
                    }
                    payload = json.dumps({"result": answers}).encode()
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                if stub.status != 200:
                    self.send_header("Retry-After", "1")
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class TestThroughTheSDKsOwnClient:
    """The real `OpenFgaClient`, over HTTP, against `StubOpenFGA`: what the SDK sends for a decision and how it reads the answers."""

    @pytest.fixture
    def stub(self):
        stub = StubOpenFGA()
        try:
            yield stub
        finally:
            stub.close()

    @staticmethod
    def _asking(stub: StubOpenFGA, **kwargs) -> OpenFGAAuthorizer:
        return OpenFGAAuthorizer(stub.url, STORE_ID, system_tiers=_no_tiers, tags=_tags(), **kwargs)

    @pytest.mark.asyncio
    async def test_a_level_is_one_batch_check_in_the_shape_the_api_takes(self, stub):
        stub.allowed = {("user:alice", "write", "agent:billing")}

        assert await self._asking(stub).agent_level(ALICE, "billing") == AccessLevel.WRITE

        assert len(stub.requests) == 1
        path, body, headers = stub.requests[0]
        assert path == f"/stores/{STORE_ID}/batch-check"
        assert "authorization" not in headers and "authorization_model_id" not in body
        checks = body["checks"]
        assert sorted((check["tuple_key"]["relation"], check["tuple_key"]["object"]) for check in checks) == [
            ("admin", "agent:billing"),
            ("read", "agent:billing"),
            ("write", "agent:billing"),
        ]
        assert len({check["correlation_id"] for check in checks}) == 3
        for check in checks:
            assert check["tuple_key"]["user"] == "user:alice"
            # What the caller is a member of travels with each check, and is written nowhere.
            assert sorted((held["user"], held["relation"], held["object"]) for held in check["contextual_tuples"]["tuple_keys"]) == [
                ("user:alice", "member", "access:authenticated"),
                ("user:alice", "member", "group:support"),
                ("user:alice", "member", "provider:oidc"),
                ("user:alice", "member", "role:operator"),
            ]

    @pytest.mark.asyncio
    async def test_a_listing_is_split_into_the_requests_a_server_takes_and_each_answer_finds_its_check(self, stub):
        # 40 agents at three levels are 120 checks: three requests of at most 50, sent side by side, whose answers
        # come back as maps in no order. Every third agent is readable, so a mismatch would list the wrong ones.
        agents = [f"agent-{number:02}" for number in range(40)]
        readable = agents[::3]
        stub.allowed = {("user:alice", "read", f"agent:{agent}") for agent in readable}

        assert await self._asking(stub).visible_agents(ALICE, agents) == readable

        assert sorted(len(body["checks"]) for _, body, _ in stub.requests) == [20, 50, 50]

    @pytest.mark.asyncio
    async def test_the_model_id_and_the_token_travel_with_the_request(self, stub, monkeypatch):
        monkeypatch.setenv("OPENFGA_API_TOKEN", "s3cret")

        await self._asking(stub, authorization_model_id=MODEL_ID, api_token_key="OPENFGA_API_TOKEN").agent_level(ALICE, "billing")

        _, body, headers = stub.requests[0]
        assert body["authorization_model_id"] == MODEL_ID
        assert headers["authorization"] == "Bearer s3cret"

    @pytest.mark.asyncio
    async def test_a_server_that_cannot_answer_is_asked_once(self, stub):
        stub.status = 503

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: ServiceException \(HTTP 503"):
            await self._asking(stub).agent_level(ALICE, "billing")

        assert len(stub.requests) == 1  # no retry: the decision fails within the timeout, and an overloaded store is not asked again

    @pytest.mark.asyncio
    async def test_a_connection_that_fails_is_not_tried_again(self, stub, monkeypatch):
        # Below the SDK's own retries, urllib3 retries a connection three times by default: a decision against a
        # server that does not answer would take four times the timeout.
        import urllib3.connection
        from urllib3.exceptions import NewConnectionError

        attempts = []

        def refuse(connection):
            attempts.append(connection.host)
            raise NewConnectionError(connection, "refused")

        authorizer = self._asking(stub)
        monkeypatch.setattr(urllib3.connection.HTTPConnection, "_new_conn", refuse)

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: "):
            await authorizer.agent_level(ALICE, "billing")

        assert len(attempts) == 1


OPENFGA_URL = os.getenv("AK_TEST_OPENFGA_URL")
live = pytest.mark.skipif(not OPENFGA_URL, reason="AK_TEST_OPENFGA_URL not set: these run against a real OpenFGA server")


class LiveStore:
    """A store of its own on the real server, holding a model and the tuples of a policy."""

    def __init__(self, model: dict, tuples=()):
        from openfga_sdk import ClientConfiguration, CreateStoreRequest
        from openfga_sdk.sync import OpenFgaClient

        self._client = OpenFgaClient(ClientConfiguration(api_url=OPENFGA_URL))
        self.store_id = self._client.create_store(CreateStoreRequest(name=f"ak-603-{uuid.uuid4().hex[:8]}")).id
        self._client.set_store_id(self.store_id)
        self.model_id = self._client.write_authorization_model(model).authorization_model_id
        self.write(*tuples)

    def write(self, *tuples: tuple[str, str, str]) -> None:
        from openfga_sdk.client.models import ClientTuple

        if tuples:
            self._client.write_tuples([ClientTuple(user=user, relation=relation, object=object_) for user, relation, object_ in tuples])

    def authorizer(self, **kwargs) -> OpenFGAAuthorizer:
        kwargs.setdefault("system_tiers", _no_tiers)
        kwargs.setdefault("tags", _tags())
        return OpenFGAAuthorizer(OPENFGA_URL, self.store_id, authorization_model_id=self.model_id, **kwargs)

    def close(self) -> None:
        self._client.delete_store()
        self._client.close()


class _LiveContract:
    """The store of a contract run against the real server: one per class, the policy written once."""

    MODEL = staticmethod(_packaged_json)
    MAPPING: dict | None = None
    MEMBERSHIP = "member"

    @pytest.fixture(scope="class")
    def live_store(self, request):
        contract = request.cls
        store = LiveStore(contract.MODEL(), _tuples(contract, contract.MAPPING, contract.MEMBERSHIP))
        yield store
        store.close()


@live
class TestOpenFGAContractLive(_LiveContract, AuthorizerContract):
    @pytest.fixture
    def authorizer(self, live_store):
        return live_store.authorizer(tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


@live
class TestOpenFGAContractInAnExistingModelsNamesLive(_LiveContract, AuthorizerContract):
    MODEL = staticmethod(lambda: _renamed(_packaged_json()))
    MAPPING = REMAPPED
    MEMBERSHIP = "belongs"

    @pytest.fixture
    def authorizer(self, live_store):
        return live_store.authorizer(mapping=REMAPPED, membership_relation="belongs", tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


@live
class TestOpenFGAToolContractLive(_LiveContract, EngineToolContract):
    MAPPING = {"tool": {}}

    @pytest.fixture
    def authorizer(self, live_store):
        return live_store.authorizer(mapping={"tool": {}}, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))


@live
class TestOpenFGAToolContractInAnExistingModelsNamesLive(_LiveContract, EngineToolContract):
    MODEL = staticmethod(lambda: _renamed(_packaged_json()))
    MAPPING = REMAPPED_WITH_TOOLS
    MEMBERSHIP = "belongs"

    @pytest.fixture
    def authorizer(self, live_store):
        return live_store.authorizer(
            mapping=REMAPPED_WITH_TOOLS, membership_relation="belongs", system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS)
        )


@live
class TestWhatOnlyAServerShowsLive:
    """What the adapter rests on and a fake can only restate: OpenFGA's rules for a name, its batch check, its limits."""

    @pytest.fixture
    def store(self):
        store = LiveStore(_packaged_json())
        yield store
        store.close()

    @pytest.mark.asyncio
    async def test_the_placeholder_user_is_a_user_a_public_tuple_reaches_and_nothing_else_does(self, store):
        store.write(
            ("user:*", "read", "agent:faq"), ("user:anonymous", "admin", "agent:faq"), ("access:authenticated#member", "write", "agent:billing")
        )
        authorizer = store.authorizer()

        assert await authorizer.agent_level(ANONYMOUS, "faq") == READ
        assert await authorizer.agent_level(ANONYMOUS, "billing") is None
        assert await authorizer.agent_level(SLACK_SENDER, "billing") == WRITE  # as the placeholder, through a contextual tuple

    @pytest.mark.asyncio
    async def test_an_encoded_name_is_one_the_server_stores_and_answers_about(self, store):
        store.write(
            ("provider:messaging%3Aslack#member", "write", "agent:faq"),
            ("group:Domain%20Admins#member", "admin", "agent:acme%3Abilling"),
            ("user:auth0|62f1@example.com", "read", "tag:tier%201"),
        )
        descriptors = [AgentDescriptor(id="acme:billing", name="billing", tags=["tier 1"])]
        authorizer = store.authorizer(tags=_tags(descriptors))
        admin = Principal(subject="ada", provider="oidc", namespace="https://idp.example", groups=["Domain Admins"])
        reader = Principal(subject="auth0|62f1@example.com", provider="oidc", namespace="https://idp.example")

        assert await authorizer.agent_level(SLACK_SENDER, "faq") == WRITE
        assert await authorizer.agent_level(admin, "acme:billing") == ADMIN
        assert await authorizer.agent_level(reader, "acme:billing") == READ

    @pytest.mark.parametrize("name", ["provider:messaging:slack", "group:Domain Admins", "group:eng#core"])
    def test_the_same_name_is_refused_as_it_is(self, store, name):
        # Why an id is encoded: the server takes none of these in a tuple.
        from openfga_sdk.exceptions import ApiException

        assert OpenFGAAuthorizer.encode(name) != name
        with pytest.raises(ApiException):
            store.write((f"{name}#member", "read", "agent:faq"))

    @pytest.mark.asyncio
    async def test_a_subject_that_is_a_star_is_asked_about_as_a_user_and_not_as_everyone(self, store):
        store.write(("user:%2A", "admin", "agent:billing"), ("user:*", "read", "agent:faq"))
        star = Principal(subject="*", provider="oidc", namespace="https://idp.example")

        assert await store.authorizer().agent_level(star, "billing") == ADMIN
        assert await store.authorizer().agent_level(ERIN, "billing") is None

    @pytest.mark.asyncio
    async def test_a_batch_larger_than_one_request_is_answered_whole(self, store):
        # Sixty-three checks: the server takes fifty in a request, and the client splits them.
        store.write(("group:support#member", "read", "agent:faq"))
        candidates = [f"agent-{index}" for index in range(20)] + ["faq"]

        assert await store.authorizer().visible_agents(ALICE, candidates) == ["faq"]

    @pytest.mark.asyncio
    async def test_a_hundred_memberships_travel_with_a_question(self, store):
        store.write(("group:g97#member", "read", "agent:faq"))
        crowded = Principal(subject="max", provider="oidc", namespace="https://idp.example", groups=[f"g{index}" for index in range(98)])

        assert await store.authorizer().agent_level(crowded, "faq") == READ

    @pytest.mark.asyncio
    async def test_a_name_the_model_does_not_have_is_an_error_and_not_a_no(self, store):
        store.write(("user:alice", "admin", "agent:faq"))

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: "):
            await store.authorizer(mapping={"levels": {"read": "view"}}).agent_level(ALICE, "faq")
        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: "):
            await store.authorizer(mapping={"subject": {"authenticated": "signedin:any"}}).agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    async def test_a_store_that_does_not_exist_is_an_error(self, store):
        authorizer = OpenFGAAuthorizer(OPENFGA_URL, STORE_ID, system_tiers=_no_tiers, tags=_tags())

        with pytest.raises(AuthorizerError, match=r"^openfga could not answer: \w+Exception \(HTTP 4\d\d"):
            await authorizer.agent_level(ALICE, "faq")
