"""EngineAuthorizer: what the authorizers that ask a policy engine share (#603, spec 10.2a and 10.6).

A policy engine (Casbin, OpenFGA, an AuthZEN decision point, a policy system of an enterprise's own) answers one
question: may any of these subjects do this action on this resource. This class turns the questions of an
``Authorizer`` into that one, in the names the section's ``mapping`` gives, so an engine's adapter is its client
and little else. A policy system no adapter ships for is plugged in the same way: a subclass that implements
``_allowed``, named by its dotted path in ``authorization.type``.
"""

from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pydantic import BaseModel, ConfigDict

from ...core.config import _AuthorizerMappingConfig
from ...core.model import AccessLevel, AgentDescriptor, Principal
from ...core.util.factory import AKConfigError
from ..errors import AuthorizerError
from .base import Decision
from .mapping import AuthorizerMapping, Subject
from .tags import AgentTags
from .tiered import TieredAuthorizer

if TYPE_CHECKING:
    from ...core.base import Agent


class EngineQuestion(BaseModel):
    """One question to a policy engine: may any of these subjects do this action on this resource."""

    model_config = ConfigDict(frozen=True)

    # Who is asking, for an engine that decides on attributes (its claims, its namespace). Who it is to the
    # engine is `subjects`, which already leaves out what must not be sent (a `user` for an edge sender).
    principal: Principal
    subjects: tuple[Subject, ...]
    action: str
    resource: str


class _QuestionBatch:
    """The questions of one decision, each asked once however many agents or tools lead to it."""

    def __init__(self, principal: Principal, subjects: tuple[Subject, ...]):
        self._principal = principal
        self._subjects = subjects
        self._positions: dict[tuple[str, str], int] = {}
        self.questions: list[EngineQuestion] = []

    def add(self, action: str, resource: str) -> int:
        """Add a question, unless it is already there, and return its position among the answers."""
        key = (action, resource)
        if key not in self._positions:
            self._positions[key] = len(self.questions)
            self.questions.append(EngineQuestion(principal=self._principal, subjects=self._subjects, action=action, resource=resource))
        return self._positions[key]


