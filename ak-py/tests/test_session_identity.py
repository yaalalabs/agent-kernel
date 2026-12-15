"""
Session-level identity publication (spec `docs/specs/603-identity-rbac-registry/`, iteration 2).

Four things are pinned here. The `ak.` cache prefix is reserved: application code can read a
reserved key but cannot set, delete or clear one, which is what makes the published principal
unforgeable and keeps pending HITL decisions from being discarded by a `clear()`. `Session` fronts
the published principal, tool filter and owner through accessors, so no caller spells the keys.
`ToolContext` reads the same accessors. And a paused run records who paused it, so a resume can be
checked against that principal.
"""

import pickle
from unittest.mock import MagicMock

import pytest

from agentkernel.core.base import Session
from agentkernel.core.event import PausedInterruption
from agentkernel.core.model import AccessLevel, Principal, SessionOwner, ToolFilter
from agentkernel.core.paused_run import PausedRunState
from agentkernel.core.runtime import Runtime
from agentkernel.core.tool import ToolContext
from agentkernel.core.util.key_value_cache import KeyValueCache


def _principal(**overrides) -> Principal:
    fields = {"subject": "alice", "provider": "oidc", "namespace": "https://issuer.example"}
    fields.update(overrides)
    return Principal(**fields)


def _owner(**overrides) -> SessionOwner:
    fields = {"subject": "alice", "provider": "oidc", "namespace": "https://issuer.example"}
    fields.update(overrides)
    return SessionOwner(**fields)


class TestReservedCacheKeys:
    def test_an_application_cannot_set_a_reserved_key(self):
        cache = KeyValueCache()
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            cache.set("ak.principal", "forged")
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            cache["ak.principal"] = "forged"
        assert "ak.principal" not in cache

    def test_an_application_cannot_delete_a_reserved_key(self):
        cache = KeyValueCache()
        cache._set_reserved("ak.thing", 1)
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            cache.delete("ak.thing")
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            del cache["ak.thing"]
        assert cache.get("ak.thing") == 1

    def test_update_refuses_a_reserved_key_and_writes_nothing(self):
        cache = KeyValueCache()
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            cache.update({"fine": 1, "ak.bad": 2})
        assert cache.keys() == []

    def test_reads_of_a_reserved_key_stay_open(self):
        cache = KeyValueCache()
        cache._set_reserved("ak.thing", {"a": 1})
        assert cache.get("ak.thing") == {"a": 1}
        assert cache["ak.thing"] == {"a": 1}
        assert cache.has("ak.thing")
        assert "ak.thing" in cache
        assert "ak.thing" in cache.keys()
        assert ("ak.thing", {"a": 1}) in cache.items()

    def test_clear_keeps_reserved_keys(self):
        cache = KeyValueCache()
        cache.set("app", 1)
        cache._set_reserved("ak.thing", 2)
        cache.clear()
        assert cache.keys() == ["ak.thing"]

    def test_clear_all_removes_reserved_keys_too(self):
        cache = KeyValueCache()
        cache.set("app", 1)
        cache._set_reserved("ak.thing", 2)
        cache._clear_all()
        assert len(cache) == 0

    def test_delete_reserved_reports_whether_the_key_existed(self):
        cache = KeyValueCache()
        cache._set_reserved("ak.thing", 2)
        assert cache._delete_reserved("ak.thing") is True
        assert cache._delete_reserved("ak.thing") is False

    def test_a_missing_application_key_is_still_a_key_error_on_del(self):
        with pytest.raises(KeyError):
            del KeyValueCache()["missing"]

    def test_the_empty_key_is_still_refused(self):
        with pytest.raises(ValueError, match="empty"):
            KeyValueCache().set("", 1)


