"""`CasbinAuthorizer`: the `casbin` authorizer, which answers from a Casbin model and policy file (#603, spec 10.3).

It is an `EngineAuthorizer` whose one question is `enforce(subject, resource, action)`, asked for each of the
caller's subjects until one is allowed. The contract suites run over real policy files written by the fixtures
from `policy_rows`; the rest is what only this backend has: the model it packages, a model of the operator's
own, the files it refuses at startup, and where the enforcer runs.

The whole file needs the `casbin` extra. What needs no Casbin (the config section, the factory naming the
missing extra) is in `test_config.py` and `test_authorizer_static.py`.
"""

import asyncio
import threading
from pathlib import Path

import pytest

pytest.importorskip("casbin", reason="the casbin extra is not installed")

from agentkernel.core.config import _AuthorizationConfig  # noqa: E402
from agentkernel.core.model import AccessLevel, AgentDescriptor, Principal  # noqa: E402
from agentkernel.core.util.factory import AKConfigError  # noqa: E402
from agentkernel.identity.authz.base import Decision  # noqa: E402
from agentkernel.identity.authz.casbin import CasbinAuthorizer  # noqa: E402
from agentkernel.identity.authz.engine import EngineAuthorizer  # noqa: E402
from agentkernel.identity.authz.factory import AuthorizerFactory  # noqa: E402
from agentkernel.identity.authz.mapping import AuthorizerMapping  # noqa: E402
from agentkernel.identity.authz.tags import AgentTags  # noqa: E402
from agentkernel.identity.authz.testing import AuthorizerContract, EngineToolContract  # noqa: E402
from agentkernel.identity.errors import AuthorizerError  # noqa: E402

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
SECTION = "authorization.casbin"

ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support"], roles=["operator"])
ERIN = Principal(subject="erin", provider="oidc", namespace="https://idp.example")
ANONYMOUS = Principal.anonymous()

REMAPPED = {
    "subject": {
        "everyone": "public",
        "authenticated": "member:any",
        "user": "employee:{namespace}/{subject}",
        "group": "team:{name}",
        "role": "position:{name}",
        "provider": "idp:{name}",
    },
    "resource": {"agent": "assistant:{id}", "tag": "collection:{name}"},
    "levels": {"read": "viewer", "write": "editor", "admin": "owner"},
}
REMAPPED_WITH_TOOLS = {**REMAPPED, "tool": {"resource": "capability:{agent}.{tool}", "action": "invoke", "names": {"refund": "payments.refund"}}}

# A model of an operator's own: a resource rule may end in a wildcard, which the packaged model has no notion of.
WILDCARD_MODEL = """
[request_definition]
r = sub, obj, act

[policy_definition]
p = sub, obj, act

[policy_effect]
e = some(where (p.eft == allow))

[matchers]
m = r.sub == p.sub && keyMatch(r.obj, p.obj) && r.act == p.act
"""


def _no_tiers(agent_id: str) -> dict[str, AccessLevel]:
    return {}


def _tags(descriptors=()) -> AgentTags:
    return AgentTags(lambda: list(descriptors))


def _policy(tmp_path: Path, rows=(), lines=()) -> str:
    """Write a policy file: the rows of a contract as `p` rules, then any lines given as they are."""
    path = tmp_path / "policy.csv"
    rules = [f"p, {subject}, {resource}, {action}" for subject, action, resource in rows]
    path.write_text("\n".join([*rules, *lines]) + "\n")
    return str(path)


