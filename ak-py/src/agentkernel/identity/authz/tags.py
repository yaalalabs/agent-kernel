"""AgentTags: an agent's tags, for a grant that selects agents by ``tag:`` (#603, spec 10.2)."""

import asyncio
from collections.abc import Callable, Collection, Iterable, Mapping

from ...core.model import AgentDescriptor


class AgentTags:
    """Reads the tags of the agents a decision is about, keeping no copy of the registry.

    An agent this process hosts answers with the tags of its own descriptor (``hosted_descriptor``), so no run
    reads the registry for them: every run is of a hosted agent. The tags of an agent hosted elsewhere come from
    ``descriptor_lookup``, a listing of the registry, which over a shared registry is a blocking store read and
    runs off the event loop, once per question.
    """

    def __init__(
        self,
        descriptor_lookup: Callable[[], list[AgentDescriptor]],
        hosted_descriptor: Callable[[str], AgentDescriptor | None] | None = None,
    ):
        """
        :param descriptor_lookup: Returns every descriptor the registry knows.
        :param hosted_descriptor: Returns the descriptor of an agent this process hosts, by its id and without
            reading a store, or None for an agent it does not host. Asked first. Omitted, every agent's tags are
            read through ``descriptor_lookup``.
        """
        self._descriptor_lookup = descriptor_lookup
        self._hosted_descriptor = hosted_descriptor

    @classmethod
    def of_current_runtime(cls) -> "AgentTags":
        """Tags read from the current runtime's registry, the hosted side of it first."""
        return cls(cls.registry_descriptors, cls.hosted_agent_descriptor)

    @staticmethod
    def registry_descriptors() -> list[AgentDescriptor]:
        """Every descriptor the current runtime's registry knows, read when a decision needs them."""
        # Imported here: the runtime reaches the authorization package, never the reverse at import time.
        from ...core.runtime import Runtime

        return Runtime.current().registry.descriptors()

    @staticmethod
    def hosted_agent_descriptor(agent_id: str) -> AgentDescriptor | None:
        """The descriptor of an agent the current runtime hosts, read from the agent itself; None for any other."""
        from ...core.runtime import Runtime

        hosted = Runtime.current().registry.get(agent_id)
        return None if hosted is None else hosted.descriptor

    async def of(self, agent_ids: Iterable[str]) -> Mapping[str, Collection[str]]:
        """Return the tags of the agents asked about, by id; an agent with none, or not known, may be left out.

        An agent this process hosts answers from its own descriptor. The registry is read, once and off the
        event loop, only when one of the agents is not hosted here; what it records of a hosted agent is then
        set aside for the agent's own descriptor, as it is when the hosted agent is asked about alone.

        :param agent_ids: The agents whose tags a grant is to be matched against.
        """
        hosted: dict[str, Collection[str]] = {}
        elsewhere = False
        for agent_id in agent_ids:
            descriptor = self._hosted_descriptor(agent_id) if self._hosted_descriptor is not None else None
            if descriptor is None:
                elsewhere = True
            else:
                hosted[agent_id] = descriptor.tags
        if not elsewhere:
            return hosted
        return {**await self._by_agent(), **hosted}

    async def _by_agent(self) -> dict[str, Collection[str]]:
        """Read the registry, off the event loop, and return each known agent's tags by its id."""
        descriptors = await asyncio.to_thread(self._descriptor_lookup)
        return {descriptor.id: descriptor.tags for descriptor in descriptors}