class TestSessionPublication:
    def test_nothing_is_published_outside_a_run(self):
        session = Session("s1")
        assert session.get_principal() is None
        assert session.get_tool_filter() is None
        assert session.get_owner() is None

    def test_publish_then_unpublish(self):
        session = Session("s1")
        principal = _principal()
        tool_filter = ToolFilter(level=AccessLevel.WRITE, allowed=["search"])
        session._publish_run(principal, tool_filter)
        assert session.get_principal() == principal
        assert session.get_tool_filter() == tool_filter
        session._unpublish_run()
        assert session.get_principal() is None
        assert session.get_tool_filter() is None

    def test_publishing_without_a_filter_clears_a_stale_one(self):
        session = Session("s1")
        session._publish_run(_principal(), ToolFilter(level=AccessLevel.READ, allowed=[]))
        session._publish_run(_principal(), None)
        assert session.get_tool_filter() is None

    def test_the_request_id_is_published_and_unpublished_with_the_run(self):
        """#954: the run's request id is published beside the principal and reserved like it."""
        session = Session("s1")
        assert session.get_request_id() is None
        session._publish_run(_principal(), None, "req-1")
        assert session.get_request_id() == "req-1"
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            session.get_volatile_cache().set("ak.request_id", "forged")
        session._unpublish_run()
        assert session.get_request_id() is None

    def test_publishing_without_a_request_id_clears_a_stale_one(self):
        """The realtime pool publishes without an id; an id left by an earlier run must not leak into it."""
        session = Session("s1")
        session._publish_run(_principal(), None, "req-1")
        session._publish_run(_principal(), None)
        assert session.get_request_id() is None

    def test_the_principal_lives_in_the_volatile_cache_only(self):
        session = Session("s1")
        session._publish_run(_principal(), None)
        assert session.get_volatile_cache().get("ak.principal") == _principal()
        assert session.get_non_volatile_cache().get("ak.principal") is None
        assert "ak.principal" not in dict(session.get_all(volatile=False))

    def test_a_run_publication_survives_session_clear(self):
        """A tool that resets the conversation mid-run must not strip the run of its identity: the
        publication is run state, cleared by Runtime's finally, not conversation state."""
        session = Session("s1")
        session._publish_run(_principal(), ToolFilter(level=AccessLevel.WRITE, allowed=["search"]))
        session.get_volatile_cache().set("app-key", 1)
        session.set("openai", {"messages": []})

        session.clear()

        assert session.get_principal() == _principal()
        assert session.get_tool_filter() is not None and session.get_tool_filter().level is AccessLevel.WRITE
        assert session.get_volatile_cache().get("app-key") is None
        assert session.get("openai") is None

    def test_an_application_cannot_forge_or_remove_the_principal(self):
        session = Session("s1")
        session._publish_run(_principal(), None)
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            session.get_volatile_cache().set("ak.principal", _principal(subject="mallory"))
        with pytest.raises(ValueError, match="reserved for Agent Kernel"):
            session.get_volatile_cache().delete("ak.principal")
        session.get_volatile_cache().clear()
        assert session.get_principal() == _principal()


class TestSessionOwner:
    def test_the_first_owner_is_kept(self):
        session = Session("s1")
        session._record_owner(_owner())
        session._record_owner(_owner(subject="bob"))
        assert session.get_owner() == _owner()

    def test_the_owner_is_durable_and_stored_as_plain_data(self):
        """Stored as a dict, like paused runs: a pickled model would carry its class path into every
        persisted session and break a replica on an older release."""
        session = Session("s1")
        session._record_owner(_owner())
        durable = dict(session.get_all(volatile=False))
        assert durable["ak.owner"] == {"subject": "alice", "provider": "oidc", "namespace": "https://issuer.example"}
        restored = Session.from_stored("s1", pickle.loads(pickle.dumps(durable)))  # the path a store rebuilds a session through
        assert restored.get_owner() == _owner()

    def test_the_owner_survives_session_clear(self):
        session = Session("s1")
        session._record_owner(_owner())
        session.set("openai", {"messages": []})
        session.clear()
        assert session.get("openai") is None
        assert session.get_owner() == _owner()

    @pytest.mark.parametrize("record", [None, "garbage"], ids=["null", "garbage"])
    def test_a_stored_record_that_cannot_be_read_is_not_replaced(self, record):
        # Replaced, it would hand the session to whoever ran next; the access gate refuses such a session instead.
        session = Session.from_stored("s1", {"ak.owner": record})

        session._record_owner(_owner())

        assert session.get("ak.owner") == record
        assert session.has_owner_record() and not Session("s2").has_owner_record()

    def test_a_corrupted_owner_reads_as_none(self):
        # Reading stays forgiving; the access gate refuses such a session (test_access_gate).
        session = Session.from_stored("s1", {"ak.owner": "garbage"})
        assert session.get_owner() is None

    def test_what_get_returns_is_a_copy_of_the_record(self):
        # The setters refuse the key, so the record must not be reachable through a read either.
        session = Session("s1")
        session._record_owner(_owner())

        session.get("ak.owner")["subject"] = "mallory"

        assert session.get_owner() == _owner()

    def test_what_get_all_yields_is_a_copy_of_the_record(self):
        session = Session("s1")
        session._record_owner(_owner())

        dict(session.get_all())["ak.owner"]["subject"] = "mallory"
        dict(session.get_all(volatile=False))["ak.owner"]["namespace"] = "https://elsewhere.example"

        assert session.get_owner() == _owner()

    def test_the_caches_are_still_handed_out_live(self):
        # Only the owner record is copied: the caches are objects the application writes through.
        session = Session("s1")

        assert session.get("nv_cache") is session.get_non_volatile_cache()
        assert dict(session.get_all())["v_cache"] is session.get_volatile_cache()


