"""TieredAuthorizer: Open Agent Kernel's tool policy applied to the level a subclass answers (#603, spec 10.2).

Every built-in authorizer decides tools the same way: a tool is offered when it is not denied, is in the agent's
allow-list when there is one, and its tier is at or below the level the principal holds on the agent. A tool's
tier is the policy's ``tiers`` entry, else the tier the tool declares when it is one of Open Agent Kernel's own,
else ``read``. An engine cannot express those defaults (a relationship store denies an object it holds nothing
about), so it answers only the level, and this class applies the policy to it.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from ...core.config import _ToolPolicyConfig
from ...core.model import AccessLevel, AgentDescriptor, Principal
from ...core.tool import SystemToolFactory
from ...core.util.factory import AKConfigError
from .base import Authorizer, Decision

if TYPE_CHECKING:
    from ...core.base import Agent


class PolicyTable:
    """What the tables of a policy share: turning one entry into its configuration model."""

    @staticmethod
    def _entry[M: BaseModel](entry: Any, model: type[M], where: str, what: str) -> M:
        """Return ``entry`` as ``model``: as it is when the configuration already built it, validated otherwise.

        :param entry: A configuration model, or the mapping one is built from.
        :param model: The configuration model of the table's entries.
        :param where: The setting the entry was read from, for the error.
        :param what: What the entry is, for the error.
        :raises AKConfigError: If the entry does not validate.
        """
        if isinstance(entry, model):
            return entry
        try:
            return model.model_validate(entry)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(str(part) for part in error['loc']) or 'the entry'}: {error['msg']}" for error in e.errors())
            raise AKConfigError(f"{where} is not a usable {what} ({problems})") from e


class ToolPolicyTable(PolicyTable):
    """The tool policies of an authorizer's section, one per agent."""

    def __init__(self, policies: Iterable[Any], section: str):
        """
        :param policies: The policies, each a ``_ToolPolicyConfig`` or the mapping one is built from.
        :param section: The configuration section they were read from (``authorization.static``), for errors.
        :raises AKConfigError: Naming the policy by its index, for an entry that does not validate or a
            second policy for an agent: which allow-list would then apply is not something to guess at.
        """
        self._by_agent: dict[str, _ToolPolicyConfig] = {}
        self._where: dict[str, str] = {}
        for index, entry in enumerate(policies):
            where = f"{section}.tools[{index}]"
            policy = self._entry(entry, _ToolPolicyConfig, where, "tool policy")
            if policy.agent in self._by_agent:
                raise AKConfigError(f"{where} is a second tool policy for agent '{policy.agent}'; merge it into the first")
            self._by_agent[policy.agent] = policy
            self._where[policy.agent] = where

    def for_agent(self, agent_id: str) -> _ToolPolicyConfig | None:
        """Return the policy of an agent, or None when the configuration states none for it."""
        return self._by_agent.get(agent_id)

    def where(self, agent_id: str) -> str:
        """Return the setting an agent's policy was read from, for an error that names it."""
        return self._where[agent_id]


