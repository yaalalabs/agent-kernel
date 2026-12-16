"""StaticAuthorizer: grants and a per-agent tool policy, read from the ``authorization.static`` block."""

import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any, ClassVar

from ...core.config import AKConfig, _GrantConfig
from ...core.model import AccessLevel, AgentDescriptor, Principal
from ...core.util.factory import AKConfigError
from .subjects import SubjectMatcher
from .tags import AgentTags
from .tiered import PolicyTable, TieredAuthorizer

if TYPE_CHECKING:
    from ...core.base import Agent
    from ...core.config import _AuthorizationConfig

__all__ = ["GrantTable", "StaticAuthorizer", "SubjectMatcher"]


class GrantTable(PolicyTable):
    """The grants of the static policy, checked once: every entry usable, every level parsed.

    A grant applies to every (subject, agent) pair it names. An agent entry is an agent id, ``*`` for
    every agent, or ``tag:<name>`` for the agents whose descriptor carries the tag.
    """

    ANY_AGENT: ClassVar[str] = "*"
    TAG: ClassVar[str] = "tag:"

    def __init__(self, grants: Iterable[Any]):
        """
        :param grants: The grants, each a ``_GrantConfig`` or the mapping one is built from.
        :raises AKConfigError: Naming the grant by its index, for an entry that does not validate, an empty
            list of subjects or agents, a subject that is not one of the six forms, or an agent entry that
            names nothing.
        """
        self._grants = tuple(self._checked(index, grant) for index, grant in enumerate(grants))

    @property
    def grants(self) -> tuple[_GrantConfig, ...]:
        """The normalized grants, in the order they were given."""
        return self._grants

    def __len__(self) -> int:
        return len(self._grants)

    def held_by(self, principal: Principal) -> list[_GrantConfig]:
        """Return the grants at least one subject of which names ``principal``."""
        return [grant for grant in self._grants if any(SubjectMatcher.matches(form, principal) for form in grant.subjects)]

    @classmethod
    def selects_by_tag(cls, grant: _GrantConfig) -> bool:
        """Whether deciding which agents a grant covers takes the agents' tags."""
        return any(entry.startswith(cls.TAG) for entry in grant.agents)

    @classmethod
    def covers(cls, grant: _GrantConfig, agent_id: str, tags: Collection[str]) -> bool:
        """Whether a grant names an agent, by its id, by ``*`` or by one of the tags it carries.

        :param grant: The grant.
        :param agent_id: The agent's id, matched exactly.
        :param tags: The tags of the agent's descriptor; empty when it has none or is not known.
        """
        return any(
            entry == cls.ANY_AGENT or entry == agent_id or (entry.startswith(cls.TAG) and entry[len(cls.TAG) :] in tags) for entry in grant.agents
        )

    @classmethod
    def _checked(cls, index: int, entry: Any) -> _GrantConfig:
        where = f"authorization.static.grants[{index}]"
        grant = cls._entry(entry, _GrantConfig, where, "grant")
        if not grant.subjects:
            raise AKConfigError(f"{where}.subjects is empty: a grant names at least one subject")
        if not grant.agents:
            raise AKConfigError(f"{where}.agents is empty: a grant names at least one agent, '*' or a 'tag:<name>'")
        for form in grant.subjects:
            if not SubjectMatcher.is_valid(form):
                raise AKConfigError(f"{where}: '{form}' is not a subject. A subject is {SubjectMatcher.FORMS}")
        for agent in grant.agents:
            if not agent:
                raise AKConfigError(f"{where}.agents has an empty entry: name an agent id, '*' or a 'tag:<name>'")
            if agent == cls.TAG:
                raise AKConfigError(f"{where}: '{agent}' names no tag; write 'tag:<name>'")
        return grant


