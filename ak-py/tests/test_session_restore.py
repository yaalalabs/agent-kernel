"""Every session store that rebuilds a session from storage restores the keys the runtime owns (#603, spec 10.1).

`Session.set` refuses the owner record and the two caches, so a store rebuilds through `Session._restore`; one
still calling `set` would fail to load any session that has an owner. Valkey and DynamoDB are covered by their
round trips in `test_sessions_valkey.py` and `test_sessions_dynamodb.py`; the three stores here are driven
through their real `load` over a fake driver, with no service and no SDK client.
"""

import logging
from unittest.mock import MagicMock

import pytest

from agentkernel.core.model import SessionOwner
from agentkernel.core.session.cosmosdb import CosmosDBSessionStore
from agentkernel.core.session.firestore import FirestoreSessionStore
from agentkernel.core.session.redis import RedisSessionStore
from agentkernel.core.session.serde import BinarySerde
from agentkernel.core.util.key_value_cache import KeyValueCache

OWNER = SessionOwner(subject="alice", provider="static", namespace="static")


def _stored() -> dict[str, bytes]:
    """What a store holds for a session that has an owner, a non-volatile cache entry and framework state."""
    cache = KeyValueCache()
    cache.set("turn", 4)
    serde = BinarySerde()
    return {
        "ak.owner": serde.dumps(OWNER.model_dump()),
        "nv_cache": serde.dumps(cache),
        "openai": serde.dumps({"messages": ["hi"]}),
    }


def _redis(stored: dict[str, bytes]) -> RedisSessionStore:
    driver = MagicMock()
    driver.key.side_effect = lambda session_id: f"ak:test:{session_id}"
    driver.exists.return_value = True
    driver.hkeys.return_value = list(stored)
    driver.hget.side_effect = lambda key, field: stored[field]
    return _bare(RedisSessionStore, driver)


def _cosmosdb(stored: dict[str, bytes]) -> CosmosDBSessionStore:
    driver = MagicMock()
    driver.query_sort_keys.return_value = list(stored)
    driver.get.side_effect = lambda session_id, key: stored[key]
    return _bare(CosmosDBSessionStore, driver)


def _firestore(stored: dict[str, bytes]) -> FirestoreSessionStore:
    driver = MagicMock()
    driver.get_all_keys.return_value = list(stored)
    driver.get.side_effect = lambda session_id, key: stored[key]
    return _bare(FirestoreSessionStore, driver)


def _bare(cls, driver):
    """The store without its constructor, which reads configuration and opens a client: only `load` is under test."""
    store = cls.__new__(cls)
    store._log = logging.getLogger("test_session_restore")
    store._serde = BinarySerde()
    store._cache = None
    store._driver = driver
    return store


@pytest.mark.parametrize("build", [_redis, _cosmosdb, _firestore], ids=["redis", "cosmosdb", "firestore"])
def test_a_loaded_session_keeps_its_owner_its_cache_and_its_framework_state(build):
    session = build(_stored()).load("s1", strict=True)

    assert session.get_owner() == OWNER
    assert session.get_non_volatile_cache().get("turn") == 4
    assert session.get("openai") == {"messages": ["hi"]}