class EngineAuthorizer(TieredAuthorizer):
    """An authorizer whose policy is held by an engine it asks.

    A subclass sets ``name`` and implements ``_allowed``; one whose engine answers several questions in a call
    overrides ``_allowed_many``, and one whose engine lists what a subject may reach overrides
    ``visible_agents``. The level a principal holds on an agent is the highest one the engine says yes to, for
    the agent or for a tag it carries. Tools are decided by Open Agent Kernel's tool policy against that level,
    unless ``mapping.tool`` hands them to the engine: then each tool call is a question of its own, and only a
    tool OAK attaches itself keeps the tier it declares.

    An engine that cannot answer raises ``AuthorizerError``. Nothing is approved on a failure, and only an
    answer that is ``True`` approves.
    """

    # The engine, as errors and refusal reasons name it.
    name: ClassVar[str]
    # The configuration model the section's ``mapping`` is read as. An engine that cannot take one of the
    # default names (it has no form for it) sets a subclass that changes that default and nothing else.
    MAPPING_MODEL: ClassVar[type[_AuthorizerMappingConfig]] = _AuthorizerMappingConfig

    def __init__(
        self,
        *,
        section: str,
        mapping: _AuthorizerMappingConfig | Mapping[str, Any] | None = None,
        tools: Iterable[Any] = (),
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
    ):
        """
        :param section: The section the settings were read from (``authorization.openfga``; ``authorization``
            for a bring-your-own engine, which reads them from the block itself), named in errors.
        :param mapping: The section's ``mapping``, as its configuration model or a plain mapping. Omitted, the
            engine is asked in the default names: Open Agent Kernel's own, unless ``MAPPING_MODEL`` says otherwise.
        :param tools: The section's ``tools`` entries, as configuration models or mappings.
        :param system_tiers: Returns, for an agent id, the tier each of OAK's own tools on that agent declares.
            Omitted, those of the system tools the configuration attaches to the agent.
        :param tags: Reads the tags of the agents asked about. Omitted, from the current runtime's registry.
        :raises AKConfigError: If the mapping or a tool policy cannot be used, or both decide tools.
        :raises TypeError: If the subclass sets no ``name``.
        """
        if not getattr(type(self), "name", ""):
            raise TypeError(f"{type(self).__name__} must set `name`: what its errors and refusal reasons call the engine")
        policies = list(tools)
        self._section = section
        self._mapping = AuthorizerMapping(mapping, section, self.MAPPING_MODEL)
        super().__init__(policies, section=section, system_tiers=system_tiers if system_tiers is not None else self._system_tool_tiers)
        if policies and self._mapping.decides_tools:
            # The model validator of a built-in section says the same; a bring-your-own engine has no model.
            raise AKConfigError(f"{section}.tools and {section}.mapping.tool both decide tools; keep one")
        self._tags = tags if tags is not None else AgentTags.of_current_runtime()

    @abstractmethod
    async def _allowed(self, question: EngineQuestion) -> bool:
        """Ask the engine one question.

        :param question: The subjects, the action and the resource, in the engine's names.
        :return: True when the engine allows it for at least one of the subjects. Anything else is a no.
        :raises AuthorizerError: If the engine cannot answer. Any other exception is raised as one, naming
            the engine and the exception's type and carrying nothing else of it.
        """
        raise NotImplementedError

    async def _allowed_many(self, questions: Sequence[EngineQuestion]) -> list[bool]:
        """Ask the engine several questions about one principal, and answer them in the order given.

        Each is asked in turn here. An engine with a batch call overrides this.

        :param questions: The questions; never empty.
        :return: One answer per question.
        """
        return [await self._allowed(question) for question in questions]

    async def agent_level(self, principal: Principal, agent_id: str) -> AccessLevel | None:
        return (await self._levels(principal, [agent_id]))[agent_id]

    async def visible_agents(self, principal: Principal, candidates: list[str]) -> list[str]:
        # One read of the tags and one batch for the whole list, where the default would ask per candidate.
        levels = await self._levels(principal, candidates)
        return [agent_id for agent_id in candidates if levels[agent_id] is not None]

    async def _levels(self, principal: Principal, agent_ids: Sequence[str]) -> dict[str, AccessLevel | None]:
        """The level ``principal`` holds on each agent: the highest the engine allows on the agent or one of its tags.

        One batch: every level the mapping names, over each agent's resource and, when the mapping names tags,
        each tag the agent carries.
        """
        tags = await self._tags.of(agent_ids) if self._mapping.maps_tags else {}
        batch = self._batch(principal)
        asked: dict[str, list[tuple[AccessLevel, int]]] = {}
        for agent_id in agent_ids:
            if agent_id in asked:
                continue
            resources = [self._mapping.agent(agent_id)]
            resources.extend(resource for tag in tags.get(agent_id, ()) if (resource := self._mapping.tag(tag)) is not None)
            asked[agent_id] = [(level, batch.add(action, resource)) for level, action in self._mapping.levels() for resource in resources]
        answers = await self._ask(batch.questions)
        return {agent_id: max((level for level, position in positions if answers[position]), default=None) for agent_id, positions in asked.items()}

    async def check_tool(self, principal: Principal, agent_id: str, tool: str) -> Decision:
        if not self._mapping.decides_tools:
            return await super().check_tool(principal, agent_id, tool)
        # Not through `check_tools`: a subclass that decides tool by tool has that method walk this one.
        return (await self._decided_by_the_engine(principal, agent_id, [tool], None))[tool]

    async def check_tools(self, principal: Principal, agent_id: str, tools: list[str], level: AccessLevel | None = None) -> dict[str, Decision]:
        if not self._mapping.decides_tools or not self._decides_lists():
            return await super().check_tools(principal, agent_id, tools, level)
        return await self._decided_by_the_engine(principal, agent_id, tools, level)

    async def _decided_by_the_engine(self, principal: Principal, agent_id: str, tools: list[str], level: AccessLevel | None) -> dict[str, Decision]:
        """Decide a list by asking the engine about each tool, in one batch: what ``check_tools`` answers under ``mapping.tool``."""
        names = list(dict.fromkeys(tools))
        if not names:
            return {}
        # The level first, the caller's when it holds it: a principal with no level on the agent is refused
        # every tool, whatever the engine holds.
        if level is None:
            level = await self.agent_level(principal, agent_id)
        if level is None:
            return {tool: self._no_level(agent_id, tool) for tool in names}
        declared = self._declared_tiers(agent_id)
        # The tools OAK attaches itself are decided here by their tier; the rest are the engine's, in one batch.
        batch = self._batch(principal)
        positions = {tool: self._add_tool(batch, agent_id, tool) for tool in names if tool not in declared}
        answers = await self._ask(batch.questions)
        decisions: dict[str, Decision] = {}
        for tool in names:
            if tool in declared:
                decisions[tool] = self._tier_decision(tool, declared[tool], level)
            else:
                decisions[tool] = Decision(allowed=True) if answers[positions[tool]] else self._engine_refusal(tool)
        return decisions

    def validate(self, agents: Iterable["Agent"], descriptors: Iterable[AgentDescriptor] | None = None) -> list[str]:
        """Check the tool policy against the hosted agents, and the tool names the mapping renames against the registry.

        An engine's own policy cannot be read back, so nothing is said about it. A ``mapping.tool.names`` entry
        for a tool no registered agent has is a finding and not an error: the map is not per agent, and another
        process may host the tool.

        :param agents: The hosted agents to check the tool policies against.
        :param descriptors: Every descriptor the registry knows; None skips the finding that needs them all.
        :return: The findings, in the order of ``mapping.tool.names``.
        :raises AKConfigError: Naming the tool policy, for an entry naming a tool its agent does not have.
        """
        findings = super().validate(agents, descriptors)
        renamed = self._mapping.tool_names
        if not renamed or descriptors is None:
            return findings
        known = {tool for descriptor in descriptors for tool in descriptor.tools}
        findings.extend(
            f"{self._section}.mapping.tool.names names tool '{tool}', which no registered agent has: "
            "it renames nothing unless another process hosts the tool"
            for tool in renamed
            if tool not in known
        )
        return findings

    def _batch(self, principal: Principal) -> _QuestionBatch:
        """A batch of questions about one principal, under the names the engine knows it by."""
        return _QuestionBatch(principal, self._mapping.subjects(principal))

    def _add_tool(self, batch: _QuestionBatch, agent_id: str, tool: str) -> int:
        """Add the question a tool call is to the engine, and return its position among the answers."""
        # Reached only when the mapping hands tools to the engine, so the mapping names one.
        resource, action = cast(tuple[str, str], self._mapping.tool(agent_id, tool))
        return batch.add(action, resource)

    async def _ask(self, questions: Sequence[EngineQuestion]) -> list[bool]:
        """Ask the engine, approving only on True and turning a failure into an ``AuthorizerError``.

        :raises AuthorizerError: If the engine raised, or answered a different number of questions than asked.
        """
        if not questions:
            return []
        answers: list[Any] = []
        failure: str | None = None
        try:
            answers = list(await self._allowed_many(questions))
        except AuthorizerError:
            raise
        except Exception as e:
            failure = type(e).__name__
        if failure is None and len(answers) != len(questions):
            failure = f"{len(answers)} answers to {len(questions)} questions"
        if failure is not None:
            # Raised outside the handler, so the engine's own exception is neither its cause nor its context:
            # that text may hold a token or a policy, and a traceback would print it.
            raise AuthorizerError(f"{self.name} could not answer: {failure}")
        return [answer is True for answer in answers]

    @staticmethod
    def _no_level(agent_id: str, tool: str) -> Decision:
        """The refusal of a tool for a principal that holds no level on its agent."""
        return Decision(allowed=False, reason=f"Tool '{tool}' requires a level on agent '{agent_id}'; the current principal has none")

    def _engine_refusal(self, tool: str) -> Decision:
        """The refusal of a tool the engine said no to, or holds no rule for."""
        return Decision(allowed=False, reason=f"Tool '{tool}' is refused by the {self.name} policy")
