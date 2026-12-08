"""CasbinAuthorizer: levels and tool decisions answered from a Casbin model and policy file (#603, spec 10.3)."""

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import casbin
from casbin.persist.adapters import FileAdapter

from ...core.model import AccessLevel
from ...core.util.factory import AKConfigError
from .engine import EngineAuthorizer, EngineQuestion
from .tags import AgentTags

if TYPE_CHECKING:
    from ...core.config import _AuthorizationConfig, _AuthorizerMappingConfig


class CasbinAuthorizer(EngineAuthorizer):
    """Decides from a Casbin policy file: the one question is ``enforce(subject, resource, action)``.

    The model and the policy are read once, when the authorizer is built. A caller is asked about under each of
    its subjects in turn (everyone, any authenticated caller, the user, each group and role, the provider), and
    one yes is enough, so a rule names whichever subject it grants to. For the same reason a deny rule in a
    model of the operator's own refuses only the subject it names: another subject of the same caller may still
    be allowed.

    The packaged model (``casbin_model.conf``) takes ``p, <subject>, <resource>, <action>`` rules, and ``g``
    rules that give one subject what another holds. A model of the operator's own is used as it is, as long as
    its request is (subject, resource, action); one with domains is outside this backend.

    A question scans the policy, so a level is one scan per subject, level and resource. The scans run on a
    worker thread, one hop for the whole batch, behind the synchronized enforcer's lock.
    """

    name: ClassVar[str] = "casbin"
    SECTION: ClassVar[str] = "authorization.casbin"
    PACKAGED_MODEL: ClassVar[Path] = Path(__file__).with_name("casbin_model.conf")
    # A request no rule names: what the files are asked once, when they are loaded.
    _PROBE: ClassVar[tuple[str, str, str]] = ("ak:probe", "ak:probe", "ak:probe")

    def __init__(
        self,
        policy: str,
        *,
        model: str | None = None,
        mapping: "_AuthorizerMappingConfig | Mapping[str, Any] | None" = None,
        tools: Iterable[Any] = (),
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
    ):
        """
        :param policy: Path to the Casbin policy file.
        :param model: Path to a Casbin model file. Omitted, the packaged model.
        :param mapping: The section's ``mapping``: the names the policy file uses. Omitted, Open Agent Kernel's own.
        :param tools: The section's ``tools`` entries, as configuration models or mappings.
        :param system_tiers: The tiers OAK's own tools declare, by agent id; the configured system tools' when omitted.
        :param tags: Reads the tags of the agents asked about; the current runtime's registry when omitted.
        :raises AKConfigError: Naming the setting, for a file that is missing, that Casbin cannot load, that holds
            a line or a rule the model does not take, or that cannot answer a (subject, resource, action) question.
        """
        super().__init__(section=self.SECTION, mapping=mapping, tools=tools, system_tiers=system_tiers, tags=tags)
        self._enforcer = self._load(model if model is not None else str(self.PACKAGED_MODEL), policy)

    @classmethod
    def from_config(
        cls,
        config: "_AuthorizationConfig",
        *,
        system_tiers: Callable[[str], Mapping[str, AccessLevel]] | None = None,
        tags: AgentTags | None = None,
    ) -> "CasbinAuthorizer":
        """Build the authorizer from an ``authorization`` block of type ``casbin``.

        :param config: The authorization block; its ``casbin`` section is required by the config validator.
        :param system_tiers: As the constructor.
        :param tags: As the constructor.
        :return: The authorizer.
        :raises AKConfigError: If the block has no ``casbin`` section, or as the constructor.
        """
        section = config.casbin
        if section is None:
            raise AKConfigError("authorization.type casbin requires the authorization.casbin block")
        return cls(section.policy, model=section.model, mapping=section.mapping, tools=section.tools, system_tiers=system_tiers, tags=tags)

    async def _allowed(self, question: EngineQuestion) -> bool:
        return (await self._allowed_many([question]))[0]

    async def _allowed_many(self, questions: Sequence[EngineQuestion]) -> list[bool]:
        # Off the event loop: each question is a scan of the policy per subject.
        return await asyncio.to_thread(self._answers, list(questions))

    def _answers(self, questions: list[EngineQuestion]) -> list[bool]:
        """Answer each question: whether the policy allows it for one of the question's subjects."""
        enforce = self._enforcer.enforce
        return [any(enforce(subject.value, question.resource, question.action) is True for subject in question.subjects) for question in questions]

    @classmethod
    def _load(cls, model: str, policy: str) -> "casbin.SyncedEnforcer":
        """Load the two files into one synchronized enforcer, refusing what would only fail once it is asked.

        Casbin loads a policy line of a rule type the model does not have by dropping it, and a rule of the
        wrong length, a request of another shape or a matcher that is no expression only when it enforces. Each
        would otherwise show as a grant (or a refusal) that silently does nothing, or as a failure on every
        request, so each is checked here. A grouping rule with a value too many is kept whole and still links
        its first two, so a row meant to be narrower (a third value for a tenant, say) would grant the role
        outright: its length is checked against its own definition too.
        """
        model_path, policy_path = cls._file("model", model), cls._file("policy", policy)
        try:
            loaded = casbin.Enforcer.new_model(str(model_path))
        except Exception as e:
            raise AKConfigError(f"{cls.SECTION}.model ('{model}') is not a model Casbin can load: {type(e).__name__}: {e}") from e
        try:
            enforcer = casbin.SyncedEnforcer(loaded, FileAdapter(str(policy_path)))
        except Exception as e:
            raise AKConfigError(f"{cls.SECTION}.policy ('{policy}') is not a policy Casbin can load with the model: {type(e).__name__}: {e}") from e
        policies, mappings = cls._rule_types(loaded, "p"), cls._rule_types(loaded, "g")
        cls._check_lines(policy, policy_path, [*policies, *mappings])
        loaded_rules = [(policies, enforcer.get_named_policy), (mappings, enforcer.get_named_grouping_policy)]
        for kinds, rules_of in loaded_rules:
            for kind, takes in kinds.items():
                for rule in rules_of(kind):
                    if len(rule) != takes:
                        shown = ", ".join([kind, *rule])
                        raise AKConfigError(
                            f"{cls.SECTION}.policy ('{policy}'): the rule '{shown}' has {len(rule)} values where the model's '{kind}' takes {takes}"
                        )
        try:
            enforcer.enforce(*cls._PROBE)
        except Exception as e:
            raise AKConfigError(
                f"{cls.SECTION}.model ('{model}') and {cls.SECTION}.policy ('{policy}') cannot answer whether a subject may do an action "
                f"on a resource: {type(e).__name__}: {e}"
            ) from e
        return enforcer

    @classmethod
    def _file(cls, setting: str, path: str) -> Path:
        """Return a configured path, refusing one that is not a file; a relative one is read from the working directory."""
        found = Path(path)
        if not found.is_file():
            raise AKConfigError(f"{cls.SECTION}.{setting}: '{path}' is not a file")
        return found

    @staticmethod
    def _rule_types(model: Any, section: str) -> dict[str, int]:
        """The rule types of one section of a model (``p`` and any ``p2``; ``g`` and any ``g2``), each with the number of values it takes.

        A conditional role definition (``g = _, _, (_, _)``) takes its parameters after the names it links.
        """
        if section not in model.keys():
            return {}
        return {kind: len(assertion.tokens) + len(getattr(assertion, "params_tokens", None) or ()) for kind, assertion in model[section].items()}

    @classmethod
    def _check_lines(cls, policy: str, path: Path, kinds: Sequence[str]) -> None:
        """Refuse a policy line that is neither a comment nor a rule of a type the model defines."""
        # Casbin has read the file by now, as UTF-8, so this read cannot fail where that one did not.
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            kind = line.split(",", 1)[0].strip()
            if kind not in kinds:
                listed = kinds[0] if len(kinds) == 1 else f"{', '.join(kinds[:-1])} and {kinds[-1]}"
                raise AKConfigError(f"{cls.SECTION}.policy ('{policy}') line {number}: '{kind}' is not a rule type of the model; it has {listed}")
