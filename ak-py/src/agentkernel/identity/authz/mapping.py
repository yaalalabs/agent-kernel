"""AuthorizerMapping: the names a policy engine knows a subject, a resource, a level and a tool by (#603, spec 10.2a).

Open Agent Kernel asks an engine about subjects, resources and actions. What those are called is the engine's
business: a policy written for OAK uses OAK's names, which are the defaults, and an engine that already holds a
policy is asked in the names that policy uses. Each name is a template with a fixed set of placeholders, checked
when the mapping is built.
"""

import re
from collections.abc import Mapping
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from ...core.config import _AuthorizerMappingConfig
from ...core.model import AccessLevel, Principal
from ...core.util.factory import AKConfigError
from .subjects import SubjectMatcher
from .tiered import PolicyTable


class Subject(BaseModel):
    """One name a principal goes by in a policy engine: the subject form it came from, and the engine's name for it."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["everyone", "authenticated", "user", "group", "role", "provider"]
    value: str


class AuthorizerMapping(PolicyTable):
    """Renders subjects, resources, levels and tools in the names of one engine.

    A template is rendered by replacing its placeholders and nothing else, in one pass over the template: a
    value is never read as a template, nothing reaches an attribute or an index, and a brace cannot be escaped.
    """

    # The placeholders each template takes, by its setting under `mapping`.
    PLACEHOLDERS: ClassVar[Mapping[str, tuple[str, ...]]] = {
        "subject.everyone": (),
        "subject.authenticated": (),
        "subject.user": ("subject", "namespace", "provider"),
        "subject.group": ("name",),
        "subject.role": ("name",),
        "subject.provider": ("name",),
        "resource.agent": ("id",),
        "resource.tag": ("name",),
        "levels.read": (),
        "levels.write": (),
        "levels.admin": (),
        "tool.resource": ("agent", "tool"),
        "tool.action": ("agent", "tool"),
    }
    _TOKEN: ClassVar[re.Pattern[str]] = re.compile(r"\{([^{}]*)\}")
    _HIGHEST_FIRST: ClassVar[tuple[AccessLevel, ...]] = (AccessLevel.ADMIN, AccessLevel.WRITE, AccessLevel.READ)

    def __init__(
        self,
        mapping: _AuthorizerMappingConfig | Mapping[str, Any] | None,
        section: str,
        model: type[_AuthorizerMappingConfig] = _AuthorizerMappingConfig,
    ):
        """
        :param mapping: The ``mapping`` of an authorizer's section, as its configuration model or the plain
            mapping one validates from. None is every default.
        :param section: The section it was read from (``authorization.openfga``), named in errors.
        :param model: The configuration model the mapping is read as, which holds the defaults: Open Agent
            Kernel's own names unless an engine that cannot take one of them states its own in a subclass.
        :raises AKConfigError: Naming the setting, for a key the mapping does not take, an empty template, a
            placeholder a template does not take, a brace outside a placeholder, or all three levels null.
        """
        self._where = f"{section}.mapping"
        self._config = self._entry({} if mapping is None else mapping, model, self._where, "mapping")
        self._templates = self._settings(self._config)
        for setting, template in self._templates.items():
            if template is not None:
                self._check(setting, template)
        self._levels = tuple((level, name) for level in self._HIGHEST_FIRST if (name := self._templates[f"levels.{level.value}"]) is not None)
        if not self._levels:
            raise AKConfigError(f"{self._where}.levels maps no level: with read, write and admin all null there is nothing to ask the engine")
        for tool, name in self.tool_names.items():
            if not name:
                raise AKConfigError(f"{self._where}.tool.names['{tool}'] is empty: write the engine's name for the tool, or remove the entry")

    @staticmethod
    def _settings(config: _AuthorizerMappingConfig) -> dict[str, str | None]:
        """Every template of a mapping by its setting; the two of ``tool`` only when the engine decides tools."""
        settings: dict[str, str | None] = {f"subject.{kind}": template for kind, template in config.subject.model_dump().items()}
        settings.update({f"resource.{kind}": template for kind, template in config.resource.model_dump().items()})
        settings.update({f"levels.{level}": name for level, name in config.levels.model_dump().items()})
        if config.tool is not None:
            settings.update({"tool.resource": config.tool.resource, "tool.action": config.tool.action})
        return settings

    def _check(self, setting: str, template: str) -> None:
        """Refuse a template that is empty, or holds anything in braces but its own placeholders."""
        where = f"{self._where}.{setting}"
        if not template:
            raise AKConfigError(f"{where} is empty: a name is at least one character")
        takes = self.PLACEHOLDERS[setting]
        for token in self._TOKEN.findall(template):
            if token not in takes:
                raise AKConfigError(f"{where} has '{{{token}}}', which it does not take; it takes {self._described(takes)}")
        rest = self._TOKEN.sub("", template)
        if "{" in rest or "}" in rest:
            raise AKConfigError(f"{where} has a brace outside a placeholder: a brace cannot be escaped, so a name cannot hold one")

    @staticmethod
    def _described(takes: tuple[str, ...]) -> str:
        """The placeholders a template takes, as an error names them."""
        tokens = [f"{{{name}}}" for name in takes]
        if not tokens:
            return "no placeholder"
        return tokens[0] if len(tokens) == 1 else f"{', '.join(tokens[:-1])} and {tokens[-1]}"

    def _render(self, template: str, values: Mapping[str, str]) -> str:
        """Replace the placeholders of a checked template with their values, in one pass over the template."""
        return self._TOKEN.sub(lambda token: values[token.group(1)], template)

    def subjects(self, principal: Principal) -> tuple[Subject, ...]:
        """Return who ``principal`` is to the engine: each subject form it holds, in the engine's names.

        The forms are those of ``SubjectMatcher.forms``, in that order: a messaging or realtime sender is never
        a ``user``, and the anonymous principal is everyone and nothing more. A form whose template is null is
        left out, and a name two forms render to is kept once, under the first.

        :param principal: The principal asking.
        """
        found: dict[str, Subject] = {}
        for form in SubjectMatcher.forms(principal):
            subject = self.subject(form, principal)
            if subject is not None:
                found.setdefault(subject.value, subject)
        return tuple(found.values())

    def subject(self, form: str, principal: Principal | None = None) -> Subject | None:
        """Return one subject form in the engine's names, or None when the mapping never sends its kind.

        What a policy is written from as well: the row for a grant to ``group:support`` names
        ``subject("group:support").value``.

        :param form: One of the six subject forms (``*``, ``authenticated``, ``user:<subject>``, ...).
        :param principal: Whose form it is. Only a ``user`` template reads it, for ``{namespace}`` and
            ``{provider}``, which render empty without one.
        :raises ValueError: If ``form`` is not a subject form.
        """
        if not SubjectMatcher.is_valid(form):
            raise ValueError(f"'{form}' is not a subject. A subject is {SubjectMatcher.FORMS}")
        values: dict[str, str] = {}
        if form == SubjectMatcher.EVERYONE:
            kind = "everyone"
        elif form == SubjectMatcher.AUTHENTICATED:
            kind = "authenticated"
        else:
            # What follows the kind, whole: a provider prefix form (`provider:messaging:`) keeps its colon.
            kind, _, name = form.partition(":")
            values = {"name": name}
            if kind == "user":
                values = {
                    "subject": name,
                    "namespace": (principal.namespace or "") if principal is not None else "",
                    "provider": principal.provider if principal is not None else "",
                }
        template = self._templates[f"subject.{kind}"]
        return None if template is None else Subject(kind=kind, value=self._render(template, values))

    def agent(self, agent_id: str) -> str:
        """Return the engine's name for an agent."""
        return self._render(self._config.resource.agent, {"id": agent_id})

    @property
    def maps_tags(self) -> bool:
        """Whether a tag is a resource to the engine, so an agent's tags are worth reading."""
        return self._config.resource.tag is not None

    def tag(self, name: str) -> str | None:
        """Return the engine's name for a tag, or None when it holds no policy on tags."""
        template = self._config.resource.tag
        return None if template is None else self._render(template, {"name": name})

    def levels(self) -> tuple[tuple[AccessLevel, str], ...]:
        """Return each level the engine has with its name for it, highest first."""
        return self._levels

    @property
    def decides_tools(self) -> bool:
        """Whether the engine decides each tool call itself (``mapping.tool`` is present)."""
        return self._config.tool is not None

    @property
    def tool_names(self) -> Mapping[str, str]:
        """The tools the engine knows by another name, by their own; empty when it does not decide tools."""
        return dict(self._config.tool.names) if self._config.tool is not None else {}

    def tool(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        """Return the resource and the action a tool call is to the engine, or None when it does not decide tools.

        :param agent_id: The agent the tool belongs to.
        :param tool: The tool's name, as the agent's descriptor reports it; ``{tool}`` is the name
            ``mapping.tool.names`` gives it, else this one.
        """
        mapped = self._config.tool
        if mapped is None:
            return None
        values = {"agent": agent_id, "tool": mapped.names.get(tool, tool)}
        return self._render(mapped.resource, values), self._render(mapped.action, values)

    def require_typed(self, *settings: str) -> None:
        """Refuse a template that does not begin with a literal type and a colon (``user:{subject}``).

        Called at construction by an engine that takes a name apart into a type and an id. The type is literal
        text: a placeholder there would let a value choose the type it is checked as. A null setting, and a
        ``tool`` one when the engine does not decide tools, has nothing to check.

        :param settings: The settings to check, under ``mapping`` (``"subject.user"``, ``"resource.agent"``).
        :raises AKConfigError: Naming the first setting whose template is not typed.
        :raises KeyError: For a setting the mapping does not have.
        """
        for setting in settings:
            if setting not in self.PLACEHOLDERS:
                raise KeyError(setting)
            template = self._templates.get(setting)
            if template is None:
                continue
            kind, separator, identifier = template.partition(":")
            if not separator or not kind or "{" in kind:
                raise AKConfigError(
                    f"{self._where}.{setting} ('{template}') must begin with a type and a colon, as in 'user:{{subject}}': "
                    "the engine takes a type and an id, and the type is not a value's to choose"
                )
            if not identifier:
                # Typed, and still no name: every agent (or tool, or caller) would render as the same empty id.
                raise AKConfigError(
                    f"{self._where}.{setting} ('{template}') names a type and no id: write what follows the colon, as in 'agent:{{id}}'"
                )

    def literal(self, setting: str) -> str | None:
        """Return the name a setting gives when it is the same for every question: a template with no placeholder.

        What an engine with rules of its own for a name (a relation OpenFGA can hold) checks when it is built,
        since no request is needed to know it.

        :param setting: A setting under ``mapping`` (``"levels.read"``, ``"tool.action"``).
        :return: The name; None for a null setting, a ``tool`` one when the engine does not decide tools, and a
            template that takes a value, whose name is not known until it is rendered.
        :raises KeyError: For a setting the mapping does not have.
        """
        if setting not in self.PLACEHOLDERS:
            raise KeyError(setting)
        template = self._templates.get(setting)
        return template if template is not None and not self._TOKEN.search(template) else None

    @staticmethod
    def typed(value: str) -> tuple[str, str]:
        """Split a rendered ``type:id`` at its first colon, for an engine that takes the two apart.

        :param value: A name rendered from a template ``require_typed`` accepted.
        :return: The type and the id.
        :raises ValueError: If the name has no type.
        """
        kind, separator, identifier = value.partition(":")
        if not separator or not kind:
            raise ValueError(f"'{value}' has no type: an engine that splits a name calls require_typed for its template")
        return kind, identifier