class StaticAuthorizer(TieredAuthorizer):
    """Decides from the policy in the ``authorization.static`` block: its grants and its per-agent tool policies.

    The level a principal holds on an agent is the highest over every grant that names both. There are no
    negative grants at the agent level; ``deny`` exists for tools only. A tool is offered when it is not
    denied, is in the allow-list when the agent has one, and its tier is at or below that level. A tool's
    tier is the policy's ``tiers`` entry, else the tier the tool declares when it is one of Agent Kernel's
    own, else ``read``.

    The authorizer keeps no copy of the registry: a ``tag:`` entry is resolved when the question is asked,
    and only for a principal one of whose grants selects by tag. An agent this process hosts answers with
    the tags of its own descriptor (``hosted_descriptor``), so no run reads the registry for them: every run
    is of a hosted agent. The tags of an agent hosted elsewhere come from ``descriptor_lookup``, a listing
    of the registry, which over a shared registry is a blocking store read and runs off the event loop.
    """

    _log: ClassVar[logging.Logger] = logging.getLogger("ak.identity.authz.static")

    def __init__(
        self,
        grants: Iterable[Any],
        tools: Iterable[Any],
        descriptor_lookup: Callable[[], list[AgentDescriptor]],
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        roles_mapped: Callable[[], bool] | None = None,
        hosted_descriptor: Callable[[str], AgentDescriptor | None] | None = None,
    ):
        """
        :param grants: The ``authorization.static.grants`` entries, as configuration models or mappings.
        :param tools: The ``authorization.static.tools`` entries, as configuration models or mappings.
        :param descriptor_lookup: Returns every descriptor the registry knows; what ``tag:`` entries are
            resolved against for an agent ``hosted_descriptor`` does not answer for.
        :param system_tiers: Returns, for an agent id, the tier each of Agent Kernel's own tools on that
            agent declares, by tool name. Omitted, no tool declares a tier.
        :param roles_mapped: Returns whether a role mapper is configured, which ``validate`` asks before it
            warns about a ``role:`` subject. Omitted, it is not known and no such warning is made.
        :param hosted_descriptor: Returns the descriptor of an agent this process hosts, by its id and
            without reading a store, or None for an agent it does not host. Asked first for an agent's tags.
            Omitted, every agent's tags are read through ``descriptor_lookup``.
        :raises AKConfigError: If a grant or a tool policy cannot be used.
        """
        # The grants first, as before the tool policy moved to the base class: they are reported first.
        self._grants = GrantTable(grants)
        super().__init__(tools, section="authorization.static", system_tiers=system_tiers)
        self._tags = AgentTags(descriptor_lookup, hosted_descriptor)
        self._roles_mapped = roles_mapped
        if not len(self._grants):
            self._log.warning(
                "authorization.static.grants is empty: every agent is denied to every principal. "
                "Add a grant, or remove the authorization block to run without authorization"
            )

    @classmethod
    def from_config(
        cls,
        config: "_AuthorizationConfig",
        descriptor_lookup: Callable[[], list[AgentDescriptor]] | None = None,
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        roles_mapped: Callable[[], bool] | None = None,
        hosted_descriptor: Callable[[str], AgentDescriptor | None] | None = None,
    ) -> "StaticAuthorizer":
        """Build the authorizer from an ``authorization`` block of type ``static``.

        :param config: The authorization block; its ``static`` section is required by the config validator.
        :param descriptor_lookup: What ``tag:`` entries are resolved against; the registry of whichever
            runtime is current when a decision needs it, when omitted.
        :param system_tiers: The tiers Agent Kernel's own tools declare, by agent id; those of the system
            tools the configuration attaches to the agent, when omitted.
        :param roles_mapped: Whether a role mapper is configured; read from the ``identity`` block when omitted.
        :param hosted_descriptor: The descriptor of an agent this process hosts, asked before
            ``descriptor_lookup``. With both omitted it is the agents the current runtime hosts; with
            ``descriptor_lookup`` given and this omitted there is none, so a caller that names its own
            source of descriptors is answered from it alone.
        :return: The authorizer.
        :raises AKConfigError: If the block has no ``static`` section, or as the constructor.
        """
        if config.static is None:
            raise AKConfigError("authorization.type static requires the authorization.static block")
        if descriptor_lookup is None and hosted_descriptor is None:
            # The two default together: both are the current runtime's registry, the hosted side of it first.
            hosted_descriptor = AgentTags.hosted_agent_descriptor
        return cls(
            grants=config.static.grants,
            tools=config.static.tools,
            descriptor_lookup=descriptor_lookup if descriptor_lookup is not None else AgentTags.registry_descriptors,
            system_tiers=system_tiers if system_tiers is not None else cls._system_tool_tiers,
            roles_mapped=roles_mapped if roles_mapped is not None else cls._role_mapper_configured,
            hosted_descriptor=hosted_descriptor,
        )

    @staticmethod
    def _role_mapper_configured() -> bool:
        """Whether the ``identity`` block configures a role mapper, the one producer of roles for most providers."""
        identity = AKConfig.get().identity
        return identity is not None and identity.role_mapper is not None

    def validate(self, agents: Iterable["Agent"], descriptors: Iterable[AgentDescriptor] | None = None) -> list[str]:
        """Compare the policy with the agents being served.

        A tool policy that names a tool its agent does not have is refused: a misspelt ``deny`` would deny
        nothing and a misspelt ``tiers`` entry would leave the tool at ``read``. A policy for an agent that is
        not among ``agents`` is left alone, since the process that hosts the agent is the one that can check it.

        What only matches nothing is a finding: a ``role:`` subject while no role mapper is configured, and,
        when ``descriptors`` is given, a grant naming an agent id or a ``tag:`` no descriptor carries (the
        agent may be hosted by another process, or not be deployed yet).

        :param agents: The hosted agents to check the tool policies against.
        :param descriptors: Every descriptor the registry knows; None skips the findings that need them all.
        :return: The findings, in the order of the grants.
        :raises AKConfigError: Naming the tool policy, for an entry naming a tool its agent does not have.
        """
        super().validate(agents, descriptors)
        known = None if descriptors is None else list(descriptors)
        roles_mapped = self._roles_mapped() if self._roles_mapped is not None else True
        findings: list[str] = []
        for index, grant in enumerate(self._grants.grants):
            where = f"authorization.static.grants[{index}]"
            if not roles_mapped:
                findings.extend(
                    f"{where} names '{form}' but no identity.role_mapper is configured: only a principal whose provider "
                    "sets roles itself holds one"
                    for form in grant.subjects
                    if form.startswith("role:")
                )
            if known is not None:
                findings.extend(self._unmatched(where, grant, known))
        return findings

    @staticmethod
    def _unmatched(where: str, grant: _GrantConfig, known: list[AgentDescriptor]) -> list[str]:
        """The agent entries of a grant that match no known descriptor, each as a finding."""
        ids = {descriptor.id for descriptor in known}
        tags = {tag for descriptor in known for tag in descriptor.tags}
        findings = []
        for entry in grant.agents:
            if entry == GrantTable.ANY_AGENT:
                continue
            if entry.startswith(GrantTable.TAG):
                tag = entry[len(GrantTable.TAG) :]
                if tag not in tags:
                    findings.append(f"{where} names tag '{tag}', which no registered agent carries: it grants nothing until one does")
            elif entry not in ids:
                findings.append(f"{where} names agent '{entry}', which is not registered: it grants nothing unless another process hosts the agent")
        return findings

    async def agent_level(self, principal: Principal, agent_id: str) -> AccessLevel | None:
        held = self._grants.held_by(principal)
        tags: Collection[str] = ()
        if self._needs_tags(held):
            tags = (await self._tags.of([agent_id])).get(agent_id, ())
        return self._level(held, agent_id, tags)

    async def visible_agents(self, principal: Principal, candidates: list[str]) -> list[str]:
        held = self._grants.held_by(principal)
        # At most one registry read for the whole list, where the default would read it for each candidate.
        tags_by_agent = await self._tags.of(candidates) if self._needs_tags(held) else {}
        return [agent_id for agent_id in candidates if self._level(held, agent_id, tags_by_agent.get(agent_id, ())) is not None]

    @staticmethod
    def _needs_tags(held: list[_GrantConfig]) -> bool:
        """Whether any grant of the principal selects agents by tag, the one case that reads the registry."""
        return any(GrantTable.selects_by_tag(grant) for grant in held)

    @staticmethod
    def _level(held: list[_GrantConfig], agent_id: str, tags: Collection[str]) -> AccessLevel | None:
        """The highest level over the principal's grants that cover an agent, or None when none does."""
        return max((grant.level for grant in held if GrantTable.covers(grant, agent_id, tags)), default=None)
