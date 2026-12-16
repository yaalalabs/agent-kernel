"""`AuthZENAuthorizer`: the `authzen` authorizer, which asks an Authorization API 1.0 decision point (#603, spec 10.5).

It is an `EngineAuthorizer` whose questions are access evaluations: the caller is the subject, what else it is
(the names it goes by, its groups, roles, provider and namespace) travels as the subject's properties, and the
questions of one decision go out as one batch. The contract suites run over `DecisionPoint`, a decision point
served through an `httpx.MockTransport` that reads a request the way the specification says one is read
(sections 5 to 7 and 10.1 of the OpenID Authorization API 1.0, final, January 2026) and refuses what a
conformant one refuses. The rest is what only this backend has: who a caller is to a decision point, the batch
and its limits, a decision point with no batch endpoint, and each way it fails.

Nothing here reaches the network. The backend needs `httpx`, which the `auth` extra holds. What needs no
import of it (the config section, the factory naming the missing extra) is in `test_config.py` and
`test_authorizer_static.py`.
"""

import asyncio
import json
import logging
import re
import threading

import pytest

httpx = pytest.importorskip("httpx", reason="the auth extra is not installed")

from agentkernel.core.config import _AuthorizationConfig  # noqa: E402
from agentkernel.core.model import AccessLevel, AgentDescriptor, Principal  # noqa: E402
from agentkernel.core.util.factory import AKConfigError  # noqa: E402
from agentkernel.identity.authz.authzen import AuthZENAuthorizer  # noqa: E402
from agentkernel.identity.authz.engine import EngineAuthorizer, EngineQuestion  # noqa: E402
from agentkernel.identity.authz.factory import AuthorizerFactory  # noqa: E402
from agentkernel.identity.authz.mapping import AuthorizerMapping  # noqa: E402
from agentkernel.identity.authz.tags import AgentTags  # noqa: E402
from agentkernel.identity.authz.testing import AuthorizerContract, EngineToolContract  # noqa: E402
from agentkernel.identity.errors import AuthorizerError  # noqa: E402

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
SECTION = "authorization.authzen"
PDP_URL = "https://pdp.test"
EVALUATION = "/access/v1/evaluation"
EVALUATIONS = "/access/v1/evaluations"
LOGGER = "ak.identity.authz.authzen"
NO_USER = "%no-user"

ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support"], roles=["operator"])
ERIN = Principal(subject="erin", provider="oidc", namespace="https://idp.example")
ANONYMOUS = Principal.anonymous()
SLACK_SENDER = Principal(subject="U042", provider="messaging:slack", namespace="T123")

# An existing policy's names: none of them Open Agent Kernel's, in the subject, the resource, the actions or
# the properties. It never hears the names a caller goes by, only the facts they are worked out from.
REMAPPED = {
    "subject": {
        "everyone": "segment:all",
        "authenticated": "segment:signed-in",
        "user": "employee:{namespace}|{subject}",
        "group": "team:{name}",
        "role": "position:{name}",
        "provider": "idp:{name}",
    },
    "resource": {"agent": "assistant:{id}", "tag": "collection:{name}"},
    "levels": {"read": "view", "write": "operate", "admin": "manage"},
}
REMAPPED_WITH_TOOLS = {**REMAPPED, "tool": {"resource": "capability:{agent}.{tool}", "action": "invoke", "names": {"refund": "payments.refund"}}}
REMAPPED_PROPERTIES = {
    "subjects": None,
    "groups": "memberOf",
    "roles": "cerbos.roles",
    "provider": "idp",
    "namespace": "tenant",
    "anonymous": "guest",
}


