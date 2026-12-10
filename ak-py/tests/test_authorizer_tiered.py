"""The pieces every built-in authorizer shares (#603, spec 10.2).

`TieredAuthorizer` applies Open Agent Kernel's tool policy (tiers, allow, deny, and the tiers the system tools
declare) to whatever level its subclass answers, so an engine decides levels and never re-expresses tool tiers.
`SubjectMatcher.forms` lists the subject forms a principal holds, which an engine is asked about. `AgentTags`
reads an agent's tags for a `tag:` grant: the hosted agent's own descriptor first, the registry only for an agent
hosted elsewhere, once and off the event loop. `StaticAuthorizer` is built on all three; its own suite,
`test_authorizer_static.py`, is the check that moving them changed nothing.
"""

import threading

import pytest

from agentkernel.core.model import AccessLevel, AgentDescriptor, Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity.authz.base import Decision
from agentkernel.identity.authz.subjects import SubjectMatcher
from agentkernel.identity.authz.tags import AgentTags
from agentkernel.identity.authz.tiered import TieredAuthorizer

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support"])


class FixedLevels(TieredAuthorizer):
    """A subclass whose levels are a table: what an engine would answer, with no engine."""

    def __init__(self, levels, tools=(), system_tiers=None, section="authorization.engine"):
        super().__init__(tools, system_tiers=system_tiers, section=section)
        self._levels = levels
        self.asked = 0

    async def agent_level(self, principal, agent_id):
        self.asked += 1
        return self._levels.get(agent_id)


class _Agent:
    """The two things `validate` reads of an agent."""

    def __init__(self, agent_id, tools):
        self.descriptor = AgentDescriptor(id=agent_id, name=agent_id)
        self._tools = tools

    def get_tool_names(self):
        return list(self._tools)


TOOLS = [{"agent": "triage", "tiers": {"refund": "admin", "create": "write"}, "allow": ["lookup", "create", "refund", "purge"], "deny": ["purge"]}]