class TestRestoringAStoredSession:
    """`Session.from_stored` is the path a session store rebuilds a session through (#603, spec 10.1): what a store
    persisted holds the owner record and the non-volatile cache, which `set` refuses."""

    def test_it_builds_the_session_with_what_set_refuses(self):
        cache = KeyValueCache()
        cache.set("turn", 4)

        session = Session.from_stored("s1", {"ak.owner": _owner().model_dump(), "nv_cache": cache, "openai": {"messages": ["hi"]}})

        assert isinstance(session, Session) and session.id == "s1"
        assert session.get_owner() == _owner()
        assert session.get_non_volatile_cache().get("turn") == 4
        assert session.get("openai") == {"messages": ["hi"]}

    def test_a_session_in_use_cannot_be_restored_over(self):
        # A constructor, so no public call writes the owner record into a session that already has one.
        session = Session("s1")
        session._record_owner(_owner())

        assert not hasattr(session, "restore")
        assert Session.from_stored("s1", {"ak.owner": {"subject": "mallory", "provider": "oidc", "namespace": None}}) is not session
        assert session.get_owner() == _owner()

    @pytest.mark.parametrize(
        "value",
        [
            "the ticket's owner",
            {"subject": "alice", "provider": "oidc", "namespace": "https://issuer.example"},  # what 0.10.x kept there
        ],
    )
    def test_an_owner_entry_is_the_applications_own_and_no_owner_record(self, value):
        # The record is `ak.owner` alone. A session stored by 0.10.x, which kept it under `owner`, is not carried
        # over: it has no owner until an authenticated run records one.
        session = Session.from_stored("s1", {"owner": value})

        assert session.get_owner() is None
        assert session.get("owner") == value

    def test_an_owner_entry_beside_the_record_changes_nothing(self):
        session = Session.from_stored(
            "s1", {"owner": {"subject": "mallory", "provider": "oidc", "namespace": None}, "ak.owner": _owner().model_dump()}
        )

        assert session.get_owner() == _owner()
        assert session.get("owner") == {"subject": "mallory", "provider": "oidc", "namespace": None}

    def test_the_owner_record_is_copied_in_and_the_caches_stay_live(self):
        # The record is plain data: kept as handed over, changing the store's entries afterwards would change
        # who owns the session, and two sessions built from the same entries would share one record.
        cache = KeyValueCache()
        entries = {"ak.owner": _owner().model_dump(), "nv_cache": cache}

        session = Session.from_stored("s1", entries)
        twin = Session.from_stored("s2", entries)
        entries["ak.owner"]["subject"] = "mallory"

        assert session.get_owner() == _owner() and twin.get_owner() == _owner()
        assert session.get_non_volatile_cache() is cache

    def test_the_entries_handed_over_are_not_changed(self):
        entries = {"ak.owner": _owner().model_dump()}

        Session.from_stored("s1", entries)

        assert entries == {"ak.owner": _owner().model_dump()}