class _Refused(Exception):
    """A request a decision point answers with an error status and a message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def by_names(subject: dict) -> set[str]:
    """The names a caller goes by, as a policy written over the `subjects` property reads them."""
    return set(subject.get("properties", {}).get("subjects", []))


class ByAttributes:
    """The names a caller goes by, as a policy that is never told them works them out.

    It reads the subject itself for a user, and the facts in its properties, under the names an existing
    policy has for them, for everything else. A subject with the placeholder id is no user.
    """

    def __init__(self, mapping: dict, properties: dict):
        self._names = AuthorizerMapping(mapping, SECTION)
        self._properties = properties

    def __call__(self, subject: dict) -> set[str]:
        held = subject.get("properties", {})
        forms = ["*"]
        if not held[self._properties["anonymous"]]:
            forms.append("authenticated")
        forms.extend(f"group:{group}" for group in held[self._properties["groups"]])
        forms.extend(f"role:{role}" for role in held[self._properties["roles"]])
        provider = held[self._properties["provider"]]
        forms.append(f"provider:{provider}")
        forms.extend(f"provider:{provider[: index + 1]}" for index, char in enumerate(provider) if char == ":")
        names = {self._names.subject(form).value for form in forms}
        if subject["id"] != NO_USER:
            names.add(f"{subject['type']}:{subject['id']}")
        return names


class DecisionPoint:
    """An Authorization API 1.0 decision point over rules held in memory, served through an `httpx.MockTransport`.

    A rule is (name, action, resource): whoever goes by the name may do the action on the resource. Which names
    a caller goes by is the policy's business, and `callers` is that part of it: by default the names in the
    subject's `subjects` property. A level implies nothing here: the contracts load a rule for each level a
    grant implies.

    A request is read the way the specification has it read. The subject, the resource and the action of an
    evaluation are required, each with its required strings (400 otherwise); the top-level ones of a batch are
    the defaults of its evaluations; a batch with no evaluations is a single evaluation; the answers come back
    in the order asked. 401 without the token it wants, 404 for a path it does not serve.
    """

    def __init__(
        self, rules=(), *, callers=by_names, token: str | None = None, batch: bool = True, max_evaluations: int | None = None, prefix: str = ""
    ):
        """
        :param rules: The policy, as (name, action, resource) rows.
        :param callers: Returns the names a subject goes by.
        :param token: The bearer token a request must carry. Omitted, none is asked for.
        :param batch: Whether the evaluations endpoint is served.
        :param max_evaluations: The most evaluations one request may hold, as a decision point limits them.
        :param prefix: The path the API is served under, for a decision point behind one.
        """
        self.rules = set(rules)
        self.callers = callers
        self.token = token
        self.batch = batch
        self.max_evaluations = max_evaluations
        self.prefix = prefix
        self.requests: list[httpx.Request] = []
        self.threads: list[int] = []
        self.decided: list[dict] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.threads.append(threading.get_ident())
        echoed = {"X-Request-ID": request.headers["X-Request-ID"]} if "X-Request-ID" in request.headers else {}
        try:
            return httpx.Response(200, json=self._answer(request), headers=echoed)
        except _Refused as refusal:
            return httpx.Response(refusal.status, text=refusal.message, headers=echoed)

    def _answer(self, request: httpx.Request) -> dict:
        served = {f"{self.prefix}{EVALUATION}"} | ({f"{self.prefix}{EVALUATIONS}"} if self.batch else set())
        if request.method != "POST" or request.url.path not in served:
            raise _Refused(404, "404 page not found")
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            raise _Refused(401, "missing or invalid access token")
        if request.headers.get("Content-Type") != "application/json":
            raise _Refused(400, "Content-Type must be application/json")
        try:
            body = json.loads(request.content)
        except ValueError:
            raise _Refused(400, "the body is not JSON") from None
        if not isinstance(body, dict):
            raise _Refused(400, "the body is not a JSON object")
        if request.url.path.endswith(EVALUATION):
            return {"decision": self._decide(body)}
        return self._evaluations(body)

    def _evaluations(self, body: dict) -> dict:
        items = body.get("evaluations")
        if not items:
            # Section 7.1: with no evaluations the request is a single evaluation.
            return {"decision": self._decide(body)}
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise _Refused(400, "evaluations is not an array of objects")
        if body.get("options", {}).get("evaluations_semantic", "execute_all") != "execute_all":
            raise _Refused(400, "only the execute_all semantic is served here")
        if self.max_evaluations is not None and len(items) > self.max_evaluations:
            raise _Refused(400, f"number of evaluations ({len(items)}) exceeds configured limit ({self.max_evaluations})")
        defaults = {key: body[key] for key in ("subject", "action", "resource", "context") if key in body}
        return {"evaluations": [{"decision": self._decide({**defaults, **item})} for item in items]}

    def _decide(self, evaluation: dict) -> bool:
        subject, resource, action = (evaluation.get(key) for key in ("subject", "resource", "action"))
        for name, entity, required in (("subject", subject, ("type", "id")), ("resource", resource, ("type", "id")), ("action", action, ("name",))):
            if not isinstance(entity, dict) or not all(isinstance(entity.get(key), str) and entity[key] for key in required):
                raise _Refused(400, f"invalid {name}: {' and '.join(required)} must be a non-empty string")
            if not isinstance(entity.get("properties", {}), dict):
                raise _Refused(400, f"invalid {name}: properties must be an object")
        self.decided.append({"subject": subject, "action": action, "resource": resource})
        asked = (action["name"], f"{resource['type']}:{resource['id']}")
        return any((name, *asked) in self.rules for name in self.callers(subject))

    def allow(self, name: str, action: str, resource: str) -> "DecisionPoint":
        """Add one rule to the policy."""
        self.rules.add((name, action, resource))
        return self

    @property
    def paths(self) -> list[str]:
        """The path of each request received, in order."""
        return [request.url.path for request in self.requests]

    @property
    def bodies(self) -> list[dict]:
        """The body of each request received, in order."""
        return [json.loads(request.content) for request in self.requests]

    @property
    def asked(self) -> list[tuple[str, str, str, str]]:
        """Each evaluation decided, as (subject type, subject id, action, resource)."""
        return [
            (
                decided["subject"]["type"],
                decided["subject"]["id"],
                decided["action"]["name"],
                f"{decided['resource']['type']}:{decided['resource']['id']}",
            )
            for decided in self.decided
        ]


def _no_tiers(agent_id: str) -> dict[str, AccessLevel]:
    return {}


def _tags(descriptors=()) -> AgentTags:
    return AgentTags(lambda: list(descriptors))


def _names(mapping=None) -> AuthorizerMapping:
    return AuthorizerMapping(mapping, SECTION)


def _authorizer(pdp: DecisionPoint | None = None, pdp_url: str = PDP_URL, **kwargs) -> AuthZENAuthorizer:
    """An authorizer asking ``pdp`` in place of the network."""
    kwargs.setdefault("system_tiers", _no_tiers)
    kwargs.setdefault("tags", _tags())
    kwargs.setdefault("transport", (pdp if pdp is not None else DecisionPoint()).transport)
    return AuthZENAuthorizer(pdp_url, **kwargs)


def _answering(handler) -> AuthZENAuthorizer:
    """An authorizer whose every request is answered by ``handler``."""
    return _authorizer(transport=httpx.MockTransport(handler))


def _loaded(contract, mapping=None, **kwargs) -> DecisionPoint:
    """A decision point holding a contract's policy, in the names of ``mapping``."""
    return DecisionPoint(contract.policy_rows(_names(mapping)), **kwargs)


def _question(principal: Principal, action: str = "read", resource: str = "agent:faq", mapping=None) -> EngineQuestion:
    return EngineQuestion(principal=principal, subjects=_names(mapping).subjects(principal), action=action, resource=resource)


class TestAuthZENContract(AuthorizerContract):
    @pytest.fixture
    def authorizer(self):
        return _authorizer(_loaded(self), tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestAuthZENContractFromConfig(AuthorizerContract):
    """The same policy asked through an `authorization` block, the way a deployment states it."""

    @pytest.fixture
    def authorizer(self):
        block = _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {"pdp_url": PDP_URL, "tools": self.TOOLS}})
        return AuthZENAuthorizer.from_config(block, system_tiers=_no_tiers, tags=_tags(self.DESCRIPTORS), transport=_loaded(self).transport)