def _file(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _authorizer(tmp_path: Path, *lines: str, **kwargs) -> CasbinAuthorizer:
    kwargs.setdefault("system_tiers", _no_tiers)
    kwargs.setdefault("tags", _tags())
    return CasbinAuthorizer(_policy(tmp_path, lines=lines), **kwargs)


class TestCasbinContract(AuthorizerContract):
    @pytest.fixture
    def authorizer(self, tmp_path):
        return CasbinAuthorizer(_policy(tmp_path, self.policy_rows()), tools=self.TOOLS, system_tiers=_no_tiers, tags=_tags(self.DESCRIPTORS))


class TestCasbinContractFromConfig(AuthorizerContract):
    """The same policy read from an `authorization` block, the way a deployment states it."""

    @pytest.fixture
    def authorizer(self, tmp_path):
        block = _AuthorizationConfig.model_validate(
            {"type": "casbin", "casbin": {"policy": _policy(tmp_path, self.policy_rows()), "tools": self.TOOLS}}
        )
        return CasbinAuthorizer.from_config(block, system_tiers=_no_tiers, tags=_tags(self.DESCRIPTORS))


class TestCasbinContractInAnEnginesOwnNames(AuthorizerContract):
    """A policy file written in names of the operator's own: only the `mapping` says so."""

    @pytest.fixture
    def authorizer(self, tmp_path):
        policy = _policy(tmp_path, self.policy_rows(AuthorizerMapping(REMAPPED, SECTION)))
        return CasbinAuthorizer(policy, mapping=REMAPPED, tools=self.TOOLS, system_tiers=_no_tiers, tags=_tags(self.DESCRIPTORS))


class TestCasbinToolContract(EngineToolContract):
    @pytest.fixture
    def authorizer(self, tmp_path):
        return CasbinAuthorizer(
            _policy(tmp_path, self.policy_rows()), mapping={"tool": {}}, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS)
        )


class TestCasbinToolContractInAnEnginesOwnNames(EngineToolContract):
    @pytest.fixture
    def authorizer(self, tmp_path):
        policy = _policy(tmp_path, self.policy_rows(AuthorizerMapping(REMAPPED_WITH_TOOLS, SECTION)))
        return CasbinAuthorizer(policy, mapping=REMAPPED_WITH_TOOLS, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))