class TestTheToolPolicyOverASubclassLevel:
    @pytest.mark.asyncio
    async def test_a_tool_is_allowed_when_its_tier_is_at_or_below_the_level(self):
        authorizer = FixedLevels({"triage": WRITE}, TOOLS)

        assert await authorizer.check_tool(ALICE, "triage", "lookup") == Decision(allowed=True)
        assert (await authorizer.check_tool(ALICE, "triage", "create")).allowed
        assert await authorizer.check_tool(ALICE, "triage", "refund") == Decision(
            allowed=False, reason="Tool 'refund' requires level admin; the current principal has write"
        )

    @pytest.mark.asyncio
    async def test_no_level_refuses_every_tool(self):
        assert not (await FixedLevels({}, TOOLS).check_tool(ALICE, "triage", "lookup")).allowed

    @pytest.mark.asyncio
    async def test_deny_and_the_allow_list_are_decided_without_asking_for_the_level(self):
        authorizer = FixedLevels({"triage": ADMIN}, TOOLS)

        denied = await authorizer.check_tool(ALICE, "triage", "purge")
        unlisted = await authorizer.check_tool(ALICE, "triage", "export")

        assert denied.reason == "Tool 'purge' is denied for agent 'triage'"
        assert unlisted.reason == "Tool 'export' is not in the allow-list of agent 'triage'"
        assert authorizer.asked == 0

    @pytest.mark.asyncio
    async def test_a_system_tool_takes_its_declared_tier_unless_the_policy_names_one(self):
        # No allow-list here: one that left the tool out would refuse it before its tier was looked at.
        declared = {"schedule_create": WRITE, "refund": READ}
        tiers_only = [{"agent": "triage", "tiers": {"refund": "admin"}}]
        authorizer = FixedLevels({"triage": READ}, tiers_only, system_tiers=lambda agent_id: declared)

        assert await authorizer.check_tool(ALICE, "triage", "schedule_create") == Decision(
            allowed=False, reason="Tool 'schedule_create' requires level write; the current principal has read"
        )
        assert not (await authorizer.check_tool(ALICE, "triage", "refund")).allowed  # the policy's admin wins over READ
        assert (await authorizer.check_tool(ALICE, "triage", "lookup")).allowed  # neither names it: read
        assert (await authorizer.check_tool(ALICE, "other", "anything")).allowed is False  # no level on `other`

    @pytest.mark.asyncio
    async def test_filter_tools_asks_for_the_level_once_and_keeps_the_order(self):
        authorizer = FixedLevels({"triage": WRITE}, TOOLS)

        assert await authorizer.filter_tools(ALICE, "triage", ["refund", "create", "purge", "lookup"]) == ["create", "lookup"]
        assert authorizer.asked == 1
        assert await authorizer.filter_tools(ALICE, "triage", []) == []

    @pytest.mark.asyncio
    async def test_check_tools_decides_every_tool_with_its_reason_from_one_level_question(self):
        authorizer = FixedLevels({"triage": WRITE}, TOOLS)

        decisions = await authorizer.check_tools(ALICE, "triage", ["refund", "create", "purge", "export", "lookup"])

        assert decisions == {
            "refund": Decision(allowed=False, reason="Tool 'refund' requires level admin; the current principal has write"),
            "create": Decision(allowed=True),
            "purge": Decision(allowed=False, reason="Tool 'purge' is denied for agent 'triage'"),
            "export": Decision(allowed=False, reason="Tool 'export' is not in the allow-list of agent 'triage'"),
            "lookup": Decision(allowed=True),
        }
        assert list(decisions) == ["refund", "create", "purge", "export", "lookup"]
        assert authorizer.asked == 1

    @pytest.mark.asyncio
    async def test_check_tools_handed_the_level_asks_for_none(self):
        # The table would answer read: what decides is the level the caller was admitted at and hands over.
        authorizer = FixedLevels({"triage": READ}, TOOLS)

        decisions = await authorizer.check_tools(ALICE, "triage", ["refund", "create", "lookup"], WRITE)

        assert {tool: decision.allowed for tool, decision in decisions.items()} == {"refund": False, "create": True, "lookup": True}
        assert authorizer.asked == 0

    @pytest.mark.asyncio
    async def test_check_tools_with_no_level_refuses_every_tool_with_the_reason_check_tool_gives(self):
        authorizer = FixedLevels({}, TOOLS)
        tools = ["lookup", "purge"]

        assert await authorizer.check_tools(ALICE, "triage", tools) == {tool: await authorizer.check_tool(ALICE, "triage", tool) for tool in tools}
        assert (await authorizer.check_tools(ALICE, "triage", tools))[
            "lookup"
        ].reason == "Tool 'lookup' requires level read; the current principal has none"

    @pytest.mark.asyncio
    async def test_check_tools_applies_a_declared_tier_and_reads_the_declared_tiers_once(self):
        reads = []

        def declared(agent_id):
            reads.append(agent_id)
            return {"schedule_create": WRITE}

        authorizer = FixedLevels({"triage": READ}, system_tiers=declared)

        decisions = await authorizer.check_tools(ALICE, "triage", ["schedule_create", "lookup", "search"])

        assert {tool: decision.allowed for tool, decision in decisions.items()} == {"schedule_create": False, "lookup": True, "search": True}
        assert reads == ["triage"]

    @pytest.mark.asyncio
    async def test_check_tools_of_nothing_asks_nothing_and_a_tool_named_twice_is_decided_once(self):
        authorizer = FixedLevels({"triage": WRITE}, TOOLS)

        assert await authorizer.check_tools(ALICE, "triage", []) == {}
        assert authorizer.asked == 0
        assert list(await authorizer.check_tools(ALICE, "triage", ["lookup", "lookup"])) == ["lookup"]

    def test_validate_refuses_a_policy_naming_a_tool_the_hosted_agent_lacks_and_names_the_section(self):
        authorizer = FixedLevels({}, TOOLS, section="authorization.casbin")

        with pytest.raises(AKConfigError, match=r"^authorization\.casbin\.tools\[0\] names tools agent 'triage' does not have"):
            authorizer.validate([_Agent("triage", ["lookup", "create", "refund"])])

    def test_validate_finds_nothing_for_a_policy_that_fits(self):
        authorizer = FixedLevels({}, TOOLS)

        assert authorizer.validate([_Agent("triage", ["lookup", "create", "refund", "purge"]), _Agent("other", [])]) == []

    def test_a_second_policy_for_one_agent_names_the_section(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.tools\[1\] is a second tool policy for agent 'triage'"):
            FixedLevels({}, [{"agent": "triage"}, {"agent": "triage"}], section="authorization.openfga")


class _RefusingPurgeOneByOne(FixedLevels):
    """A subclass that adds a rule of its own where the contract tells an authorizer to answer: in `check_tool`."""

    async def check_tool(self, principal, agent_id, tool):
        if tool == "purge":
            return Decision(allowed=False, reason="Tool 'purge' is switched off for the audit")
        return await super().check_tool(principal, agent_id, tool)


class _DroppingPurgeFromTheList(FixedLevels):
    """A subclass that narrows the list form only."""

    async def filter_tools(self, principal, agent_id, tools):
        return [tool for tool in await super().filter_tools(principal, agent_id, tools) if tool != "purge"]


class _DecidingTheWholeList(FixedLevels):
    """A subclass that overrides the list decision itself: it is asked as it stands, and its single-tool methods are not consulted."""

    async def check_tools(self, principal, agent_id, tools, level=None):
        return {tool: Decision(allowed=True) if tool == "lookup" else Decision(allowed=False, reason="only lookup today") for tool in tools}


class TestASubclassThatChangesAToolDecision:
    """A run's tools come from `check_tools`, a listing's from `filter_tools`, and the contract has an authorizer
    answer in `check_tool`. Whichever of them a subclass overrides, the three must give one decision: a rule
    enforced in the listing and not in the run would let the run call what the catalog hides."""

    OPEN = [{"agent": "triage"}]  # no tier, no deny: at any level every tool is allowed by the policy itself

    @pytest.mark.asyncio
    @pytest.mark.parametrize("subclass", [_RefusingPurgeOneByOne, _DroppingPurgeFromTheList], ids=["check_tool", "filter_tools"])
    async def test_a_rule_added_in_a_single_tool_method_reaches_the_run_and_the_listing(self, subclass):
        authorizer = subclass({"triage": ADMIN}, self.OPEN)

        decisions = await authorizer.check_tools(ALICE, "triage", ["lookup", "purge"], ADMIN)

        assert (decisions["lookup"].allowed, decisions["purge"].allowed) == (True, False)
        assert await authorizer.filter_tools(ALICE, "triage", ["lookup", "purge"]) == ["lookup"]

    @pytest.mark.asyncio
    async def test_the_reason_of_a_rule_added_in_check_tool_is_the_one_the_run_reads(self):
        decisions = await _RefusingPurgeOneByOne({"triage": ADMIN}, self.OPEN).check_tools(ALICE, "triage", ["purge"], ADMIN)

        assert decisions["purge"] == Decision(allowed=False, reason="Tool 'purge' is switched off for the audit")

    @pytest.mark.asyncio
    async def test_a_subclass_that_overrides_the_list_decision_is_asked_as_it_stands(self):
        authorizer = _DecidingTheWholeList({"triage": ADMIN}, self.OPEN)

        assert {tool: decision.allowed for tool, decision in (await authorizer.check_tools(ALICE, "triage", ["lookup", "purge"])).items()} == {
            "lookup": True,
            "purge": False,
        }
        assert await authorizer.filter_tools(ALICE, "triage", ["lookup", "purge"]) == ["lookup"]

    @pytest.mark.asyncio
    async def test_a_subclass_that_overrides_nothing_still_decides_a_list_from_one_level_question(self):
        authorizer = FixedLevels({"triage": WRITE}, TOOLS)

        await authorizer.check_tools(ALICE, "triage", ["lookup", "create", "refund"])

        assert authorizer.asked == 1


class TestSubjectForms:
    PRINCIPALS = [
        Principal.anonymous(),
        ALICE,
        Principal(subject="carol", provider="static", namespace="static", roles=["admin", "auditor"]),
        Principal(subject="U1", provider="messaging:slack", namespace="T1"),
        Principal(subject="caller", provider="realtime:livekit", namespace="room"),
        Principal(subject="svc", kind="service", provider="oidc", namespace="https://idp.example"),
    ]

    @staticmethod
    def _candidates(principal):
        """Every valid form built from the principal's own values, whether or not it should name the principal."""
        provider = principal.provider
        prefixes = [f"provider:{provider[: index + 1]}" for index, char in enumerate(provider) if char == ":"]
        return {
            SubjectMatcher.EVERYONE,
            SubjectMatcher.AUTHENTICATED,
            f"user:{principal.subject}",
            f"provider:{provider}",
            *prefixes,
            *(f"group:{group}" for group in principal.groups),
            *(f"role:{role}" for role in principal.roles),
        }

    @pytest.mark.parametrize("principal", PRINCIPALS, ids=lambda p: p.provider)
    def test_the_forms_are_exactly_the_forms_that_match(self, principal):
        forms = SubjectMatcher.forms(principal)

        assert len(forms) == len(set(forms))
        assert set(forms) == {form for form in self._candidates(principal) if SubjectMatcher.matches(form, principal)}

    def test_an_edge_sender_holds_its_platform_prefix_and_no_user_form(self):
        assert SubjectMatcher.forms(Principal(subject="U1", provider="messaging:slack", namespace="T1")) == [
            "*",
            "authenticated",
            "provider:messaging:slack",
            "provider:messaging:",
        ]

    def test_the_anonymous_principal_holds_only_everyone_and_its_provider(self):
        assert SubjectMatcher.forms(Principal.anonymous()) == ["*", "provider:anonymous"]


class TestAgentTags:
    TRIAGE = AgentDescriptor(id="triage", name="triage", tags=["support"])
    BILLING = AgentDescriptor(id="billing", name="billing", tags=["finance"])

    @pytest.mark.asyncio
    async def test_a_hosted_agent_answers_from_its_own_descriptor_with_no_registry_read(self):
        reads = []
        tags = AgentTags(lambda: reads.append(1) or [], hosted_descriptor={"triage": self.TRIAGE}.get)

        assert await tags.of(["triage"]) == {"triage": ["support"]}
        assert reads == []

    @pytest.mark.asyncio
    async def test_an_agent_hosted_elsewhere_reads_the_registry_once_off_the_event_loop(self):
        threads = []

        def lookup():
            threads.append(threading.current_thread())
            return [self.BILLING, AgentDescriptor(id="triage", name="triage", tags=["stale"])]

        tags = AgentTags(lookup, hosted_descriptor={"triage": self.TRIAGE}.get)

        assert await tags.of(["triage", "billing"]) == {"triage": ["support"], "billing": ["finance"]}
        assert len(threads) == 1 and threads[0] is not threading.main_thread()

    @pytest.mark.asyncio
    async def test_without_a_hosted_lookup_every_agent_is_read_from_the_registry(self):
        tags = AgentTags(lambda: [self.TRIAGE])

        assert await tags.of(["triage", "ghost"]) == {"triage": ["support"]}