class TieredAuthorizer(Authorizer):
    """An authorizer whose tool decisions are the tool policy applied to the level its subclass answers.

    A subclass implements ``agent_level`` and may override ``visible_agents`` and extend ``validate``;
    ``check_tool``, ``filter_tools``, ``check_tools`` and the tool half of ``validate`` are this class's.

    The tools of a run are decided by ``check_tools``, a listing's by ``filter_tools``, and here both come
    from one decision over the whole list. A subclass that changes a tool decision overrides ``check_tools``
    to keep that. One that overrides ``check_tool`` or ``filter_tools`` instead is still enforced
    everywhere: the list is then decided tool by tool through its methods, at a level question per tool.
    """

    def __init__(
        self,
        tools: Iterable[Any],
        *,
        section: str,
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
    ):
        """
        :param tools: The ``tools`` entries of the authorizer's section, as configuration models or mappings.
        :param section: The section they were read from (``authorization.static``), named in errors.
        :param system_tiers: Returns, for an agent id, the tier each of Open Agent Kernel's own tools on that
            agent declares, by tool name. Omitted, no tool declares a tier.
        :raises AKConfigError: If a tool policy cannot be used.
        """
        self._policies = ToolPolicyTable(tools, section)
        self._system_tiers = system_tiers

    @staticmethod
    def _system_tool_tiers(agent_id: str) -> dict[str, AccessLevel]:
        """The tier each system tool attached to an agent declares, by tool name.

        Asked of the same factory an agent's tools are attached from, so it answers for an agent this
        process does not host as well, as long as both processes read the same configuration.
        """
        return {tool.name: tool.tier for tool in SystemToolFactory.get_all(agent_id)}

    def validate(self, agents: Iterable["Agent"], descriptors: Iterable[AgentDescriptor] | None = None) -> list[str]:
        """Refuse a tool policy that names a tool its hosted agent does not have.

        A misspelt ``deny`` would deny nothing and a misspelt ``tiers`` entry would leave the tool at ``read``.
        A policy for an agent that is not among ``agents`` is left alone, since the process that hosts the agent
        is the one that can check it. A subclass extends this with findings of its own.

        :param agents: The hosted agents to check the tool policies against.
        :param descriptors: Every descriptor the registry knows; unused here.
        :return: No findings.
        :raises AKConfigError: Naming the tool policy, for an entry naming a tool its agent does not have.
        """
        for agent in agents:
            self._check_tool_policy(agent)
        return []

    def _check_tool_policy(self, agent: "Agent") -> None:
        """Refuse the tool policy of a hosted agent when it names a tool the agent does not report."""
        agent_id = agent.descriptor.id
        policy = self._policies.for_agent(agent_id)
        if policy is None:
            return
        has = set(agent.get_tool_names())
        named = {"allow": policy.allow or [], "deny": policy.deny, "tiers": policy.tiers}
        problems = [f"{setting} {unknown}" for setting, entries in named.items() if (unknown := sorted(set(entries) - has))]
        if problems:
            raise AKConfigError(
                f"{self._policies.where(agent_id)} names tools agent '{agent_id}' does not have: {'; '.join(problems)}. "
                f"The agent has {sorted(has)}"
            )

    async def check_tool(self, principal: Principal, agent_id: str, tool: str) -> Decision:
        policy = self._policies.for_agent(agent_id)
        refusal = self._policy_refusal(policy, agent_id, tool)
        if refusal is not None:
            # Decided without the level: a denied tool is not something a higher level would unlock.
            return refusal
        level = await self.agent_level(principal, agent_id)
        return self._tier_decision(tool, self._tier(policy, tool, lambda: self._declared_tiers(agent_id)), level)

    async def filter_tools(self, principal: Principal, agent_id: str, tools: list[str]) -> list[str]:
        if not self._decides_lists():
            # A subclass answers tool by tool: the list is the walk over its `check_tool`.
            return await Authorizer.filter_tools(self, principal, agent_id, tools)
        decisions = await self.check_tools(principal, agent_id, tools)
        return [tool for tool in tools if decisions[tool].allowed]

    async def check_tools(self, principal: Principal, agent_id: str, tools: list[str], level: AccessLevel | None = None) -> dict[str, Decision]:
        if not self._decides_lists():
            # A subclass changed a single-tool method: its list form, then its reason for each tool left out.
            return await Authorizer.check_tools(self, principal, agent_id, tools, level)
        return await self._decided_by_the_policy(principal, agent_id, tools, level)

    @classmethod
    def _decides_lists(cls) -> bool:
        """Say whether ``check_tools`` may decide a list of tools in one go for this class.

        It may not once a subclass has overridden ``check_tool`` or ``filter_tools`` below the class whose
        ``check_tools`` is in use: a list decided in one go never calls them, so a rule added there (a tool
        switched off, say) would hold in a listing and not in a run. The base class's composition, which is
        built on the two, is used then.
        """
        defined = {
            name: next(depth for depth, owner in enumerate(cls.__mro__) if name in vars(owner))
            for name in ("check_tools", "check_tool", "filter_tools")
        }
        return defined["check_tools"] <= min(defined["check_tool"], defined["filter_tools"])

    async def _decided_by_the_policy(self, principal: Principal, agent_id: str, tools: list[str], level: AccessLevel | None) -> dict[str, Decision]:
        """Decide a list from the tool policy and one level: what ``check_tools`` answers when no subclass decides tool by tool."""
        if not tools:
            return {}
        policy = self._policies.for_agent(agent_id)
        # One level, the caller's when it holds it, and one read of the declared tiers for the whole list.
        if level is None:
            level = await self.agent_level(principal, agent_id)
        declared = self._declared_tiers(agent_id)
        decisions: dict[str, Decision] = {}
        for tool in dict.fromkeys(tools):
            refusal = self._policy_refusal(policy, agent_id, tool)
            decisions[tool] = refusal if refusal is not None else self._tier_decision(tool, self._tier(policy, tool, lambda: declared), level)
        return decisions

    def _declared_tiers(self, agent_id: str) -> Mapping[str, AccessLevel]:
        """The tiers the system tools of an agent declare; empty when the authorizer was given no lookup."""
        return self._system_tiers(agent_id) if self._system_tiers is not None else {}

    @staticmethod
    def _tier(policy: _ToolPolicyConfig | None, tool: str, declared: Callable[[], Mapping[str, AccessLevel]]) -> AccessLevel:
        """The tier of a tool: the policy's entry, else the one the tool declares, else ``read``.

        :param policy: The agent's tool policy, when the configuration states one.
        :param tool: The tool's name.
        :param declared: Returns the tiers the agent's system tools declare; called only when the policy
            names no tier for the tool.
        """
        if policy is not None and tool in policy.tiers:
            return policy.tiers[tool]
        return declared().get(tool, AccessLevel.READ)

    @staticmethod
    def _policy_refusal(policy: _ToolPolicyConfig | None, agent_id: str, tool: str) -> Decision | None:
        """The refusal the agent's deny list or allow-list gives a tool, whoever asks; None when neither refuses it."""
        if policy is None:
            return None
        if tool in policy.deny:
            return Decision(allowed=False, reason=f"Tool '{tool}' is denied for agent '{agent_id}'")
        if policy.allow is not None and tool not in policy.allow:
            return Decision(allowed=False, reason=f"Tool '{tool}' is not in the allow-list of agent '{agent_id}'")
        return None

    @staticmethod
    def _tier_decision(tool: str, tier: AccessLevel, level: AccessLevel | None) -> Decision:
        """Allow a tool whose tier is at or below the level held; a principal with no level is refused every tool."""
        if level is None or level < tier:
            return Decision(allowed=False, reason=f"Tool '{tool}' requires level {tier}; the current principal has {level or 'none'}")
        return Decision(allowed=True)
