"""`EngineAuthorizer`: what the policy engines share (#603, spec 10.2a and 10.6).

An engine answers one question, whether any of a principal's subjects may do an action on a resource. This class
turns the four questions of an `Authorizer` into those, in the names the `mapping` gives, asks a level or a
listing in one batch, keeps tool decisions with Open Agent Kernel's tool policy unless `mapping.tool` hands them
to the engine, and turns an engine that cannot answer into an `AuthorizerError` that approves nothing.

The engine here is a table of (subject, action, resource) rows, which is what `policy_rows` writes. The same
class, reached by a dotted path, is how an application plugs in a policy system of its own.
"""

import pytest
from pydantic import Field

from agentkernel.core.config import _AuthorizationConfig, _AuthorizerMappingConfig, _SubjectMappingConfig
from agentkernel.core.model import AccessLevel, AgentDescriptor, Principal, SystemTool
from agentkernel.core.registry import InMemoryAgentRegistry
from agentkernel.core.runtime import Runtime
from agentkernel.core.session.in_memory import InMemorySessionStore
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity.authz.base import Decision
from agentkernel.identity.authz.engine import EngineAuthorizer, EngineQuestion
from agentkernel.identity.authz.factory import AuthorizerFactory
from agentkernel.identity.authz.mapping import AuthorizerMapping, Subject
from agentkernel.identity.authz.tags import AgentTags
from agentkernel.identity.authz.testing import AuthorizerContract, EngineToolContract
from agentkernel.identity.errors import AuthorizerError
from agentkernel.identity.registry.testing import ContractAgent

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
SECTION = "authorization.table"

ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support"], roles=["operator"])
ERIN = Principal(subject="erin", provider="oidc", namespace="https://idp.example")

# Every name an engine of an enterprise's own might use in place of Open Agent Kernel's.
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


def _no_tiers(agent_id: str) -> dict[str, AccessLevel]:
    return {}


def _tags(descriptors) -> AgentTags:
    return AgentTags(lambda: list(descriptors))


def _never_read() -> list[AgentDescriptor]:
    raise AssertionError("the registry was read for tags the mapping leaves out")


class TableAuthorizer(EngineAuthorizer):
    """An engine that is a set of (subject, action, resource) rows, and records what it was asked."""

    name = "table"

    def __init__(self, rows=(), *, mapping=None, tools=(), system_tiers=_no_tiers, tags=None, section=SECTION):
        super().__init__(section=section, mapping=mapping, tools=tools, system_tiers=system_tiers, tags=tags if tags is not None else _tags([]))
        self.rows = set(rows)
        self.batches: list[list[EngineQuestion]] = []

    async def _allowed(self, question):
        return any((subject.value, question.action, question.resource) in self.rows for subject in question.subjects)

    async def _allowed_many(self, questions):
        self.batches.append(list(questions))
        return await super()._allowed_many(questions)

    def asked(self) -> list[tuple[str, str]]:
        return [(question.action, question.resource) for batch in self.batches for question in batch]


class TestTheContractInOAKsOwnNames(AuthorizerContract):
    @pytest.fixture
    def authorizer(self):
        return TableAuthorizer(self.policy_rows(), tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))


class TestTheContractInAnEnginesOwnNames(AuthorizerContract):
    """The same policy, held by an engine under names of its own: only the `mapping` changes."""

    @pytest.fixture
    def authorizer(self):
        rows = self.policy_rows(AuthorizerMapping(REMAPPED, SECTION))
        return TableAuthorizer(rows, mapping=REMAPPED, tools=self.TOOLS, tags=_tags(self.DESCRIPTORS))

    def test_the_policy_was_loaded_in_the_engines_names(self):
        rows = set(self.policy_rows(AuthorizerMapping(REMAPPED, SECTION)))

        assert ("position:admin", "owner", "assistant:billing") in rows
        assert ("employee:static/dave", "editor", "collection:support") in rows
        assert ("employee:static/dave", "viewer", "collection:support") in rows  # a level implies the lower ones
        assert ("idp:messaging:", "viewer", "assistant:billing") in rows
        assert not {name for row in rows for name in row} & {"*", "authenticated", "read", "write", "admin"}