class TestThePackagedModel:
    def test_it_ships_beside_the_backend(self):
        import agentkernel.identity.authz.casbin as backend

        assert CasbinAuthorizer.PACKAGED_MODEL == Path(backend.__file__).with_name("casbin_model.conf")
        assert "[matchers]" in CasbinAuthorizer.PACKAGED_MODEL.read_text()

    def test_it_is_an_engine_authorizer_named_casbin(self, tmp_path):
        authorizer = _authorizer(tmp_path)

        assert isinstance(authorizer, EngineAuthorizer)
        assert authorizer.name == "casbin"
        assert authorizer.capabilities.lists_resources is False

    @pytest.mark.asyncio
    async def test_a_rule_gives_its_level_with_no_rule_for_the_levels_below(self, tmp_path):
        # The highest yes is the level, so one `write` rule is enough: it needs no `read` rule beside it.
        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, write")

        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert (await authorizer.check_tool(ALICE, "faq", "search")).allowed  # a read tool, reached by write

    @pytest.mark.asyncio
    async def test_the_highest_rule_among_the_subjects_wins(self, tmp_path):
        authorizer = _authorizer(
            tmp_path, "p, authenticated, agent:faq, read", "p, role:operator, agent:faq, admin", "p, group:support, agent:faq, write"
        )

        assert await authorizer.agent_level(ALICE, "faq") == ADMIN
        assert await authorizer.agent_level(ERIN, "faq") == READ

    @pytest.mark.asyncio
    async def test_a_subject_mapped_to_another_holds_what_that_one_holds(self, tmp_path):
        # Casbin's own roles: the operator maps a group to a role, and a user to a group, in the policy file.
        authorizer = _authorizer(
            tmp_path,
            "p, role:oncall, agent:k8s, write",
            "g, group:support, role:oncall",
            "g, user:erin, group:support",
        )

        assert await authorizer.agent_level(ALICE, "k8s") == WRITE  # in the support group
        assert await authorizer.agent_level(ERIN, "k8s") == WRITE  # mapped to the group, and so to the role
        assert await authorizer.agent_level(ANONYMOUS, "k8s") is None

    @pytest.mark.asyncio
    async def test_names_are_matched_exactly(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, *, agent:faq, read", "p, group:supp, agent:billing, write")

        assert await authorizer.agent_level(ANONYMOUS, "faq") == READ  # `*` is the name of everyone, not a pattern
        assert await authorizer.agent_level(ANONYMOUS, "faq-internal") is None
        assert await authorizer.agent_level(ALICE, "billing") is None  # group:supp is not group:support

    @pytest.mark.asyncio
    async def test_comments_and_blank_lines_are_not_rules(self, tmp_path):
        authorizer = _authorizer(tmp_path, "# who may reach the FAQ agent", "", "p, group:support, agent:faq, read", "   ", "# end")

        assert await authorizer.agent_level(ALICE, "faq") == READ

    @pytest.mark.asyncio
    async def test_a_tag_rule_covers_the_agents_carrying_the_tag(self, tmp_path):
        descriptors = [AgentDescriptor(id="billing", name="billing", tags=["finance"]), AgentDescriptor(id="faq", name="faq")]
        authorizer = _authorizer(tmp_path, "p, group:support, tag:finance, read", tags=_tags(descriptors))

        assert await authorizer.visible_agents(ALICE, ["faq", "billing"]) == ["billing"]

    @pytest.mark.asyncio
    async def test_a_tool_rule_is_a_rule_like_any_other_once_the_mapping_hands_tools_over(self, tmp_path):
        authorizer = _authorizer(
            tmp_path,
            "p, group:support, agent:billing, read",
            "p, role:operator, tool:billing/refund, call",
            mapping={"tool": {}},
        )

        assert await authorizer.check_tool(ALICE, "billing", "refund") == Decision(allowed=True)
        assert await authorizer.check_tool(ALICE, "billing", "export") == Decision(
            allowed=False, reason="Tool 'export' is refused by the casbin policy"
        )


class TestAModelOfTheOperatorsOwn:
    @pytest.mark.asyncio
    async def test_it_is_used_as_it_is(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, group:support, agent:support-*, write", model=_file(tmp_path, "model.conf", WILDCARD_MODEL))

        assert await authorizer.agent_level(ALICE, "support-triage") == WRITE
        assert await authorizer.agent_level(ALICE, "support-billing") == WRITE
        assert await authorizer.agent_level(ALICE, "faq") is None

    @pytest.mark.asyncio
    async def test_a_rule_type_the_packaged_model_has_is_refused_where_the_operators_model_has_none(self, tmp_path):
        # The wildcard model defines no `g`, so a `g` line is not a rule there.
        with pytest.raises(AKConfigError, match=r"line 2: 'g' is not a rule type of the model; it has p"):
            _authorizer(
                tmp_path, "p, group:support, agent:faq, read", "g, group:sre, role:operator", model=_file(tmp_path, "model.conf", WILDCARD_MODEL)
            )


class TestFilesThatCannotBeUsed:
    """Each is refused when the authorizer is built, naming the setting: Casbin itself would load most of them and
    fail, or drop the rule without a word, on the first question."""

    def test_a_policy_that_is_not_a_file(self, tmp_path):
        missing = str(tmp_path / "nope.csv")

        with pytest.raises(AKConfigError) as refused:
            CasbinAuthorizer(missing)

        assert str(refused.value) == f"authorization.casbin.policy: '{missing}' is not a file"

    def test_a_policy_that_is_a_directory(self, tmp_path):
        with pytest.raises(AKConfigError, match=r"^authorization\.casbin\.policy: '.*' is not a file$"):
            CasbinAuthorizer(str(tmp_path))

    def test_a_model_that_is_not_a_file(self, tmp_path):
        missing = str(tmp_path / "model.conf")

        with pytest.raises(AKConfigError) as refused:
            CasbinAuthorizer(_policy(tmp_path), model=missing)

        assert str(refused.value) == f"authorization.casbin.model: '{missing}' is not a file"

    def test_a_model_casbin_cannot_parse(self, tmp_path):
        model = _file(tmp_path, "model.conf", "this is not a model\n")

        with pytest.raises(AKConfigError, match=r"^authorization\.casbin\.model \('.*model\.conf'\) is not a model Casbin can load: RuntimeError: "):
            CasbinAuthorizer(_policy(tmp_path), model=model)

    @pytest.mark.parametrize("line", ["x, group:support, agent:faq, read", "P, group:support, agent:faq, read", "allow group:support on agent:faq"])
    def test_a_line_that_is_no_rule_of_the_model_is_named_by_its_number(self, tmp_path, line):
        # Casbin drops such a line without a word, and with it the grant (or, in a model with deny rules, the refusal).
        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, group:support, agent:faq, read", "# a comment", line)

        kind = line.split(",", 1)[0].strip()
        assert str(refused.value).startswith("authorization.casbin.policy ('")
        assert str(refused.value).endswith(f"policy.csv') line 3: '{kind}' is not a rule type of the model; it has p and g")

    def test_a_rule_with_the_wrong_number_of_values_is_shown(self, tmp_path):
        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, group:support, agent:faq, read", "p, group:support, agent:faq")

        assert str(refused.value).endswith("policy.csv'): the rule 'p, group:support, agent:faq' has 2 values where the model's 'p' takes 3")

    def test_a_grouping_rule_with_a_value_too_many_is_shown(self, tmp_path):
        # Casbin keeps the extra value and still links the first two, so the row would grant the role to everyone
        # it names whatever the third value was meant to restrict it to.
        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, role:admin, agent:faq, admin", "g, user:alice, role:admin, tenant-a")

        assert str(refused.value).endswith("policy.csv'): the rule 'g, user:alice, role:admin, tenant-a' has 3 values where the model's 'g' takes 2")

    @pytest.mark.asyncio
    async def test_a_grouping_rule_is_measured_against_its_own_definition(self, tmp_path):
        # A model of the operator's own may define a wider one (`g2 = _, _, _`): its rows take three values, not two.
        packaged = CasbinAuthorizer.PACKAGED_MODEL.read_text()
        model = _file(tmp_path, "model.conf", packaged.replace("g = _, _\n", "g = _, _\ng2 = _, _, _\n"))
        assert "g2 = _, _, _" in Path(model).read_text()

        accepted = _authorizer(tmp_path, "p, role:admin, agent:faq, admin", "g, user:alice, role:admin", "g2, a, b, c", model=model)
        assert await accepted.agent_level(Principal(subject="alice", provider="oidc", namespace="n"), "faq") == AccessLevel.ADMIN

        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, role:admin, agent:faq, admin", "g2, a, b, c, d", model=model)
        assert str(refused.value).endswith("the rule 'g2, a, b, c, d' has 4 values where the model's 'g2' takes 3")

    def test_a_conditional_grouping_rule_takes_its_parameters_and_no_more(self, tmp_path):
        # `g = _, _, (_, _)`: a link with two parameters, so a row is four values long.
        packaged = CasbinAuthorizer.PACKAGED_MODEL.read_text()
        model = _file(tmp_path, "model.conf", packaged.replace("g = _, _\n", "g = _, _, (_, _)\n"))

        _authorizer(tmp_path, "p, role:admin, agent:faq, admin", "g, user:alice, role:admin, 2026-01-01, 2027-01-01", model=model)

        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, role:admin, agent:faq, admin", "g, user:alice, role:admin, 2026-01-01, 2027-01-01, more", model=model)
        assert str(refused.value).endswith("has 5 values where the model's 'g' takes 4")

    def test_a_policy_casbin_cannot_load(self, tmp_path):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.casbin\.policy \('.*policy\.csv'\) is not a policy Casbin can load with the model: "
        ):
            _authorizer(tmp_path, "g, group:support")  # a mapping of one subject to nothing

    @pytest.mark.parametrize(
        ("change", "failure"),
        [
            (("r = sub, obj, act", "r = sub, dom, obj, act"), "RuntimeError: invalid request size"),
            (("r.act == p.act", "nosuch(p.act, r.act) &&&"), "SyntaxError: "),
            (("[matchers]", "[matcher]"), "RuntimeError: "),
        ],
        ids=["a-request-with-a-domain", "a-matcher-that-is-not-an-expression", "no-matchers"],
    )
    def test_a_model_that_cannot_answer_the_question_is_refused_before_it_is_asked(self, tmp_path, change, failure):
        packaged = CasbinAuthorizer.PACKAGED_MODEL.read_text()
        assert change[0] in packaged
        model = _file(tmp_path, "model.conf", packaged.replace(*change))

        with pytest.raises(AKConfigError) as refused:
            _authorizer(tmp_path, "p, group:support, agent:faq, read", model=model)

        message = str(refused.value)
        assert message.startswith("authorization.casbin.model ('") and "') and authorization.casbin.policy ('" in message
        assert f"cannot answer whether a subject may do an action on a resource: {failure}" in message

    def test_a_mapping_that_cannot_be_used_names_the_casbin_section(self, tmp_path):
        with pytest.raises(AKConfigError, match=r"^authorization\.casbin\.mapping\.levels\.read is empty"):
            _authorizer(tmp_path, mapping={"levels": {"read": ""}})

    def test_a_tool_policy_beside_a_tool_mapping_names_the_casbin_section(self, tmp_path):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.casbin\.tools and authorization\.casbin\.mapping\.tool both decide tools; keep one"
        ):
            _authorizer(tmp_path, mapping={"tool": {}}, tools=[{"agent": "faq", "deny": ["purge"]}])