class TestReservedSessionKeys:
    """The owner record and the two caches are the runtime's (#603, spec 10.1): application code reads them through
    the session's accessors and never writes or deletes them, so a key of its own cannot reassign a session, drop
    its owner or replace the cache holding the published principal."""

    RESERVED = ["ak.owner", "ak.anything", "v_cache", "nv_cache"]

    @pytest.mark.parametrize("key", RESERVED)
    def test_set_refuses_a_reserved_key(self, key):
        session = Session("s1")
        session._record_owner(_owner())

        with pytest.raises(ValueError, match=f"'{key}' is reserved"):
            session.set(key, "forged")

        assert session.get_owner() == _owner()
        assert isinstance(session.get_volatile_cache(), KeyValueCache)

    @pytest.mark.parametrize("key", ["ak.owner", "v_cache", "nv_cache"])
    def test_delete_refuses_a_reserved_key(self, key):
        session = Session("s1")
        session._record_owner(_owner())

        with pytest.raises(ValueError, match=f"'{key}' is reserved"):
            session.delete(key)

        assert session.get_owner() == _owner()
        assert isinstance(session.get_non_volatile_cache(), KeyValueCache)

    def test_get_still_reads_them(self):
        session = Session("s1")
        session._record_owner(_owner())

        assert session.get("ak.owner") == _owner().model_dump()
        assert isinstance(session.get("v_cache"), KeyValueCache)

    def test_an_application_key_named_owner_is_its_own(self):
        # The record used to live under "owner": an application keeping, say, a ticket's owner there reassigned the
        # session or, with a value that is not an owner, turned ownership off for good.
        session = Session("s1")
        session._record_owner(_owner())

        session.set("owner", "the ticket's owner")

        assert session.get_owner() == _owner()
        assert session.get("owner") == "the ticket's owner"

    def test_framework_context_is_not_reserved(self):
        session = Session("s1")

        session.set_framework_context({"cart": []})

        assert session.get_framework_context() == {"cart": []}


class TestToolContextIdentity:
    @pytest.fixture
    def session(self):
        return Session("s1")

    @pytest.fixture
    def context(self, session):
        return ToolContext(MagicMock(spec=Runtime), MagicMock(), session, [])

    def test_nothing_outside_a_run(self, context):
        assert context.principal is None
        assert context.access_level is None

    def test_reads_the_published_run(self, session, context):
        session._publish_run(_principal(), ToolFilter(level=AccessLevel.WRITE, allowed=[]))
        assert context.principal == _principal()
        assert context.access_level is AccessLevel.WRITE

    def test_access_level_is_none_without_a_filter(self, session, context):
        session._publish_run(_principal(), None)
        assert context.principal == _principal()
        assert context.access_level is None

    @pytest.mark.parametrize("name, value", [("principal", Principal.anonymous()), ("access_level", AccessLevel.ADMIN)])
    def test_a_tool_cannot_set_who_it_acts_as(self, session, context, name, value):
        session._publish_run(_principal(), ToolFilter(level=AccessLevel.READ, allowed=[]))

        with pytest.raises(AttributeError):
            setattr(context, name, value)

        assert (context.principal, context.access_level) == (_principal(), AccessLevel.READ)


class TestPausedRunIdentity:
    def _pause(self, session: Session):
        return PausedRunState.add(session, agent="a", interruptions=[PausedInterruption(id="i1", kind="tool_call")])

    def test_a_pause_records_who_paused(self):
        session = Session("s1")
        session._publish_run(_principal(), None)
        record = self._pause(session)
        assert (record.subject, record.provider, record.namespace) == ("alice", "oidc", "https://issuer.example")
        stored = PausedRunState.get(session, record.id)
        assert stored is not None and (stored.subject, stored.namespace) == ("alice", "https://issuer.example")

    def test_an_anonymous_run_records_no_subject(self):
        session = Session("s1")
        session._publish_run(Principal.anonymous(), None)
        record = self._pause(session)
        assert (record.subject, record.provider, record.namespace) == (None, None, None)

    def test_a_pause_outside_a_published_run_records_no_subject(self):
        assert self._pause(Session("s1")).subject is None

    def test_pending_decisions_survive_an_application_clearing_the_cache(self):
        session = Session("s1")
        record = self._pause(session)
        session.get_non_volatile_cache().clear()
        assert [r.id for r in PausedRunState.list(session)] == [record.id]