class TestTheContractWithTagsLeftOut(AuthorizerContract):
    """An engine with no notion of a tag: the policy names the agents themselves, and the registry is never read."""

    MAPPING = {"resource": {"tag": None}}

    @pytest.fixture
    def authorizer(self):
        rows = self.policy_rows(AuthorizerMapping(self.MAPPING, SECTION))
        return TableAuthorizer(rows, mapping=self.MAPPING, tools=self.TOOLS, tags=AgentTags(_never_read))

    def test_a_tag_grant_was_loaded_as_the_agents_carrying_the_tag(self):
        rows = set(self.policy_rows(AuthorizerMapping(self.MAPPING, SECTION)))

        assert {resource for subject, _, resource in rows if subject == "user:dave"} == {"agent:support-triage", "agent:billing"}
        assert not any(resource.startswith("tag:") for _, _, resource in rows)


class TestTheToolContract(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        return TableAuthorizer(self.policy_rows(), mapping={"tool": {}}, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))


class TestTheToolContractInAnEnginesOwnNames(EngineToolContract):
    @pytest.fixture
    def authorizer(self):
        rows = self.policy_rows(AuthorizerMapping(REMAPPED_WITH_TOOLS, SECTION))
        return TableAuthorizer(rows, mapping=REMAPPED_WITH_TOOLS, system_tiers=self.system_tiers, tags=_tags(self.DESCRIPTORS))

    def test_the_tool_rules_were_loaded_in_the_engines_names(self):
        rows = set(self.policy_rows(AuthorizerMapping(REMAPPED_WITH_TOOLS, SECTION)))

        assert ("position:approver", "invoke", "capability:billing.payments.refund") in rows
        assert ("team:finance", "invoke", "capability:billing.lookup_invoice") in rows


