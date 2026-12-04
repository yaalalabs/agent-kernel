"""`AuthorizerMapping`: how Open Agent Kernel names a subject, a resource, a level and a tool to a policy engine
(#603, spec 10.2a).

The defaults are OAK's own names, so an engine loaded with a policy written for OAK needs no `mapping` at all.
An engine that already holds a policy, with a role pattern of its own, is asked in its names by remapping them.
A template is checked when the mapping is built and rendered by replacing its placeholders and nothing else.
"""

import pytest
from pydantic import Field

from agentkernel.core.config import _AuthorizerMappingConfig, _SubjectMappingConfig
from agentkernel.core.model import AccessLevel, Principal
from agentkernel.core.util.factory import AKConfigError
from agentkernel.identity.authz.mapping import AuthorizerMapping, Subject
from agentkernel.identity.authz.subjects import SubjectMatcher

READ, WRITE, ADMIN = AccessLevel.READ, AccessLevel.WRITE, AccessLevel.ADMIN
SECTION = "authorization.openfga"

ALICE = Principal(subject="alice", provider="oidc", namespace="https://idp.example", groups=["support", "sre"], roles=["operator"])
SLACK_DAVE = Principal(subject="dave", provider="messaging:slack", namespace="T123")
ANONYMOUS = Principal.anonymous()


def _mapping(names=None) -> AuthorizerMapping:
    return AuthorizerMapping(names, SECTION)


def _values(subjects) -> list[str]:
    return [subject.value for subject in subjects]


class TestTheDefaultNames:
    def test_the_subjects_of_a_principal_are_its_forms_under_their_kinds(self):
        assert _mapping().subjects(ALICE) == (
            Subject(kind="everyone", value="*"),
            Subject(kind="authenticated", value="authenticated"),
            Subject(kind="user", value="user:alice"),
            Subject(kind="group", value="group:support"),
            Subject(kind="group", value="group:sre"),
            Subject(kind="role", value="role:operator"),
            Subject(kind="provider", value="provider:oidc"),
        )

    @pytest.mark.parametrize("principal", [ALICE, SLACK_DAVE, ANONYMOUS], ids=["user", "edge-sender", "anonymous"])
    def test_the_default_values_are_exactly_the_forms_the_static_grammar_matches(self, principal):
        assert _values(_mapping().subjects(principal)) == SubjectMatcher.forms(principal)

    def test_the_anonymous_principal_is_everyone_and_its_provider_only(self):
        assert _values(_mapping().subjects(ANONYMOUS)) == ["*", "provider:anonymous"]

    def test_an_edge_sender_is_never_a_user_and_carries_its_provider_prefix_forms(self):
        subjects = _mapping().subjects(SLACK_DAVE)

        assert "user" not in {subject.kind for subject in subjects}
        assert [subject for subject in subjects if subject.kind == "provider"] == [
            Subject(kind="provider", value="provider:messaging:slack"),
            Subject(kind="provider", value="provider:messaging:"),
        ]

    def test_an_agent_a_tag_and_the_levels(self):
        mapping = _mapping()

        assert mapping.agent("billing") == "agent:billing"
        assert mapping.tag("support") == "tag:support"
        assert mapping.maps_tags
        assert mapping.levels() == ((ADMIN, "admin"), (WRITE, "write"), (READ, "read"))

    def test_tools_are_not_the_engines_until_the_mapping_says_so(self):
        mapping = _mapping()

        assert not mapping.decides_tools
        assert mapping.tool("billing", "refund") is None
        assert mapping.tool_names == {}

    def test_a_configuration_model_is_taken_as_it_is(self):
        model = _AuthorizerMappingConfig.model_validate({"levels": {"read": "viewer"}})

        assert AuthorizerMapping(model, SECTION).levels() == ((ADMIN, "admin"), (WRITE, "write"), (READ, "viewer"))


class _AcmeSubjects(_SubjectMappingConfig):
    """An engine with no name for everyone, and a name of its own for an authenticated caller."""

    everyone: str | None = None
    authenticated: str | None = "segment:signed-in"