class TestAuthZENContractInAnExistingPolicysNames(AuthorizerContract):
    """A decision point whose policy was written before Open Agent Kernel arrived, over attributes with names of its own."""

    @pytest.fixture
    def authorizer(self):
        pdp = _loaded(self, REMAPPED, callers=ByAttributes(REMAPPED, REMAPPED_PROPERTIES))
        return _authorizer(pdp, mapping=REMAPPED, subject_properties=REMAPPED_PROPERTIES, tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestAuthZENContractOneEvaluationAtATime(AuthorizerContract):
    """A decision point that serves the evaluation endpoint and no batch."""

    @pytest.fixture
    def authorizer(self):
        return _authorizer(_loaded(self, batch=False), tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestAuthZENToolContract(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        return _authorizer(_loaded(self, {"tool": {}}), mapping={"tool": {}}, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))


class TestAuthZENToolContractInAnExistingPolicysNames(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        pdp = _loaded(self, REMAPPED_WITH_TOOLS, callers=ByAttributes(REMAPPED_WITH_TOOLS, REMAPPED_PROPERTIES))
        return _authorizer(
            pdp,
            mapping=REMAPPED_WITH_TOOLS,
            subject_properties=REMAPPED_PROPERTIES,
            system_tiers=self.system_tiers,
            tags=_tags(self.DESCRIPTORS),
        )


class TestWhoACallerIsToADecisionPoint:
    """The subject is the caller's user. What else the caller is travels as the subject's properties."""

    async def _subject(self, principal: Principal, **kwargs) -> dict:
        pdp = DecisionPoint()
        await _authorizer(pdp, **kwargs).agent_level(principal, "faq")
        return pdp.bodies[0]["subject"]

    @pytest.mark.asyncio
    async def test_a_user_is_the_subject_and_what_else_it_is_are_its_properties(self):
        assert await self._subject(ALICE) == {
            "type": "user",
            "id": "alice",
            "properties": {
                "subjects": ["*", "authenticated", "user:alice", "group:support", "role:operator", "provider:oidc"],
                "groups": ["support"],
                "roles": ["operator"],
                "provider": "oidc",
                "namespace": "https://idp.example",
                "anonymous": False,
            },
        }

    @pytest.mark.asyncio
    async def test_the_anonymous_principal_is_asked_as_the_placeholder_and_never_under_its_own_subject(self):
        # Its own subject is only a stand-in, and a user could bear the same name.
        assert ANONYMOUS.subject == "anonymous"
        assert await self._subject(ANONYMOUS) == {
            "type": "user",
            "id": NO_USER,
            # No namespace: it has none, and a null property is left out.
            "properties": {"subjects": ["*", "provider:anonymous"], "groups": [], "roles": [], "provider": "anonymous", "anonymous": True},
        }

    @pytest.mark.asyncio
    async def test_a_messaging_sender_is_asked_as_the_placeholder_and_never_under_its_platform_id(self):
        # A platform id may be unverified and may be the subject of a user: a policy that names a user by id must not reach it.
        subject = await self._subject(SLACK_SENDER)

        assert (subject["type"], subject["id"]) == ("user", NO_USER)
        assert subject["properties"] == {
            "subjects": ["*", "authenticated", "provider:messaging:slack", "provider:messaging:"],
            "groups": [],
            "roles": [],
            "provider": "messaging:slack",
            "namespace": "T123",
            "anonymous": False,
        }
        assert "U042" not in json.dumps(subject)

    @pytest.mark.asyncio
    async def test_the_placeholder_is_the_id_the_class_states(self):
        assert AuthZENAuthorizer.PLACEHOLDER_ID == NO_USER
        assert (await self._subject(ANONYMOUS))["id"] == AuthZENAuthorizer.PLACEHOLDER_ID

    @pytest.mark.asyncio
    async def test_the_type_and_the_id_are_the_user_template_split_at_its_first_colon(self):
        mapping = {"subject": {"user": "employee:{namespace}|{subject}"}}

        assert {key: value for key, value in (await self._subject(ALICE, mapping=mapping)).items() if key != "properties"} == {
            "type": "employee",
            "id": "https://idp.example|alice",
        }
        # The placeholder is a subject of the same type.
        assert ((await self._subject(ANONYMOUS, mapping=mapping))["type"], (await self._subject(SLACK_SENDER, mapping=mapping))["type"]) == (
            "employee",
            "employee",
        )

    @pytest.mark.asyncio
    async def test_an_id_is_sent_as_it_is(self):
        odd = Principal(subject="auth0|a:b c#d*%", provider="oidc", namespace="https://idp.example")

        assert (await self._subject(odd))["id"] == "auth0|a:b c#d*%"

    @pytest.mark.asyncio
    async def test_the_names_a_caller_goes_by_are_the_mappings(self):
        subject = await self._subject(ALICE, mapping=REMAPPED)

        assert subject["properties"]["subjects"] == [
            "segment:all",
            "segment:signed-in",
            "employee:https://idp.example|alice",
            "team:support",
            "position:operator",
            "idp:oidc",
        ]
        # A form the mapping never sends is not among them.
        left_out = await self._subject(ALICE, mapping={"subject": {"everyone": None, "role": None}})
        assert left_out["properties"]["subjects"] == ["authenticated", "user:alice", "group:support", "provider:oidc"]

    @pytest.mark.asyncio
    async def test_a_property_is_sent_under_the_name_the_section_gives_it(self):
        subject = await self._subject(ALICE, subject_properties={"groups": "memberOf", "roles": "cerbos.roles", "namespace": "tenant"})

        assert subject["properties"] == {
            "subjects": ["*", "authenticated", "user:alice", "group:support", "role:operator", "provider:oidc"],
            "memberOf": ["support"],
            "cerbos.roles": ["operator"],
            "provider": "oidc",
            "tenant": "https://idp.example",
            "anonymous": False,
        }

    @pytest.mark.asyncio
    async def test_a_property_set_to_null_is_not_sent(self):
        subject = await self._subject(ALICE, subject_properties={"subjects": None, "namespace": None, "anonymous": None})

        assert subject["properties"] == {"groups": ["support"], "roles": ["operator"], "provider": "oidc"}

    @pytest.mark.asyncio
    async def test_with_every_property_null_the_subject_has_none(self):
        nothing = dict.fromkeys(("subjects", "groups", "roles", "provider", "namespace", "anonymous"))

        assert await self._subject(ALICE, subject_properties=nothing) == {"type": "user", "id": "alice"}

    @pytest.mark.asyncio
    async def test_a_group_or_a_role_with_no_name_is_not_sent(self):
        unnamed = Principal(subject="zed", provider="oidc", namespace="https://idp.example", groups=["", "support"], roles=[""])

        properties = (await self._subject(unnamed))["properties"]

        assert (properties["groups"], properties["roles"]) == (["support"], [])

    @pytest.mark.asyncio
    async def test_a_resource_is_the_type_and_the_id_of_its_name(self):
        pdp = DecisionPoint()
        descriptors = [AgentDescriptor(id="faq", name="faq", tags=["front:line"])]
        authorizer = _authorizer(pdp, mapping={"tool": {}}, tags=_tags(descriptors))

        await authorizer.agent_level(ALICE, "faq")
        await authorizer.check_tools(ALICE, "billing", ["refund"], READ)

        resources = [evaluation["resource"] for body in pdp.bodies for evaluation in body.get("evaluations", [body])]
        # Split at the first colon only; neither carries properties.
        assert {"type": "agent", "id": "faq"} in resources
        assert {"type": "tag", "id": "front:line"} in resources
        assert {"type": "tool", "id": "billing/refund"} in resources

    @pytest.mark.asyncio
    async def test_an_action_is_the_name_the_mapping_gives_the_level_or_the_tool(self):
        pdp = DecisionPoint()
        mapping = {"levels": {"read": "view", "write": None, "admin": "manage"}, "tool": {"action": "invoke"}}
        authorizer = _authorizer(pdp, mapping=mapping)

        await authorizer.agent_level(ALICE, "faq")
        await authorizer.check_tools(ALICE, "faq", ["refund"], READ)

        assert [evaluation["action"] for evaluation in pdp.bodies[0]["evaluations"]] == [{"name": "manage"}, {"name": "view"}]
        assert pdp.bodies[1]["action"] == {"name": "invoke"}

    @pytest.mark.asyncio
    async def test_nothing_else_is_sent(self):
        pdp = DecisionPoint()
        authorizer = _authorizer(pdp)

        await authorizer.agent_level(ALICE, "faq")
        await authorizer._allowed(_question(ALICE))

        # No context: Open Agent Kernel holds nothing of the environment a policy could not get itself.
        assert set(pdp.bodies[0]) == {"subject", "evaluations", "options"}
        assert all(set(evaluation) == {"action", "resource"} for evaluation in pdp.bodies[0]["evaluations"])
        assert set(pdp.bodies[1]) == {"subject", "action", "resource"}


class TestAsking:
    @pytest.mark.asyncio
    async def test_a_level_is_one_batch_off_the_event_loop(self):
        pdp = DecisionPoint().allow("group:support", "read", "tag:frontline")
        descriptors = [AgentDescriptor(id="faq", name="faq", tags=["frontline"])]

        assert await _authorizer(pdp, tags=_tags(descriptors)).agent_level(ALICE, "faq") == READ

        # Every level, on the agent and on its tag: six evaluations in one request.
        assert pdp.paths == [EVALUATIONS]
        assert sorted(pdp.asked) == sorted(
            ("user", "alice", level, resource) for level in ("admin", "write", "read") for resource in ("agent:faq", "tag:frontline")
        )
        assert pdp.threads != [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_a_batch_states_the_caller_once_and_asks_for_every_answer(self):
        pdp = DecisionPoint()

        await _authorizer(pdp).agent_level(ALICE, "faq")

        body = pdp.bodies[0]
        assert body["subject"]["id"] == "alice"
        assert body["evaluations"] == [
            {"action": {"name": level}, "resource": {"type": "agent", "id": "faq"}} for level in ("admin", "write", "read")
        ]
        # The default semantic, stated: a decision point that stopped at the first yes or no would leave answers out.
        assert body["options"] == {"evaluations_semantic": "execute_all"}

    @pytest.mark.asyncio
    async def test_the_answers_are_read_in_the_order_asked(self):
        pdp = DecisionPoint().allow("user:alice", "write", "agent:faq").allow("user:alice", "read", "agent:vault")
        authorizer = _authorizer(pdp)

        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert await authorizer.visible_agents(ALICE, ["billing", "faq", "ledger", "vault"]) == ["faq", "vault"]

    @pytest.mark.asyncio
    async def test_a_single_question_is_one_evaluation(self):
        pdp = DecisionPoint().allow("user:alice", "read", "agent:faq")
        authorizer = _authorizer(pdp)

        assert await authorizer._allowed(_question(ALICE)) is True
        assert await authorizer._allowed(_question(ALICE, action="write")) is False

        assert pdp.paths == [EVALUATION, EVALUATION]
        assert pdp.bodies[0]["action"] == {"name": "read"}
        assert pdp.bodies[0]["resource"] == {"type": "agent", "id": "faq"}
        assert pdp.bodies[0]["subject"]["id"] == "alice"
        assert pdp.threads[0] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_a_request_is_json_with_an_id_of_its_own_and_no_token_unless_one_is_named(self):
        pdp = DecisionPoint()
        authorizer = _authorizer(pdp)

        await authorizer.agent_level(ALICE, "faq")
        await authorizer.agent_level(ALICE, "billing")

        first, second = pdp.requests
        assert (first.method, first.headers["Content-Type"], first.headers["Accept"]) == ("POST", "application/json", "application/json")
        assert "Authorization" not in first.headers
        # What a failure here is matched to the decision point's own log by.
        assert re.fullmatch(r"[0-9a-f]{32}", first.headers["X-Request-ID"])
        assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]

    @pytest.mark.asyncio
    async def test_the_token_the_section_names_is_sent_as_a_bearer_token(self, monkeypatch):
        monkeypatch.setenv("PDP_TOKEN", "s3cret")
        pdp = DecisionPoint(token="s3cret").allow("user:alice", "read", "agent:faq")
        authorizer = _authorizer(pdp, token_key="PDP_TOKEN")

        assert await authorizer.agent_level(ALICE, "faq") == READ
        assert await authorizer._allowed(_question(ALICE)) is True
        assert [request.headers["Authorization"] for request in pdp.requests] == ["Bearer s3cret", "Bearer s3cret"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pdp_url", ["https://pdp.test/authz", "https://pdp.test/authz/"])
    async def test_the_api_is_asked_under_the_path_the_address_ends_in(self, pdp_url):
        pdp = DecisionPoint(prefix="/authz").allow("user:alice", "read", "agent:faq")
        authorizer = _authorizer(pdp, pdp_url)

        assert await authorizer.agent_level(ALICE, "faq") == READ
        assert await authorizer._allowed(_question(ALICE)) is True
        assert [str(request.url) for request in pdp.requests] == [f"https://pdp.test/authz{EVALUATIONS}", f"https://pdp.test/authz{EVALUATION}"]

    @pytest.mark.asyncio
    async def test_a_listing_is_one_decision_sent_in_requests_of_the_batch_size(self):
        pdp = DecisionPoint().allow("group:support", "read", "agent:faq")
        candidates = [f"agent-{index}" for index in range(20)] + ["faq"]

        assert await _authorizer(pdp).visible_agents(ALICE, candidates) == ["faq"]

        # Sixty-three evaluations: fifty, then the rest.
        assert [len(body["evaluations"]) for body in pdp.bodies] == [50, 13]
        assert len(set(pdp.threads)) == 1 and pdp.threads[0] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_the_batch_size_is_the_sections(self):
        candidates = [f"agent-{index}" for index in range(21)]
        small, large = DecisionPoint(max_evaluations=20), DecisionPoint()

        await _authorizer(small, batch_size=20).visible_agents(ALICE, candidates)
        await _authorizer(large, batch_size=200).visible_agents(ALICE, candidates)

        assert [len(body["evaluations"]) for body in small.bodies] == [20, 20, 20, 3]
        assert [len(body["evaluations"]) for body in large.bodies] == [63]

    @pytest.mark.asyncio
    async def test_a_batch_beyond_what_the_decision_point_takes_is_an_error(self):
        pdp = DecisionPoint(max_evaluations=20).allow("group:support", "read", "agent:agent-3")

        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 400$"):
            await _authorizer(pdp).visible_agents(ALICE, [f"agent-{index}" for index in range(21)])

    @pytest.mark.asyncio
    async def test_what_is_left_over_as_one_question_is_one_evaluation(self):
        pdp = DecisionPoint().allow("group:support", "read", "agent:agent-16")

        # Seventeen candidates are fifty-one evaluations: a batch of fifty, and the read level of the last.
        assert await _authorizer(pdp).visible_agents(ALICE, [f"agent-{index}" for index in range(17)]) == ["agent-16"]
        assert pdp.paths == [EVALUATIONS, EVALUATION]

    @pytest.mark.asyncio
    async def test_a_batch_size_of_one_asks_one_evaluation_at_a_time(self):
        pdp = DecisionPoint().allow("user:alice", "write", "agent:faq")

        assert await _authorizer(pdp, batch_size=1).agent_level(ALICE, "faq") == WRITE
        assert pdp.paths == [EVALUATION] * 3

    @pytest.mark.asyncio
    async def test_questions_about_two_callers_each_carry_their_own_subject(self):
        pdp = DecisionPoint().allow("user:erin", "read", "agent:faq")
        questions = [_question(ALICE), _question(ERIN), _question(ALICE, action="write"), _question(ERIN, action="write")]

        assert await _authorizer(pdp)._allowed_many(questions) == [False, True, False, False]

        # The first caller is the default; a question about the other says so itself.
        body = pdp.bodies[0]
        assert body["subject"]["id"] == "alice"
        assert ["subject" in evaluation for evaluation in body["evaluations"]] == [False, True, False, True]
        assert [evaluation["subject"]["id"] for evaluation in body["evaluations"] if "subject" in evaluation] == ["erin", "erin"]

    @pytest.mark.asyncio
    async def test_a_run_whose_tools_the_decision_point_decides_is_two_requests(self):
        # Admitted at a level, then every tool in one batch: the gate hands the level over with the tools.
        pdp = DecisionPoint().allow("group:support", "write", "agent:billing").allow("role:operator", "call", "tool:billing/refund")
        authorizer = _authorizer(pdp, mapping={"tool": {}})

        level = await authorizer.agent_level(ALICE, "billing")
        decisions = await authorizer.check_tools(ALICE, "billing", ["refund", "export", "lookup"], level)

        assert {tool: decision.allowed for tool, decision in decisions.items()} == {"refund": True, "export": False, "lookup": False}
        assert decisions["export"].reason == "Tool 'export' is refused by the authzen policy"
        assert pdp.paths == [EVALUATIONS, EVALUATIONS]

    def test_one_authorizer_answers_on_more_than_one_event_loop(self):
        # The gate asks on the server's loop for a run, and on a short-lived loop of its own for a synchronous caller.
        pdp = DecisionPoint().allow("group:support", "read", "agent:faq")
        authorizer = _authorizer(pdp)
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

    def test_it_is_an_engine_authorizer_named_authzen(self):
        authorizer = _authorizer()

        assert isinstance(authorizer, EngineAuthorizer)
        assert authorizer.name == "authzen"
        # A listing is one batch over the candidates; the API's search endpoints are not used.
        assert authorizer.capabilities.lists_resources is False


class TestADecisionPointWithNoBatchEndpoint:
    """The evaluations endpoint is optional. One that is not there is found out once, and never asked again."""

    @pytest.mark.asyncio
    async def test_it_is_asked_one_evaluation_at_a_time_from_then_on(self):
        pdp = DecisionPoint(batch=False).allow("group:support", "write", "agent:faq")
        authorizer = _authorizer(pdp)

        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert await authorizer.agent_level(ALICE, "faq") == WRITE

        # The batch once; then each level by itself, both times.
        assert pdp.paths == [EVALUATIONS, *[EVALUATION] * 6]
        assert pdp.asked[:3] == [("user", "alice", level, "agent:faq") for level in ("admin", "write", "read")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [404, 405, 501])
    async def test_each_way_a_server_says_it_has_no_such_endpoint_is_read_so(self, status):
        served = DecisionPoint().allow("user:alice", "read", "agent:faq")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status) if request.url.path == EVALUATIONS else served._handle(request)

        assert await _answering(handler).agent_level(ALICE, "faq") == READ
        assert served.paths == [EVALUATION] * 3

    @pytest.mark.asyncio
    async def test_it_is_said_once_in_the_log(self, caplog):
        authorizer = _authorizer(DecisionPoint(batch=False))

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await authorizer.agent_level(ALICE, "faq")
            await authorizer.visible_agents(ALICE, ["faq", "billing"])

            # Two requests that find it out at the same time still say it once.
            authorizer._found_no_batch(404)

        said = [record.getMessage() for record in caplog.records if record.name == LOGGER]
        assert said == [f"The decision point has no batch endpoint (HTTP 404 from {EVALUATIONS}): it is asked one evaluation at a time from now on"]

    @pytest.mark.asyncio
    async def test_a_listing_that_finds_it_out_midway_is_still_answered_whole(self):
        pdp = DecisionPoint(batch=False).allow("group:support", "read", "agent:agent-0").allow("group:support", "read", "agent:agent-20")
        candidates = [f"agent-{index}" for index in range(21)]

        assert await _authorizer(pdp).visible_agents(ALICE, candidates) == ["agent-0", "agent-20"]
        assert pdp.paths == [EVALUATIONS, *[EVALUATION] * 63]

    @pytest.mark.asyncio
    async def test_a_decision_point_that_serves_neither_endpoint_is_an_error(self):
        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 404$"):
            await _answering(lambda request: httpx.Response(404)).agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [400, 401, 403, 500, 503])
    async def test_any_other_refusal_of_a_batch_is_an_error_and_the_batch_is_asked_again(self, status):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(status, text="no")

        authorizer = _answering(handler)

        for _ in range(2):
            with pytest.raises(AuthorizerError, match=rf"^authzen could not answer: HTTP {status}$"):
                await authorizer.agent_level(ALICE, "faq")

        assert seen == [EVALUATIONS, EVALUATIONS]


class TestWhenTheDecisionPointCannotAnswer:
    """Nothing is approved, and the error names the engine and the kind of failure: never what was asked, the answer's text or a token."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [400, 401, 403, 500, 503])
    async def test_an_error_status_is_an_authorizer_error_with_the_status_and_none_of_the_body(self, status):
        authorizer = _answering(lambda request: httpx.Response(status, text="policy p-17 denies Bearer s3cret"))

        for ask in (authorizer.agent_level(ALICE, "faq"), authorizer._allowed(_question(ALICE))):
            with pytest.raises(AuthorizerError) as failed:
                await ask

            assert str(failed.value) == f"authzen could not answer: HTTP {status}"
            assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_what_the_decision_point_said_is_logged_for_whoever_turns_debug_on(self, caplog):
        pdp = DecisionPoint(token="expected")

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(AuthorizerError) as failed:
            await _authorizer(pdp).agent_level(ALICE, "faq")

        assert str(failed.value) == "authzen could not answer: HTTP 401"
        request_id = pdp.requests[0].headers["X-Request-ID"]
        assert f"The decision point answered HTTP 401 to request {request_id}: missing or invalid access token" in caplog.text

    @pytest.mark.asyncio
    async def test_a_long_answer_is_logged_in_part(self, caplog):
        authorizer = _answering(lambda request: httpx.Response(500, text="x" * 5000))

        with caplog.at_level(logging.DEBUG, logger=LOGGER), pytest.raises(AuthorizerError):
            await authorizer.agent_level(ALICE, "faq")

        assert "x" * 500 in caplog.text and "x" * 501 not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "described"),
        [
            (httpx.ConnectError("refused, with Bearer s3cret in the headers"), "ConnectError"),
            (httpx.ReadTimeout("no answer in 5s from https://pdp.internal"), "ReadTimeout"),
            (RuntimeError("the pool is closed"), "RuntimeError"),
        ],
        ids=["an-unreachable-decision-point", "a-timeout", "anything-else"],
    )
    async def test_a_request_that_gets_no_answer_is_an_authorizer_error_that_carries_none_of_it(self, failure, described):
        def handler(request: httpx.Request) -> httpx.Response:
            raise failure

        authorizer = _answering(handler)

        for ask in (authorizer.agent_level(ALICE, "faq"), authorizer._allowed(_question(ALICE))):
            with pytest.raises(AuthorizerError) as failed:
                await ask

            assert str(failed.value) == f"authzen could not answer: {described}"
            assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_a_redirect_is_not_followed(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(307, headers={"Location": "https://elsewhere.test/access/v1/evaluations"})

        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 307$"):
            await _answering(handler).agent_level(ALICE, "faq")

        assert seen == [f"{PDP_URL}{EVALUATIONS}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [201, 202, 204])
    async def test_only_a_200_is_an_answer(self, status):
        authorizer = _answering(lambda request: httpx.Response(status, json={"decision": True, "evaluations": [{"decision": True}] * 3}))

        with pytest.raises(AuthorizerError, match=rf"^authzen could not answer: HTTP {status}$"):
            await authorizer.agent_level(ALICE, "faq")
        with pytest.raises(AuthorizerError, match=rf"^authzen could not answer: HTTP {status}$"):
            await authorizer._allowed(_question(ALICE))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer", ["<html>ok</html>", "", '[{"decision": true}]', '"true"', "true"], ids=["html", "empty", "an-array", "a-string", "a-boolean"]
    )
    async def test_an_answer_that_is_not_a_json_object_is_an_error(self, answer):
        authorizer = _answering(lambda request: httpx.Response(200, text=answer))

        for ask in (authorizer.agent_level(ALICE, "faq"), authorizer._allowed(_question(ALICE))):
            with pytest.raises(AuthorizerError) as failed:
                await ask

            assert str(failed.value) == "authzen could not answer: an answer that is not a JSON object"
            assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{}, {"decision": "true"}, {"decision": 1}, {"decision": None}, {"allowed": True}])
    async def test_an_evaluation_answered_with_no_boolean_decision_is_an_error_and_not_a_no(self, answer):
        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: an answer with no decision$"):
            await _answering(lambda request: httpx.Response(200, json=answer))._allowed(_question(ALICE))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{}, {"decision": True}, {"evaluations": None}, {"evaluations": {"0": {"decision": True}}}])
    async def test_a_batch_answered_with_no_evaluations_is_an_error(self, answer):
        # Among them the single decision a server gives when it reads past the evaluations it was sent.
        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: an answer with no evaluations$"):
            await _answering(lambda request: httpx.Response(200, json=answer)).agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answered", [2, 4])
    async def test_a_batch_answered_with_another_number_of_decisions_fails_whole(self, answered):
        authorizer = _answering(lambda request: httpx.Response(200, json={"evaluations": [{"decision": True}] * answered}))

        with pytest.raises(AuthorizerError, match=rf"^authzen could not answer: {answered} answers to 3 evaluations$"):
            await authorizer.agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("odd", [{"decision": "true"}, {}, True, None, {"decision": 1}])
    async def test_a_batch_with_one_answer_that_is_no_decision_fails_whole(self, odd):
        authorizer = _answering(lambda request: httpx.Response(200, json={"evaluations": [{"decision": True}, odd, {"decision": True}]}))

        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: an answer with no decision$"):
            await authorizer.agent_level(ALICE, "faq")

    @pytest.mark.asyncio
    async def test_a_decision_is_read_and_whatever_comes_with_it_is_not(self):
        # Section 7.2.1: an evaluation the decision point could not make is a no, with what went wrong beside it.
        answers = {
            "decision": True,  # of a batch, to be ignored (section 7.2)
            "evaluations": [
                {"decision": False, "context": {"error": {"status": 404, "message": "Resource not found"}}},
                {"decision": True, "context": {"reason": "the support team may operate it"}, "extra": 1},
                {"decision": False},
            ],
        }

        assert await _answering(lambda request: httpx.Response(200, json=answers)).agent_level(ALICE, "faq") == WRITE

    @pytest.mark.asyncio
    async def test_a_listing_and_a_tool_decision_fail_the_same_way(self):
        authorizer = _authorizer(transport=httpx.MockTransport(lambda request: httpx.Response(500)), mapping={"tool": {}})

        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 500$"):
            await authorizer.visible_agents(ALICE, ["faq"])
        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 500$"):
            await authorizer.check_tools(ALICE, "faq", ["refund", "lookup"], READ)

    @pytest.mark.asyncio
    async def test_a_decision_point_that_refuses_a_request_it_cannot_read_is_an_error(self):
        # The stand-in holds a request to the specification: a resource with no id is not one.
        pdp = DecisionPoint()

        with pytest.raises(AuthorizerError, match=r"^authzen could not answer: HTTP 400$"):
            await _authorizer(pdp)._allowed(_question(ALICE, resource="agent:"))


class TestSettingsThatCannotBeUsed:
    """Each is refused when the authorizer is built, naming the setting. Nothing is sent."""

    @pytest.mark.parametrize(
        "pdp_url", ["pdp.internal:3592", "ftp://pdp.internal", "http://", "", "https://pdp.internal/?tenant=a", "https://pdp.internal/#v1"]
    )
    def test_a_pdp_url_that_is_not_the_base_address_of_a_decision_point(self, pdp_url):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(pdp_url)

        assert str(refused.value) == f"authorization.authzen.pdp_url ('{pdp_url}') is not an http or https address with no query and no fragment"

    @pytest.mark.parametrize("pdp_url", ["https://oak:hunter2@[bad]", "oak:hunter2@pdp.internal"], ids=["cannot-be-read", "no-scheme"])
    def test_a_pdp_url_that_is_no_address_and_may_hold_a_password_is_not_repeated(self, pdp_url):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(pdp_url)

        assert str(refused.value) == "authorization.authzen.pdp_url is not an http or https address with no query and no fragment"

    def test_a_pdp_url_that_carries_credentials_and_is_not_repeated(self):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer("https://oak:hunter2@pdp.internal")

        assert str(refused.value) == (
            "authorization.authzen.pdp_url carries credentials: name the secret that holds the token in authorization.authzen.token_key"
        )

    @pytest.mark.parametrize("timeout", [0, -1])
    def test_a_timeout_that_is_no_time(self, timeout):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(PDP_URL, timeout=timeout)

        assert str(refused.value) == f"authorization.authzen.timeout must be more than 0 seconds; it is {timeout}"

    @pytest.mark.parametrize("batch_size", [0, -5])
    def test_a_batch_size_below_one(self, batch_size):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(PDP_URL, batch_size=batch_size)

        assert str(refused.value) == f"authorization.authzen.batch_size must be at least 1; it is {batch_size}"

    def test_a_token_whose_secret_is_not_set(self, monkeypatch):
        monkeypatch.delenv("PDP_TOKEN", raising=False)

        with pytest.raises(AKConfigError, match=r"^authorization\.authzen\.token_key: secret 'PDP_TOKEN' not found"):
            AuthZENAuthorizer(PDP_URL, token_key="PDP_TOKEN")

    def test_a_token_key_that_is_not_the_name_of_a_secret(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.authzen\.token_key: 'the token itself' is not a secret key"):
            AuthZENAuthorizer(PDP_URL, token_key="the token itself")

    def test_a_token_whose_secret_is_empty(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return ""

        monkeypatch.delenv("PDP_TOKEN", raising=False)

        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(PDP_URL, token_key="PDP_TOKEN", secrets=SecretManager(provider=_Vault(), cache_ttl=0))

        assert str(refused.value) == "authorization.authzen.token_key: secret 'PDP_TOKEN' is empty"

    def test_a_user_template_set_to_null(self):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(PDP_URL, mapping={"subject": {"user": None}})

        assert str(refused.value) == (
            "authorization.authzen.mapping.subject.user is null: a decision point is asked about a subject, and the type of that subject is the template's"
        )

    @pytest.mark.parametrize(
        ("setting", "mapping"),
        [
            ("subject.user", {"subject": {"user": "{subject}"}}),
            ("resource.agent", {"resource": {"agent": "{id}"}}),
            ("resource.tag", {"resource": {"tag": "tag-{name}"}}),
            ("tool.resource", {"tool": {"resource": "{agent}/{tool}"}}),
        ],
    )
    def test_a_name_with_no_type_since_the_api_takes_a_type_and_an_id(self, setting, mapping):
        with pytest.raises(
            AKConfigError, match=rf"^authorization\.authzen\.mapping\.{re.escape(setting)} \('.*'\) must begin with a type and a colon"
        ):
            AuthZENAuthorizer(PDP_URL, mapping=mapping)

    def test_the_names_a_caller_goes_by_need_no_type(self):
        # They travel as a list of strings; only what is taken apart into a type and an id must have both.
        mapping = {"subject": {"everyone": "anyone", "authenticated": "signed-in", "group": "{name}", "role": "roles/{name}", "provider": "{name}"}}

        assert AuthZENAuthorizer(PDP_URL, mapping=mapping)._mapping.subject("group:support").value == "support"

    def test_a_property_the_section_does_not_have(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.authzen\.subject_properties is not a usable set of property names \(department: "):
            AuthZENAuthorizer(PDP_URL, subject_properties={"department": "dept"})

    def test_a_property_with_an_empty_name(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.authzen\.subject_properties is not a usable set of property names \(groups: "):
            AuthZENAuthorizer(PDP_URL, subject_properties={"groups": ""})

    def test_two_properties_under_one_name(self):
        with pytest.raises(AKConfigError) as refused:
            AuthZENAuthorizer(PDP_URL, subject_properties={"groups": "memberOf", "roles": "memberOf"})

        assert "groups and roles would both be sent as 'memberOf'" in str(refused.value)
        assert str(refused.value).startswith("authorization.authzen.subject_properties is not a usable set of property names (")

    def test_a_mapping_that_cannot_be_used_names_the_authzen_section(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.authzen\.mapping\.levels\.read is empty"):
            AuthZENAuthorizer(PDP_URL, mapping={"levels": {"read": ""}})

    def test_a_tool_policy_beside_a_tool_mapping_names_the_authzen_section(self):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.authzen\.tools and authorization\.authzen\.mapping\.tool both decide tools; keep one"
        ):
            AuthZENAuthorizer(PDP_URL, mapping={"tool": {}}, tools=[{"agent": "faq", "deny": ["purge"]}])


class TestTheClient:
    """What the HTTP client is built with. Nothing is sent until the first question."""

    def test_nothing_is_sent_when_the_authorizer_is_built(self):
        pdp = DecisionPoint()

        _authorizer(pdp)

        assert pdp.requests == []

    def test_one_client_is_kept_and_does_not_follow_a_redirect(self):
        authorizer = AuthZENAuthorizer(PDP_URL)

        # Kept for the life of the authorizer, so a connection is reused; synchronous, so it belongs to no event loop.
        assert isinstance(authorizer._client, httpx.Client)
        assert authorizer._client.follow_redirects is False
        assert authorizer._client.timeout == httpx.Timeout(5.0)

    def test_the_timeout_is_the_sections(self):
        assert AuthZENAuthorizer(PDP_URL, timeout=2.5)._client.timeout == httpx.Timeout(2.5)

    @pytest.mark.asyncio
    async def test_a_cookie_the_decision_point_sets_is_neither_kept_nor_sent_with_the_next_question(self):
        # The client is shared by every caller: a cookie one answer set would travel with the next caller's question.
        cookies: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            cookies.append(request.headers.get("Cookie"))
            return httpx.Response(200, json={"decision": False}, headers={"Set-Cookie": "PDP_SESSION=alice; Path=/"})

        authorizer = AuthZENAuthorizer(PDP_URL, transport=httpx.MockTransport(handler), tags=AgentTags(lambda: []), system_tiers=lambda agent_id: {})
        question = EngineQuestion(principal=ALICE, subjects=authorizer._mapping.subjects(ALICE), action="read", resource="agent:billing")
        await authorizer._allowed(question)
        await authorizer._allowed(question)

        assert cookies == [None, None]
        assert len(authorizer._client.cookies) == 0

    @pytest.mark.parametrize("pdp_url", ["http://pdp.internal", "http://10.0.0.7:3592", "http://cerbos:3592/"])
    def test_a_plain_http_decision_point_on_another_host_is_warned_about_when_it_is_built(self, pdp_url, caplog):
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            AuthZENAuthorizer(pdp_url)

        assert [record.getMessage() for record in caplog.records] == [
            "authorization.authzen.pdp_url is plain http to another host: who is asking, the token and the decisions travel unencrypted "
            "unless the network between them encrypts. Use https outside development"
        ]

    @pytest.mark.parametrize("pdp_url", [PDP_URL, "http://localhost:3592", "http://127.0.0.1:3592", "http://[::1]:3592"])
    def test_https_and_this_machine_are_not_warned_about(self, pdp_url, caplog):
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            AuthZENAuthorizer(pdp_url)

        assert caplog.records == []

    @pytest.mark.asyncio
    async def test_the_token_is_read_through_the_secret_manager_handed_over(self, monkeypatch):
        from agentkernel.secret import SecretManager, SecretProvider

        class _Vault(SecretProvider):
            def get_secret(self, key):
                return {"PDP_TOKEN": "from-the-vault"}.get(key)

        monkeypatch.delenv("PDP_TOKEN", raising=False)
        vault = SecretManager(provider=_Vault(), cache_ttl=0)
        block = _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {"pdp_url": PDP_URL, "token_key": "PDP_TOKEN"}})

        for build in (
            lambda pdp: AuthZENAuthorizer(PDP_URL, token_key="PDP_TOKEN", secrets=vault, tags=_tags(), transport=pdp.transport),
            lambda pdp: AuthZENAuthorizer.from_config(block, secrets=vault, tags=_tags(), transport=pdp.transport),
        ):
            pdp = DecisionPoint(token="from-the-vault").allow("user:alice", "read", "agent:faq")
            assert await build(pdp).agent_level(ALICE, "faq") == READ

    def test_the_default_names_are_open_agent_kernels_own(self):
        names = AuthZENAuthorizer(PDP_URL)._mapping

        assert names.subject("*").value == "*"
        assert names.subject("user:alice").value == "user:alice"
        assert (names.agent("faq"), names.tag("ops")) == ("agent:faq", "tag:ops")


class TestTheFactory:
    @pytest.fixture(autouse=True)
    def _fresh_factory(self):
        AuthorizerFactory.reset()
        yield
        AuthorizerFactory.reset()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["authzen", "AuthZEN"])
    async def test_the_authzen_type_builds_the_authorizer_from_its_section(self, name, monkeypatch):
        monkeypatch.setenv("PDP_TOKEN", "s3cret")
        block = _AuthorizationConfig.model_validate(
            {
                "type": name,
                "authzen": {
                    "pdp_url": "https://pdp.test/authz",
                    "token_key": "PDP_TOKEN",
                    "timeout": 3,
                    "batch_size": 2,
                    "subject_properties": {"groups": "memberOf", "subjects": None},
                    "mapping": {"subject": {"user": "employee:{subject}"}, "resource": {"agent": "assistant:{id}", "tag": None}},
                    "tools": [{"agent": "faq", "tiers": {"purge": "admin"}}],
                },
            }
        )

        authorizer = AuthorizerFactory.create(block)

        assert isinstance(authorizer, AuthZENAuthorizer)
        assert authorizer._client.timeout == httpx.Timeout(3.0)
        # Asked through a stand-in from here on: the client it built reaches the network.
        pdp = DecisionPoint(token="s3cret", prefix="/authz", callers=lambda subject: {f"team:{group}" for group in subject["properties"]["memberOf"]})
        pdp.allow("team:support", "write", "assistant:faq")
        authorizer._client = httpx.Client(transport=pdp.transport)
        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert [len(body["evaluations"]) for body in pdp.bodies[:1]] == [2]
        assert pdp.paths == [f"/authz{EVALUATIONS}", f"/authz{EVALUATION}"]
        subject = pdp.bodies[0]["subject"]
        assert (subject["type"], subject["id"], sorted(subject["properties"])) == (
            "employee",
            "alice",
            ["anonymous", "memberOf", "namespace", "provider", "roles"],
        )
        assert (await authorizer.check_tool(ALICE, "faq", "purge")).reason == "Tool 'purge' requires level admin; the current principal has write"

    @pytest.mark.asyncio
    async def test_a_block_is_built_with_the_tiers_and_the_tags_it_is_handed(self):
        block = _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {"pdp_url": PDP_URL, "mapping": {"tool": {}}}})
        pdp = DecisionPoint().allow("group:support", "read", "tag:frontline").allow("group:support", "call", "tool:faq/schedule_create")
        descriptors = [AgentDescriptor(id="faq", name="faq", tags=["frontline"])]

        authorizer = AuthZENAuthorizer.from_config(
            block, system_tiers=lambda agent_id: {"schedule_create": WRITE}, tags=_tags(descriptors), transport=pdp.transport
        )

        # The level comes through the tag, and the system tool is decided by its tier whatever the decision point holds.
        assert await authorizer.agent_level(ALICE, "faq") == READ
        assert (await authorizer.check_tool(ALICE, "faq", "schedule_create")).reason == (
            "Tool 'schedule_create' requires level write; the current principal has read"
        )

    def test_a_block_without_the_section_cannot_be_built_from(self):
        block = _AuthorizationConfig.model_construct(type="authzen", authzen=None)

        with pytest.raises(AKConfigError, match=r"authorization\.type authzen requires the authorization\.authzen block"):
            AuthZENAuthorizer.from_config(block)

    def test_the_identity_package_exports_it(self):
        import agentkernel.identity as identity

        assert identity.AuthZENAuthorizer is AuthZENAuthorizer
