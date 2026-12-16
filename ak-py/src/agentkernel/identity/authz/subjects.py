"""The subject grammar of a grant: which principals a subject entry names (#603).

Shared by every built-in authorizer: `static` matches its grants' subjects against a principal, and an engine is
asked about the forms a principal holds.
"""

from typing import ClassVar

from ...core.model import Principal


class SubjectMatcher:
    """The subject grammar of a grant: which principals a subject entry names."""

    EVERYONE: ClassVar[str] = "*"
    AUTHENTICATED: ClassVar[str] = "authenticated"
    # The forms that name something: `<kind>:<name>`, the name never empty.
    NAMED_KINDS: ClassVar[frozenset[str]] = frozenset({"user", "group", "role", "provider"})
    FORMS: ClassVar[str] = "'*', 'authenticated', 'user:<subject>', 'group:<name>', 'role:<name>' or 'provider:<name>'"

    @classmethod
    def is_valid(cls, form: str) -> bool:
        """Whether ``form`` is one of the six subject forms.

        :param form: A subject entry of a grant.
        :return: True for a form `matches` can evaluate.
        """
        if form in (cls.EVERYONE, cls.AUTHENTICATED):
            return True
        kind, separator, name = form.partition(":")
        return bool(separator) and kind in cls.NAMED_KINDS and bool(name)

    @classmethod
    def matches(cls, form: str, principal: Principal) -> bool:
        """Whether a subject entry names ``principal``.

        ``user:<subject>`` matches the subject of a principal an identity provider authenticated, of any
        kind. It never matches a messaging or realtime sender, whose subject is a platform id the platform
        may not have verified and that could collide with a configured subject (an edge sender is granted
        through ``provider:``, ``authenticated`` or ``*``), nor the anonymous principal, whose subject is
        only a placeholder. ``provider:<name>`` matches the provider by its exact name, or every provider
        under a prefix when the name ends in a colon (``provider:messaging:``).

        :param form: A subject entry of a grant.
        :param principal: The principal asking.
        :return: True when the entry names the principal; False for a form that is not a subject.
        """
        if form == cls.EVERYONE:
            return True
        if form == cls.AUTHENTICATED:
            return not principal.is_anonymous
        kind, separator, name = form.partition(":")
        if not separator or not name:
            return False
        if kind == "user":
            return name == principal.subject and not principal.is_anonymous and not principal.is_shared_channel
        if kind == "group":
            return name in principal.groups
        if kind == "role":
            return name in principal.roles
        if kind == "provider":
            return principal.provider == name or (name.endswith(":") and principal.provider.startswith(name))
        return False

    @classmethod
    def forms(cls, principal: Principal) -> list[str]:
        """The subject forms that name ``principal``, each once: what an engine is asked about for it.

        Exactly the forms ``matches`` accepts among those built from the principal's own values: everyone;
        ``authenticated`` unless anonymous; ``user:<subject>`` unless anonymous or an edge sender; one
        ``group:`` and one ``role:`` per group and role; ``provider:<provider>``, and for a provider with
        colons each prefix that ends in one (``provider:messaging:`` for ``messaging:slack``).

        :param principal: The principal asking.
        :return: The forms, in that order.
        """
        found = [cls.EVERYONE]
        if not principal.is_anonymous:
            found.append(cls.AUTHENTICATED)
            if not principal.is_shared_channel:
                found.append(f"user:{principal.subject}")
        found.extend(f"group:{group}" for group in principal.groups if group)
        found.extend(f"role:{role}" for role in principal.roles if role)
        provider = principal.provider
        if provider:
            found.append(f"provider:{provider}")
            found.extend(f"provider:{provider[: index + 1]}" for index, char in enumerate(provider) if char == ":")
        return list(dict.fromkeys(found))