class _AcmeMapping(_AuthorizerMappingConfig):
    subject: _AcmeSubjects = Field(default_factory=_AcmeSubjects)


class TestAnEnginesOwnDefaults:
    """An engine that cannot take one of OAK's default names states its own in a subclass of the mapping's model."""

    def test_no_mapping_is_the_engines_defaults(self):
        names = AuthorizerMapping(None, SECTION, _AcmeMapping)

        assert _values(names.subjects(ALICE))[:2] == ["segment:signed-in", "user:alice"]
        assert names.subject("*") is None

    def test_a_plain_mapping_is_read_over_the_engines_defaults(self):
        names = AuthorizerMapping({"subject": {"group": "team:{name}"}}, SECTION, _AcmeMapping)

        assert (names.subject("*"), names.subject("authenticated").value, names.subject("group:sre").value) == (None, "segment:signed-in", "team:sre")

    def test_a_setting_replaces_an_engines_default_like_any_other(self):
        names = AuthorizerMapping({"subject": {"everyone": "segment:all", "authenticated": None}}, SECTION, _AcmeMapping)

        assert (names.subject("*").value, names.subject("authenticated")) == ("segment:all", None)

    def test_the_engines_configuration_model_is_taken_as_it_is(self):
        config = _AcmeMapping.model_validate({"levels": {"admin": None}})

        assert AuthorizerMapping(config, SECTION, _AcmeMapping).levels() == ((WRITE, "write"), (READ, "read"))

    def test_a_key_the_mapping_does_not_take_is_still_refused(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.openfga\.mapping is not a usable mapping"):
            AuthorizerMapping({"subject": {"groups": "team:{name}"}}, SECTION, _AcmeMapping)

    def test_without_a_model_the_names_are_open_agent_kernels_own(self):
        assert _mapping().subject("*").value == "*"


class TestRemappedNames:
    NAMES = {
        "subject": {
            "everyone": "public",
            "authenticated": "member:any",
            "user": "employee:{namespace}/{subject}@{provider}",
            "group": "team:{name}",
            "role": "position:{name}",
            "provider": "idp:{name}",
        },
        "resource": {"agent": "assistant:{id}", "tag": "collection:{name}"},
        "levels": {"read": "viewer", "write": "editor", "admin": "owner"},
        "tool": {"resource": "capability:{agent}.{tool}", "action": "invoke:{tool}", "names": {"refund": "payments.refund"}},
    }

    def test_every_form_is_rendered_through_the_template_of_its_kind(self):
        assert _mapping(self.NAMES).subjects(ALICE) == (
            Subject(kind="everyone", value="public"),
            Subject(kind="authenticated", value="member:any"),
            Subject(kind="user", value="employee:https://idp.example/alice@oidc"),
            Subject(kind="group", value="team:support"),
            Subject(kind="group", value="team:sre"),
            Subject(kind="role", value="position:operator"),
            Subject(kind="provider", value="idp:oidc"),
        )

    def test_the_provider_name_is_what_follows_the_kind_so_the_prefix_forms_render_too(self):
        providers = [subject.value for subject in _mapping(self.NAMES).subjects(SLACK_DAVE) if subject.kind == "provider"]

        assert providers == ["idp:messaging:slack", "idp:messaging:"]

    def test_a_namespace_the_principal_does_not_have_renders_empty(self):
        mapping = _mapping({"subject": {"user": "employee:{namespace}/{subject}"}})

        assert mapping.subject("user:erin", Principal(subject="erin", provider="static")) == Subject(kind="user", value="employee:/erin")

    def test_an_agent_a_tag_and_the_levels(self):
        mapping = _mapping(self.NAMES)

        assert mapping.agent("billing") == "assistant:billing"
        assert mapping.tag("support") == "collection:support"
        assert mapping.levels() == ((ADMIN, "owner"), (WRITE, "editor"), (READ, "viewer"))

    def test_a_tool_is_a_resource_and_an_action_under_the_name_the_engine_knows_it_by(self):
        mapping = _mapping(self.NAMES)

        assert mapping.decides_tools
        assert mapping.tool("billing", "lookup_invoice") == ("capability:billing.lookup_invoice", "invoke:lookup_invoice")
        assert mapping.tool("billing", "refund") == ("capability:billing.payments.refund", "invoke:payments.refund")
        assert mapping.tool_names == {"refund": "payments.refund"}

    def test_an_empty_tool_block_takes_the_tool_defaults(self):
        mapping = _mapping({"tool": {}})

        assert mapping.decides_tools
        assert mapping.tool("billing", "refund") == ("tool:billing/refund", "call")

    def test_a_template_with_no_placeholder_names_one_thing_for_all(self):
        # An existing model may hold every agent under one resource.
        mapping = _mapping({"resource": {"agent": "assistants", "tag": None}})

        assert mapping.agent("billing") == mapping.agent("faq") == "assistants"


class TestWhatIsLeftOut:
    @pytest.mark.parametrize("kind", ["everyone", "authenticated", "user", "group", "role", "provider"])
    def test_a_null_subject_form_is_never_sent(self, kind):
        subjects = _mapping({"subject": {kind: None}}).subjects(ALICE)

        assert kind not in {subject.kind for subject in subjects}
        assert len(subjects) == len(_mapping().subjects(ALICE)) - (2 if kind == "group" else 1)

    def test_a_null_tag_means_tags_are_not_resources(self):
        mapping = _mapping({"resource": {"tag": None}})

        assert mapping.tag("support") is None
        assert not mapping.maps_tags

    def test_a_null_level_is_left_out_and_the_order_stays_highest_first(self):
        assert _mapping({"levels": {"write": None}}).levels() == ((ADMIN, "admin"), (READ, "read"))
        assert _mapping({"levels": {"read": None, "admin": None}}).levels() == ((WRITE, "write"),)

    def test_a_value_two_forms_render_to_is_kept_once_under_the_first_kind(self):
        both = Principal(subject="alice", provider="oidc", groups=["sre", "support"], roles=["sre"])
        mapping = _mapping({"subject": {"group": "team:{name}", "role": "team:{name}"}})

        teams = [subject for subject in mapping.subjects(both) if subject.value.startswith("team:")]

        assert teams == [Subject(kind="group", value="team:sre"), Subject(kind="group", value="team:support")]

    def test_a_subject_of_a_single_form(self):
        mapping = _mapping()

        assert mapping.subject("group:support") == Subject(kind="group", value="group:support")
        assert mapping.subject("*") == Subject(kind="everyone", value="*")
        assert mapping.subject("provider:messaging:") == Subject(kind="provider", value="provider:messaging:")
        assert mapping.subject("user:alice", ALICE) == Subject(kind="user", value="user:alice")
        assert _mapping({"subject": {"group": None}}).subject("group:support") is None

    def test_a_user_form_with_no_principal_renders_its_namespace_and_provider_empty(self):
        # What a policy row is written from: only a `user` template reads more than the form.
        mapping = _mapping({"subject": {"user": "employee:{namespace}/{subject}@{provider}"}})

        assert mapping.subject("user:dave") == Subject(kind="user", value="employee:/dave@")

    def test_a_form_that_is_not_a_subject_is_refused(self):
        with pytest.raises(ValueError, match="'team:sre' is not a subject"):
            _mapping().subject("team:sre", ALICE)


class TestRendering:
    def test_a_value_is_never_read_as_a_template(self):
        # A subject that spells a placeholder stays what it is: one pass, over the template only.
        crafted = Principal(subject="{namespace}", provider="oidc", namespace="{provider}")
        mapping = _mapping({"subject": {"user": "user:{subject}@{namespace}"}})

        assert mapping.subject("user:{namespace}", crafted) == Subject(kind="user", value="user:{namespace}@{provider}")

    def test_a_value_reaches_no_attribute_or_index(self):
        mapping = _mapping()

        assert mapping.agent("{id.__class__}") == "agent:{id.__class__}"
        assert mapping.agent("{0}") == "agent:{0}"

    def test_a_placeholder_may_be_used_twice(self):
        assert _mapping({"resource": {"agent": "{id}:{id}"}}).agent("faq") == "faq:faq"


class TestTypedNames:
    def test_a_rendered_name_splits_at_its_first_colon(self):
        mapping = _mapping()

        assert mapping.typed("user:alice") == ("user", "alice")
        assert mapping.typed("provider:messaging:slack") == ("provider", "messaging:slack")

    def test_a_name_with_no_type_is_refused(self):
        with pytest.raises(ValueError, match="'authenticated' has no type"):
            _mapping().typed("authenticated")

    def test_the_default_templates_of_the_named_kinds_are_typed(self):
        _mapping({"tool": {}}).require_typed(
            "subject.user", "subject.group", "subject.role", "subject.provider", "resource.agent", "resource.tag", "tool.resource"
        )

    @pytest.mark.parametrize(
        ("names", "setting"),
        [
            ({"subject": {"user": "{subject}"}}, "subject.user"),
            ({"subject": {"user": "{namespace}:{subject}"}}, "subject.user"),
            ({"subject": {"authenticated": "authenticated"}}, "subject.authenticated"),
            ({"resource": {"agent": ":{id}"}}, "resource.agent"),
            ({"tool": {"resource": "{agent}/{tool}"}}, "tool.resource"),
        ],
        ids=["no-colon", "placeholder-as-type", "bare-word", "empty-type", "tool-resource"],
    )
    def test_a_template_that_does_not_begin_with_a_type_is_named(self, names, setting):
        # The type is literal text: a placeholder there would let a value choose the type it is checked as.
        with pytest.raises(AKConfigError, match=rf"authorization\.openfga\.mapping\.{setting} .* must begin with a type and a colon"):
            _mapping(names).require_typed(setting)

    @pytest.mark.parametrize(
        ("names", "setting"),
        [
            ({"resource": {"agent": "agent:"}}, "resource.agent"),
            ({"subject": {"authenticated": "access:"}}, "subject.authenticated"),
            ({"tool": {"resource": "tool:"}}, "tool.resource"),
        ],
    )
    def test_a_template_that_names_a_type_and_no_id_is_named(self, names, setting):
        # It has its type and its colon, and would render every agent as the one name `agent:`, which no engine holds.
        with pytest.raises(AKConfigError) as refused:
            _mapping(names).require_typed(setting)

        assert str(refused.value) == (
            f"authorization.openfga.mapping.{setting} ('{[*names[setting.split('.')[0]].values()][0]}') names a type and no id: "
            "write what follows the colon, as in 'agent:{id}'"
        )

    def test_a_null_setting_and_an_absent_tool_block_are_skipped(self):
        _mapping({"subject": {"everyone": None}, "resource": {"tag": None}}).require_typed("subject.everyone", "resource.tag", "tool.resource")

    def test_a_template_with_no_placeholder_is_a_name_an_engine_can_check_when_it_is_built(self):
        names = _mapping({"levels": {"read": "viewer", "write": None}, "tool": {"action": "invoke", "resource": "tool:{agent}/{tool}"}})

        assert names.literal("levels.read") == "viewer"
        assert names.literal("tool.action") == "invoke"
        assert names.literal("levels.write") is None  # null: never asked about
        assert names.literal("tool.resource") is None  # takes a value: its name is not known until it is rendered
        assert _mapping().literal("tool.action") is None  # no tool block: the engine does not decide tools
        with pytest.raises(KeyError):
            names.literal("subject.team")

    def test_a_setting_the_mapping_does_not_have_is_a_programming_error(self):
        with pytest.raises(KeyError):
            _mapping().require_typed("subject.team")


class TestWhatIsRefused:
    @pytest.mark.parametrize(
        ("names", "setting"),
        [
            ({"subject": {"user": ""}}, "subject.user"),
            ({"subject": {"everyone": ""}}, "subject.everyone"),
            ({"resource": {"agent": ""}}, "resource.agent"),
            ({"resource": {"tag": ""}}, "resource.tag"),
            ({"levels": {"admin": ""}}, "levels.admin"),
            ({"tool": {"resource": ""}}, "tool.resource"),
            ({"tool": {"action": ""}}, "tool.action"),
        ],
    )
    def test_an_empty_template_names_its_setting(self, names, setting):
        with pytest.raises(AKConfigError, match=rf"authorization\.openfga\.mapping\.{setting} is empty"):
            _mapping(names)

    @pytest.mark.parametrize(
        ("names", "setting", "token", "takes"),
        [
            ({"subject": {"user": "user:{name}"}}, "subject.user", "{name}", "{subject}, {namespace} and {provider}"),
            ({"subject": {"group": "group:{subject}"}}, "subject.group", "{subject}", "{name}"),
            ({"subject": {"role": "role:{id}"}}, "subject.role", "{id}", "{name}"),
            ({"subject": {"provider": "provider:{provider}"}}, "subject.provider", "{provider}", "{name}"),
            ({"subject": {"everyone": "{name}"}}, "subject.everyone", "{name}", "no placeholder"),
            ({"subject": {"authenticated": "any:{subject}"}}, "subject.authenticated", "{subject}", "no placeholder"),
            ({"resource": {"agent": "agent:{name}"}}, "resource.agent", "{name}", "{id}"),
            ({"resource": {"tag": "tag:{id}"}}, "resource.tag", "{id}", "{name}"),
            ({"levels": {"read": "{level}"}}, "levels.read", "{level}", "no placeholder"),
            ({"tool": {"resource": "tool:{id}/{tool}"}}, "tool.resource", "{id}", "{agent} and {tool}"),
            ({"tool": {"action": "call:{name}"}}, "tool.action", "{name}", "{agent} and {tool}"),
            ({"resource": {"agent": "agent:{id.__class__}"}}, "resource.agent", "{id.__class__}", "{id}"),
            ({"resource": {"agent": "agent:{}"}}, "resource.agent", "{}", "{id}"),
        ],
    )
    def test_a_placeholder_a_template_does_not_take_names_its_setting(self, names, setting, token, takes):
        with pytest.raises(AKConfigError) as refused:
            _mapping(names)

        assert str(refused.value) == f"authorization.openfga.mapping.{setting} has '{token}', which it does not take; it takes {takes}"

    @pytest.mark.parametrize("template", ["user:{subject", "user:subject}", "user:{{subject}}"], ids=["unclosed", "unopened", "doubled"])
    def test_a_brace_outside_a_placeholder_is_refused_since_it_cannot_be_escaped(self, template):
        with pytest.raises(AKConfigError, match=r"authorization\.openfga\.mapping\.subject\.user has a brace outside a placeholder"):
            _mapping({"subject": {"user": template}})

    def test_all_three_levels_null_leaves_nothing_to_ask(self):
        with pytest.raises(AKConfigError, match=r"authorization\.openfga\.mapping\.levels maps no level"):
            _mapping({"levels": {"read": None, "write": None, "admin": None}})

    def test_an_empty_tool_name_is_refused(self):
        with pytest.raises(AKConfigError, match=r"authorization\.openfga\.mapping\.tool\.names\['refund'\] is empty"):
            _mapping({"tool": {"names": {"refund": ""}}})

    @pytest.mark.parametrize(
        ("names", "where"),
        [({"subjects": {}}, "subjects"), ({"subject": {"team": "team:{name}"}}, "subject.team"), ({"levels": {"owner": "owner"}}, "levels.owner")],
    )
    def test_a_key_the_mapping_does_not_take_is_refused_with_the_section_named(self, names, where):
        with pytest.raises(AKConfigError, match=rf"authorization\.openfga\.mapping is not a usable mapping \({where}: "):
            _mapping(names)

    def test_the_section_named_is_the_one_given(self):
        with pytest.raises(AKConfigError, match=r"^authorization\.mapping\.resource\.agent is empty"):
            AuthorizerMapping({"resource": {"agent": ""}}, "authorization")