class TestAnswering:
    @staticmethod
    def _recording(authorizer: CasbinAuthorizer) -> list[tuple[tuple[str, ...], int]]:
        """Record each `enforce` call the authorizer makes: what was asked, and on which thread."""
        asked: list[tuple[tuple[str, ...], int]] = []
        enforce = authorizer._enforcer.enforce

        def recording(*request):
            asked.append((request, threading.get_ident()))
            return enforce(*request)

        authorizer._enforcer.enforce = recording
        return asked

    @pytest.mark.asyncio
    async def test_the_policy_is_asked_off_the_event_loop_in_one_hop_for_the_batch(self, tmp_path):
        # A question scans the policy, once per subject: a level is dozens of scans, which the event loop must not wait out.
        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, read")
        asked = self._recording(authorizer)

        assert await authorizer.agent_level(ALICE, "faq") == READ

        threads = {thread for _, thread in asked}
        assert len(asked) > 1
        assert len(threads) == 1 and threading.get_ident() not in threads

    @pytest.mark.asyncio
    async def test_a_single_question_takes_the_same_path(self, tmp_path):
        from agentkernel.identity.authz.engine import EngineQuestion

        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, read")
        asked = self._recording(authorizer)
        question = EngineQuestion(principal=ALICE, subjects=AuthorizerMapping(None, SECTION).subjects(ALICE), action="read", resource="agent:faq")

        assert await authorizer._allowed(question) is True
        assert threading.get_ident() not in {thread for _, thread in asked}

    @pytest.mark.asyncio
    async def test_each_subject_is_asked_as_subject_resource_action_until_one_is_allowed(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, authenticated, agent:faq, read", mapping={"levels": {"write": None, "admin": None}})
        asked = self._recording(authorizer)

        assert await authorizer.agent_level(ALICE, "faq") == READ

        # Everyone, then any authenticated caller, which the rule names: the user, group, role and provider are not asked.
        assert [request for request, _ in asked] == [("*", "agent:faq", "read"), ("authenticated", "agent:faq", "read")]

    @pytest.mark.asyncio
    async def test_a_principal_no_rule_names_is_asked_about_under_every_subject(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, group:cx, agent:faq, read", mapping={"levels": {"write": None, "admin": None}})
        asked = self._recording(authorizer)

        assert await authorizer.agent_level(ALICE, "faq") is None
        assert [request[0] for request, _ in asked] == ["*", "authenticated", "user:alice", "group:support", "role:operator", "provider:oidc"]

    @pytest.mark.asyncio
    async def test_a_failure_while_answering_is_an_authorizer_error_that_carries_none_of_it(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, read")

        def failing(*request):
            raise RuntimeError("p, group:board, agent:payroll, admin could not be evaluated")

        authorizer._enforcer.enforce = failing

        with pytest.raises(AuthorizerError) as failed:
            await authorizer.agent_level(ALICE, "faq")

        assert str(failed.value) == "casbin could not answer: RuntimeError"
        assert failed.value.__cause__ is None and failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_the_policy_is_read_once_when_the_authorizer_is_built(self, tmp_path):
        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, read")

        (tmp_path / "policy.csv").write_text("p, group:support, agent:faq, admin\n")

        assert await authorizer.agent_level(ALICE, "faq") == READ

    @pytest.mark.asyncio
    async def test_a_relative_path_is_read_from_the_working_directory(self, tmp_path, monkeypatch):
        _policy(tmp_path, lines=["p, group:support, agent:faq, write"])
        monkeypatch.chdir(tmp_path)

        authorizer = CasbinAuthorizer("policy.csv", system_tiers=_no_tiers, tags=_tags())

        assert await authorizer.agent_level(ALICE, "faq") == WRITE

    def test_the_policy_file_is_left_as_it_was(self, tmp_path):
        path = _policy(tmp_path, lines=["# ours", "p, group:support, agent:faq, read"])
        before = Path(path).read_bytes()

        authorizer = CasbinAuthorizer(path, system_tiers=_no_tiers, tags=_tags())
        asyncio.run(authorizer.agent_level(ALICE, "faq"))

        assert Path(path).read_bytes() == before

    def test_one_authorizer_answers_on_more_than_one_event_loop(self, tmp_path):
        # The gate asks on the server's loop for a run, and on a short-lived loop of its own for a synchronous caller.
        authorizer = _authorizer(tmp_path, "p, group:support, agent:faq, read")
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


class TestTheFactory:
    @pytest.fixture(autouse=True)
    def _fresh_factory(self):
        AuthorizerFactory.reset()
        yield
        AuthorizerFactory.reset()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["casbin", "Casbin"])
    async def test_the_casbin_type_builds_the_authorizer_from_its_section(self, tmp_path, name):
        block = _AuthorizationConfig.model_validate(
            {
                "type": name,
                "casbin": {
                    "policy": _policy(tmp_path, lines=["p, team:support, assistant:faq, write"]),
                    "mapping": {"subject": {"group": "team:{name}"}, "resource": {"agent": "assistant:{id}", "tag": None}},
                    "tools": [{"agent": "faq", "tiers": {"purge": "admin"}}],
                },
            }
        )

        authorizer = AuthorizerFactory.create(block)

        assert isinstance(authorizer, CasbinAuthorizer)
        assert await authorizer.agent_level(ALICE, "faq") == WRITE
        assert (await authorizer.check_tool(ALICE, "faq", "purge")).reason == "Tool 'purge' requires level admin; the current principal has write"

    @pytest.mark.asyncio
    async def test_a_model_of_the_operators_own_is_read_from_the_section(self, tmp_path):
        block = _AuthorizationConfig.model_validate(
            {
                "type": "casbin",
                "casbin": {
                    "model": _file(tmp_path, "model.conf", WILDCARD_MODEL),
                    "policy": _policy(tmp_path, lines=["p, group:support, agent:*, read"]),
                    "mapping": {"resource": {"tag": None}},
                },
            }
        )

        assert await AuthorizerFactory.create(block).agent_level(ALICE, "anything") == READ

    def test_a_block_without_the_section_cannot_be_built_from(self):
        block = _AuthorizationConfig.model_construct(type="casbin", casbin=None)

        with pytest.raises(AKConfigError, match=r"authorization\.type casbin requires the authorization\.casbin block"):
            CasbinAuthorizer.from_config(block)

    def test_the_identity_package_exports_it(self):
        import agentkernel.identity as identity

        assert identity.CasbinAuthorizer is CasbinAuthorizer