class TestLevels:
    @pytest.mark.asyncio
    async def test_the_highest_level_with_a_yes_wins(self):
        rows = [("user:alice", "read", "agent:faq"), ("group:support", "admin", "agent:faq"), ("role:operator", "write", "agent:faq")]

        assert await TableAuthorizer(rows).agent_level(ALICE, "faq") == ADMIN

    @pytest.mark.asyncio
    async def test_a_level_is_held_without_the_engine_answering_the_levels_below_it(self):
        # Whether write implies read is the engine's model; the highest yes is the level either way.
        assert await TableAuthorizer([("group:support", "write", "agent:faq")]).agent_level(ALICE, "faq") == WRITE

    @pytest.mark.asyncio
    async def test_no_yes_is_no_level(self):
        rows = [("group:support", "write", "agent:billing"), ("group:cx", "write", "agent:faq")]

        assert await TableAuthorizer(rows).agent_level(ALICE, "faq") is None

    @pytest.mark.asyncio
    async def test_a_level_is_one_batch_over_every_level_and_over_the_agent_and_its_tags(self):
        authorizer = TableAuthorizer(tags=_tags([AgentDescriptor(id="billing", name="billing", tags=["support", "finance"])]))

        await authorizer.agent_level(ALICE, "billing")

        assert len(authorizer.batches) == 1
        assert authorizer.asked() == [
            (action, resource) for action in ("admin", "write", "read") for resource in ("agent:billing", "tag:support", "tag:finance")
        ]

    @pytest.mark.asyncio
    async def test_a_question_carries_the_principal_and_its_subjects_in_the_engines_names(self):
        authorizer = TableAuthorizer(mapping=REMAPPED)

        await authorizer.agent_level(ALICE, "faq")

        [batch] = authorizer.batches
        assert all(question.principal is ALICE for question in batch)
        assert all(question.subjects == AuthorizerMapping(REMAPPED, SECTION).subjects(ALICE) for question in batch)
        assert Subject(kind="group", value="team:support") in batch[0].subjects

    @pytest.mark.asyncio
    async def test_a_tag_the_agent_carries_grants_the_agent(self):
        descriptors = [AgentDescriptor(id="billing", name="billing", tags=["support"]), AgentDescriptor(id="faq", name="faq")]
        authorizer = TableAuthorizer([("group:support", "write", "tag:support")], tags=_tags(descriptors))

        assert await authorizer.agent_level(ALICE, "billing") == WRITE
        assert await authorizer.agent_level(ALICE, "faq") is None

    @pytest.mark.asyncio
    async def test_a_null_level_is_never_asked_and_never_answered(self):
        authorizer = TableAuthorizer([("user:alice", "read", "agent:faq")], mapping={"levels": {"read": None}})

        assert await authorizer.agent_level(ALICE, "faq") is None
        assert {action for action, _ in authorizer.asked()} == {"admin", "write"}

    @pytest.mark.asyncio
    async def test_tags_are_neither_read_nor_asked_about_when_the_mapping_leaves_them_out(self):
        authorizer = TableAuthorizer([("user:alice", "read", "agent:faq")], mapping={"resource": {"tag": None}}, tags=AgentTags(_never_read))

        assert await authorizer.agent_level(ALICE, "faq") == READ
        assert await authorizer.visible_agents(ALICE, ["faq", "billing"]) == ["faq"]
        assert {resource for _, resource in authorizer.asked()} == {"agent:faq", "agent:billing"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", ["yes", 1, {"decision": False}, None], ids=["text", "number", "an-engines-response", "nothing"])
    async def test_an_answer_that_is_not_true_is_a_no(self, answer):
        # An engine's response object is truthy whatever it says: only True approves.
        class _Loose(TableAuthorizer):
            async def _allowed(self, question):
                return answer

        assert await _Loose().agent_level(ALICE, "faq") is None


class TestListing:
    DESCRIPTORS = [
        AgentDescriptor(id="faq", name="faq", tags=["frontline"]),
        AgentDescriptor(id="triage", name="triage", tags=["frontline", "support"]),
        AgentDescriptor(id="billing", name="billing", tags=["support"]),
    ]

    @pytest.mark.asyncio
    async def test_a_listing_is_one_batch_and_one_read_of_the_tags(self):
        reads = []

        def descriptors():
            reads.append(1)
            return list(self.DESCRIPTORS)

        authorizer = TableAuthorizer([("group:support", "read", "tag:support")], tags=AgentTags(descriptors))

        assert await authorizer.visible_agents(ALICE, ["faq", "triage", "billing"]) == ["triage", "billing"]
        assert len(authorizer.batches) == 1
        assert len(reads) == 1

    @pytest.mark.asyncio
    async def test_a_question_two_candidates_share_is_asked_once(self):
        authorizer = TableAuthorizer(tags=_tags(self.DESCRIPTORS))

        await authorizer.visible_agents(ALICE, ["faq", "triage", "billing"])

        asked = authorizer.asked()
        assert len(asked) == len(set(asked))
        assert {resource for _, resource in asked} == {"agent:faq", "agent:triage", "agent:billing", "tag:frontline", "tag:support"}
        assert len(asked) == 5 * 3

    @pytest.mark.asyncio
    async def test_the_candidates_keep_their_order_and_their_repeats(self):
        rows = [("user:alice", "read", "agent:faq"), ("user:alice", "admin", "agent:billing")]
        authorizer = TableAuthorizer(rows, tags=_tags(self.DESCRIPTORS))

        assert await authorizer.visible_agents(ALICE, ["billing", "triage", "faq", "billing"]) == ["billing", "faq", "billing"]

    @pytest.mark.asyncio
    async def test_no_candidates_asks_nothing(self):
        authorizer = TableAuthorizer(tags=AgentTags(_never_read))

        assert await authorizer.visible_agents(ALICE, []) == []
        assert authorizer.batches == []


class TestToolsDecidedByOAK:
    """Without `mapping.tool` an engine answers levels only; the tool policy is Open Agent Kernel's."""

    TOOLS = [{"agent": "billing", "tiers": {"refund": "admin"}, "deny": ["purge"]}]

    @pytest.mark.asyncio
    async def test_a_tool_is_decided_by_its_tier_against_the_level_the_engine_answers(self):
        authorizer = TableAuthorizer([("group:support", "write", "agent:billing")], tools=self.TOOLS)

        assert await authorizer.check_tool(ALICE, "billing", "lookup_invoice") == Decision(allowed=True)
        assert await authorizer.check_tool(ALICE, "billing", "refund") == Decision(
            allowed=False, reason="Tool 'refund' requires level admin; the current principal has write"
        )
        assert await authorizer.filter_tools(ALICE, "billing", ["refund", "lookup_invoice", "purge"]) == ["lookup_invoice"]

    @pytest.mark.asyncio
    async def test_the_engine_is_never_asked_about_a_tool(self):
        authorizer = TableAuthorizer([("group:support", "write", "agent:billing")], tools=self.TOOLS)

        await authorizer.check_tool(ALICE, "billing", "lookup_invoice")
        await authorizer.filter_tools(ALICE, "billing", ["refund", "lookup_invoice"])

        assert {resource for _, resource in authorizer.asked()} == {"agent:billing"}


class TestToolsDecidedByTheEngine:
    ROWS = [
        ("group:support", "write", "agent:billing"),
        ("group:support", "call", "tool:billing/lookup_invoice"),
        ("role:operator", "call", "tool:billing/payments.refund"),
        ("user:erin", "call", "tool:billing/lookup_invoice"),
        ("user:alice", "call", "tool:billing/schedule_delete"),
    ]
    MAPPING = {"tool": {"names": {"refund": "payments.refund"}}}

    @staticmethod
    def _system_tiers(agent_id):
        return {"schedule_create": WRITE, "schedule_delete": ADMIN} if agent_id == "billing" else {}

    def _authorizer(self, **kwargs):
        return TableAuthorizer(self.ROWS, mapping=self.MAPPING, system_tiers=self._system_tiers, **kwargs)

    @pytest.mark.asyncio
    async def test_a_tool_the_engine_allows_is_allowed(self):
        assert await self._authorizer().check_tool(ALICE, "billing", "lookup_invoice") == Decision(allowed=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("overridden", ["check_tool", "filter_tools"])
    async def test_a_rule_a_subclass_adds_in_a_single_tool_method_reaches_the_run_and_the_listing(self, overridden):
        # An engine the application subclasses to switch one tool off, in the method the contract answers in. The
        # engine allows the tool, so only the subclass's rule can refuse it, in the run's filter as in a listing.
        class SwitchedOff(TableAuthorizer):
            if overridden == "check_tool":

                async def check_tool(self, principal, agent_id, tool):
                    if tool == "lookup_invoice":
                        return Decision(allowed=False, reason="Tool 'lookup_invoice' is switched off")
                    return await super().check_tool(principal, agent_id, tool)

            else:

                async def filter_tools(self, principal, agent_id, tools):
                    return [tool for tool in await super().filter_tools(principal, agent_id, tools) if tool != "lookup_invoice"]

        authorizer = SwitchedOff(self.ROWS, mapping=self.MAPPING, system_tiers=self._system_tiers)

        decisions = await authorizer.check_tools(ALICE, "billing", ["lookup_invoice", "refund"], WRITE)

        assert (decisions["lookup_invoice"].allowed, decisions["refund"].allowed) == (False, True)
        assert await authorizer.filter_tools(ALICE, "billing", ["lookup_invoice", "refund"]) == ["refund"]

    @pytest.mark.asyncio
    async def test_a_refusal_names_the_tool_and_the_engine(self):
        assert await self._authorizer().check_tool(ALICE, "billing", "export_ledger") == Decision(
            allowed=False, reason="Tool 'export_ledger' is refused by the table policy"
        )

    @pytest.mark.asyncio
    async def test_a_tool_is_asked_about_under_the_name_the_engine_knows_it_by(self):
        authorizer = self._authorizer()

        assert (await authorizer.check_tool(ALICE, "billing", "refund")).allowed
        assert authorizer.asked()[-1] == ("call", "tool:billing/payments.refund")

    @pytest.mark.asyncio
    async def test_check_tool_asks_the_level_once_and_then_the_one_tool(self):
        authorizer = self._authorizer()

        await authorizer.check_tool(ALICE, "billing", "lookup_invoice")

        levels, tool = authorizer.batches
        assert {question.resource for question in levels} == {"agent:billing"}
        assert [(question.action, question.resource) for question in tool] == [("call", "tool:billing/lookup_invoice")]
        assert tool[0].principal is ALICE and tool[0].subjects == levels[0].subjects

    @pytest.mark.asyncio
    async def test_no_level_on_the_agent_is_refused_without_the_tool_being_asked_about(self):
        authorizer = self._authorizer()

        # The engine holds a rule that would let erin call the tool; she holds no level on the agent.
        assert await authorizer.check_tool(ERIN, "billing", "lookup_invoice") == Decision(
            allowed=False, reason="Tool 'lookup_invoice' requires a level on agent 'billing'; the current principal has none"
        )
        assert not any(resource.startswith("tool:") for _, resource in authorizer.asked())

    @pytest.mark.asyncio
    async def test_a_system_tool_is_decided_by_its_declared_tier_and_never_asked_about(self):
        authorizer = self._authorizer()

        # Write reaches a write tool the engine holds no rule for, and not an admin tool it holds one for.
        assert await authorizer.check_tool(ALICE, "billing", "schedule_create") == Decision(allowed=True)
        assert await authorizer.check_tool(ALICE, "billing", "schedule_delete") == Decision(
            allowed=False, reason="Tool 'schedule_delete' requires level admin; the current principal has write"
        )
        assert not any(resource.startswith("tool:") for _, resource in authorizer.asked())

    @pytest.mark.asyncio
    async def test_filter_tools_asks_the_level_once_and_the_remaining_tools_in_one_batch(self):
        authorizer = self._authorizer()
        tools = ["refund", "schedule_delete", "export_ledger", "schedule_create", "lookup_invoice"]

        assert await authorizer.filter_tools(ALICE, "billing", tools) == ["refund", "schedule_create", "lookup_invoice"]

        levels, asked = authorizer.batches
        assert {question.resource for question in levels} == {"agent:billing"}
        assert [question.resource for question in asked] == [
            "tool:billing/payments.refund",
            "tool:billing/export_ledger",
            "tool:billing/lookup_invoice",
        ]

    @pytest.mark.asyncio
    async def test_filter_tools_with_no_level_asks_about_no_tool(self):
        authorizer = self._authorizer()

        assert await authorizer.filter_tools(ERIN, "billing", ["lookup_invoice", "schedule_create"]) == []
        assert len(authorizer.batches) == 1

    @pytest.mark.asyncio
    async def test_filter_tools_of_only_system_tools_asks_the_level_alone(self):
        authorizer = self._authorizer()

        assert await authorizer.filter_tools(ALICE, "billing", ["schedule_delete", "schedule_create"]) == ["schedule_create"]
        assert len(authorizer.batches) == 1

    @pytest.mark.asyncio
    async def test_filter_tools_of_nothing_asks_nothing(self):
        authorizer = self._authorizer()

        assert await authorizer.filter_tools(ALICE, "billing", []) == []
        assert authorizer.batches == []

    TOOLS = ["refund", "schedule_delete", "export_ledger", "schedule_create", "lookup_invoice"]
    DECISIONS = {
        "refund": Decision(allowed=True),
        "schedule_delete": Decision(allowed=False, reason="Tool 'schedule_delete' requires level admin; the current principal has write"),
        "export_ledger": Decision(allowed=False, reason="Tool 'export_ledger' is refused by the table policy"),
        "schedule_create": Decision(allowed=True),
        "lookup_invoice": Decision(allowed=True),
    }

    @pytest.mark.asyncio
    async def test_check_tools_asks_the_level_once_and_the_remaining_tools_in_one_batch(self):
        authorizer = self._authorizer()

        assert await authorizer.check_tools(ALICE, "billing", self.TOOLS) == self.DECISIONS

        levels, asked = authorizer.batches
        assert {question.resource for question in levels} == {"agent:billing"}
        assert [question.resource for question in asked] == [
            "tool:billing/payments.refund",
            "tool:billing/export_ledger",
            "tool:billing/lookup_invoice",
        ]

    @pytest.mark.asyncio
    async def test_check_tools_handed_the_level_asks_about_the_tools_alone(self):
        # What a run costs an engine that decides tools: the level it was admitted at, and this one batch.
        authorizer = self._authorizer()

        assert await authorizer.check_tools(ALICE, "billing", self.TOOLS, WRITE) == self.DECISIONS

        [asked] = authorizer.batches
        assert all(question.resource.startswith("tool:") for question in asked)

    @pytest.mark.asyncio
    async def test_check_tools_of_only_system_tools_handed_the_level_asks_nothing(self):
        authorizer = self._authorizer()

        decisions = await authorizer.check_tools(ALICE, "billing", ["schedule_delete", "schedule_create"], WRITE)

        assert {tool: decision.allowed for tool, decision in decisions.items()} == {"schedule_delete": False, "schedule_create": True}
        assert authorizer.batches == []

    @pytest.mark.asyncio
    async def test_check_tools_with_no_level_refuses_every_tool_and_asks_about_none(self):
        authorizer = self._authorizer()

        assert await authorizer.check_tools(ERIN, "billing", ["lookup_invoice", "schedule_create"]) == {
            "lookup_invoice": Decision(
                allowed=False, reason="Tool 'lookup_invoice' requires a level on agent 'billing'; the current principal has none"
            ),
            "schedule_create": Decision(
                allowed=False, reason="Tool 'schedule_create' requires a level on agent 'billing'; the current principal has none"
            ),
        }
        assert len(authorizer.batches) == 1

    @pytest.mark.asyncio
    async def test_check_tools_of_nothing_asks_nothing(self):
        authorizer = self._authorizer()

        assert await authorizer.check_tools(ALICE, "billing", []) == {}
        assert authorizer.batches == []


class _Agent:
    """The two things `validate` reads of an agent."""

    def __init__(self, agent_id, tools):
        self.descriptor = AgentDescriptor(id=agent_id, name=agent_id, tools=list(tools))
        self._tools = tools

    def get_tool_names(self):
        return list(self._tools)


class TestValidate:
    DESCRIPTORS = [
        AgentDescriptor(id="billing", name="billing", tools=["refund", "lookup_invoice"]),
        AgentDescriptor(id="faq", name="faq", tools=["search"]),
    ]

    def test_a_renamed_tool_no_registered_agent_has_is_a_finding(self):
        authorizer = TableAuthorizer(mapping={"tool": {"names": {"refund": "payments.refund", "purge": "admin.purge", "search": "kb.search"}}})

        assert authorizer.validate([], self.DESCRIPTORS) == [
            "authorization.table.mapping.tool.names names tool 'purge', which no registered agent has: "
            "it renames nothing unless another process hosts the tool"
        ]

    def test_the_finding_waits_for_every_agent_to_have_registered(self):
        authorizer = TableAuthorizer(mapping={"tool": {"names": {"purge": "admin.purge"}}})

        assert authorizer.validate([], None) == []

    def test_descriptors_handed_over_as_a_one_shot_iterable_are_read_once(self):
        authorizer = TableAuthorizer(mapping={"tool": {"names": {"refund": "payments.refund", "purge": "admin.purge"}}})

        assert len(authorizer.validate([], iter(self.DESCRIPTORS))) == 1

    def test_without_a_tool_mapping_there_is_nothing_to_find(self):
        assert TableAuthorizer().validate([], self.DESCRIPTORS) == []

    def test_the_tool_policy_is_still_checked_against_the_agents_hosted_here(self):
        authorizer = TableAuthorizer(tools=[{"agent": "billing", "deny": ["purge"]}])

        with pytest.raises(AKConfigError, match=r"authorization\.table\.tools\[0\] names tools agent 'billing' does not have: deny \['purge'\]"):
            authorizer.validate([_Agent("billing", ["refund"])], self.DESCRIPTORS)


class _Down(TableAuthorizer):
    """An engine that is unreachable, whose failure spells out what must not travel."""

    async def _allowed(self, question):
        raise ConnectionError("https://pdp.acme.test/check?token=s3cret refused the connection")


class TestAnEngineThatCannotAnswer:
    ENTRY_POINTS = {
        "agent_level": lambda authorizer: authorizer.agent_level(ALICE, "billing"),
        "visible_agents": lambda authorizer: authorizer.visible_agents(ALICE, ["billing"]),
        "check_tool": lambda authorizer: authorizer.check_tool(ALICE, "billing", "refund"),
        "filter_tools": lambda authorizer: authorizer.filter_tools(ALICE, "billing", ["refund"]),
    }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("entry", sorted(ENTRY_POINTS))
    async def test_a_failure_is_an_authorizer_error_naming_the_engine_and_the_kind_of_failure(self, entry):
        with pytest.raises(AuthorizerError) as failed:
            await self.ENTRY_POINTS[entry](_Down(mapping={"tool": {}}))

        assert str(failed.value) == "table could not answer: ConnectionError"

    @pytest.mark.asyncio
    async def test_the_engines_own_failure_does_not_travel_with_it(self):
        with pytest.raises(AuthorizerError) as failed:
            await _Down().agent_level(ALICE, "billing")

        # Not as the cause and not as the context: its text may hold a token or a policy.
        assert failed.value.__cause__ is None
        assert failed.value.__context__ is None

    @pytest.mark.asyncio
    async def test_a_failure_while_asking_about_a_tool_approves_nothing(self):
        class _DownForTools(TableAuthorizer):
            async def _allowed(self, question):
                if question.resource.startswith("tool:"):
                    raise TimeoutError("the decision point did not answer in 5s")
                return await super()._allowed(question)

        authorizer = _DownForTools([("group:support", "write", "agent:billing")], mapping={"tool": {}})

        with pytest.raises(AuthorizerError, match="table could not answer: TimeoutError"):
            await authorizer.check_tool(ALICE, "billing", "refund")
        with pytest.raises(AuthorizerError, match="table could not answer: TimeoutError"):
            await authorizer.filter_tools(ALICE, "billing", ["refund"])

    @pytest.mark.asyncio
    async def test_an_authorizer_error_of_the_engines_own_is_raised_as_it_is(self):
        mine = AuthorizerError("table could not answer: 120 contextual tuples, the engine takes 100")

        class _Refusing(TableAuthorizer):
            async def _allowed(self, question):
                raise mine

        with pytest.raises(AuthorizerError) as failed:
            await _Refusing().agent_level(ALICE, "billing")

        assert failed.value is mine

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answers", [[], [True], [True] * 4], ids=["none", "too-few", "too-many"])
    async def test_a_batch_answered_with_the_wrong_number_of_answers_decides_nothing(self, answers):
        class _Miscounting(TableAuthorizer):
            async def _allowed_many(self, questions):
                return answers

        with pytest.raises(AuthorizerError, match=rf"table could not answer: {len(answers)} answers to 3 questions"):
            await _Miscounting().agent_level(ALICE, "billing")


class TestConstruction:
    def test_an_engine_names_the_model_its_mapping_is_read_as(self):
        # An engine that cannot take one of OAK's default names: no mapping at all must still give its own.
        class _Subjects(_SubjectMappingConfig):
            everyone: str | None = None

        class _Mapping(_AuthorizerMappingConfig):
            subject: _Subjects = Field(default_factory=_Subjects)

        class _NoEveryone(TableAuthorizer):
            MAPPING_MODEL = _Mapping

        assert [subject.kind for subject in _NoEveryone()._mapping.subjects(ERIN)] == ["authenticated", "user", "provider"]
        assert [subject.kind for subject in _NoEveryone(mapping={"subject": {"provider": None}})._mapping.subjects(ERIN)] == ["authenticated", "user"]
        assert [subject.kind for subject in TableAuthorizer()._mapping.subjects(ERIN)] == ["everyone", "authenticated", "user", "provider"]

    def test_tools_beside_a_tool_mapping_are_refused(self):
        with pytest.raises(AKConfigError, match=r"authorization\.table\.tools and authorization\.table\.mapping\.tool both decide tools; keep one"):
            TableAuthorizer(mapping={"tool": {}}, tools=[{"agent": "billing", "deny": ["purge"]}])

    def test_a_mapping_that_cannot_be_used_is_refused_under_the_section(self):
        with pytest.raises(AKConfigError, match=r"authorization\.table\.mapping\.resource\.agent has '\{name\}', which it does not take"):
            TableAuthorizer(mapping={"resource": {"agent": "agent:{name}"}})

    def test_a_tool_policy_that_cannot_be_used_is_refused_under_the_section(self):
        with pytest.raises(AKConfigError, match=r"authorization\.table\.tools\[0\] is not a usable tool policy"):
            TableAuthorizer(tools=[{"agent": "billing", "denied": ["purge"]}])

    def test_an_engine_states_the_name_its_errors_and_refusals_use(self):
        class _Nameless(EngineAuthorizer):
            async def _allowed(self, question):
                return False

        with pytest.raises(TypeError, match="_Nameless must set `name`"):
            _Nameless(section=SECTION)

    def test_an_engine_answers_the_one_question(self):
        class _Mute(EngineAuthorizer):
            name = "mute"

        with pytest.raises(TypeError, match="_allowed"):
            _Mute(section=SECTION)

    @pytest.mark.asyncio
    async def test_the_tiers_of_the_system_tools_are_those_of_the_agent_by_default(self, monkeypatch):
        def system_tools(agent_name=None):
            return [SystemTool(name="execute_code", description="", func=lambda: None, tier=WRITE)] if agent_name == "billing" else []

        monkeypatch.setattr("agentkernel.core.tool.SystemToolFactory.get_all", staticmethod(system_tools))

        class _Defaults(EngineAuthorizer):
            name = "defaults"

            async def _allowed(self, question):
                return (question.action, question.resource) == ("read", "agent:billing")

        authorizer = _Defaults(section=SECTION, mapping={"tool": {}, "resource": {"tag": None}})

        assert await authorizer.check_tool(ALICE, "billing", "execute_code") == Decision(
            allowed=False, reason="Tool 'execute_code' requires level write; the current principal has read"
        )


class AcmeAuthorizer(EngineAuthorizer):
    """A policy system of an application's own, plugged in by a dotted path: it is handed the whole block."""

    name = "acme"

    def __init__(self, block):
        settings = block.model_extra or {}
        super().__init__(section="authorization", mapping=settings.get("mapping"), tools=settings.get("tools", []))
        self._rows = {tuple(row) for row in settings.get("rows", [])}

    async def _allowed(self, question):
        return any((subject.value, question.action, question.resource) in self._rows for subject in question.subjects)


class TestAPolicySystemOfTheApplicationsOwn:
    @staticmethod
    def _block(**settings):
        return _AuthorizationConfig.model_validate({"type": f"{__name__}.AcmeAuthorizer", **settings})

    @pytest.mark.asyncio
    async def test_the_factory_builds_it_from_the_block_and_it_reads_its_mapping_there(self):
        block = self._block(
            mapping={"subject": {"group": "team:{name}"}, "resource": {"agent": "assistant:{id}", "tag": None}, "levels": {"write": "editor"}},
            rows=[["team:support", "editor", "assistant:billing"]],
        )

        authorizer = AuthorizerFactory.create(block)

        assert isinstance(authorizer, AcmeAuthorizer)
        assert await authorizer.agent_level(ALICE, "billing") == WRITE
        assert await authorizer.agent_level(ERIN, "billing") is None

    @pytest.mark.asyncio
    async def test_with_no_mapping_it_is_asked_in_oaks_names(self):
        authorizer = AuthorizerFactory.create(self._block(rows=[["role:operator", "admin", "agent:billing"]]))

        with Runtime(InMemorySessionStore(), registry=InMemoryAgentRegistry()):
            assert await authorizer.agent_level(ALICE, "billing") == ADMIN

    @pytest.mark.asyncio
    async def test_its_tags_are_those_of_the_current_runtimes_registry(self):
        registry = InMemoryAgentRegistry()
        descriptor = AgentDescriptor(id="billing", name="billing", tags=["finance"])
        agent = ContractAgent(descriptor.id)
        agent._set_descriptor(descriptor)
        registry.register(descriptor, agent)
        authorizer = AuthorizerFactory.create(self._block(rows=[["group:support", "read", "tag:finance"]]))

        with Runtime(InMemorySessionStore(), registry=registry):
            assert await authorizer.agent_level(ALICE, "billing") == READ

    @pytest.mark.asyncio
    async def test_its_tool_policy_is_the_tools_of_the_block(self):
        block = self._block(
            mapping={"resource": {"tag": None}},
            tools=[{"agent": "billing", "tiers": {"refund": "admin"}, "deny": ["purge"]}],
            rows=[["group:support", "write", "agent:billing"]],
        )
        authorizer = AuthorizerFactory.create(block)

        assert (await authorizer.check_tool(ALICE, "billing", "purge")).reason == "Tool 'purge' is denied for agent 'billing'"
        assert (
            await authorizer.check_tool(ALICE, "billing", "refund")
        ).reason == "Tool 'refund' requires level admin; the current principal has write"

    @pytest.mark.asyncio
    async def test_it_hands_its_tools_to_its_policy_with_a_tool_mapping(self):
        block = self._block(
            mapping={"resource": {"tag": None}, "tool": {"resource": "capability:{tool}", "action": "invoke"}},
            rows=[["group:support", "write", "agent:billing"], ["group:support", "invoke", "capability:lookup_invoice"]],
        )
        authorizer = AuthorizerFactory.create(block)

        assert await authorizer.filter_tools(ALICE, "billing", ["refund", "lookup_invoice"]) == ["lookup_invoice"]
        assert (await authorizer.check_tool(ALICE, "billing", "refund")).reason == "Tool 'refund' is refused by the acme policy"

    @pytest.mark.parametrize(
        ("settings", "message"),
        [
            ({"mapping": {"resource": {"agent": ""}}}, r"^authorization\.mapping\.resource\.agent is empty"),
            (
                {"mapping": {"tool": {}}, "tools": [{"agent": "billing"}]},
                r"^authorization\.tools and authorization\.mapping\.tool both decide tools; keep one",
            ),
            ({"tools": [{"agent": "billing", "tier": {}}]}, r"^authorization\.tools\[0\] is not a usable tool policy"),
        ],
        ids=["mapping", "two-deciders", "tool-policy"],
    )
    def test_what_it_cannot_use_is_named_under_the_authorization_block(self, settings, message):
        with pytest.raises(AKConfigError, match=message):
            AuthorizerFactory.create(self._block(**settings))


class TestExports:
    def test_the_identity_package_exports_the_engine_names(self):
        import agentkernel.identity as identity

        assert identity.EngineAuthorizer is EngineAuthorizer
        assert identity.EngineQuestion is EngineQuestion
        assert identity.AuthorizerMapping is AuthorizerMapping
        assert identity.Subject is Subject
        assert identity.AuthorizerError is AuthorizerError
        assert "EngineToolContract" not in identity.__all__
