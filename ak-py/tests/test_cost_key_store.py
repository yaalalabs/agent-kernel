"""The user-key store (#954, spec.md "User keys"): UserKeyStoreContract over every backend, and the factory."""

import base64
import hashlib
import logging
import os

import pytest
from boto3.dynamodb.types import Binary

from agentkernel.core.config import _CostKeyDynamoDBConfig, _CostKeyRedisConfig, _CostKeyStoreConfig, _CostKeyValkeyConfig
from agentkernel.core.util.driver.valkey import ValkeyDriver
from agentkernel.core.util.factory import AKConfigError
from agentkernel.cost import (
    DynamoDBUserKeyStore,
    InMemoryUserKeyStore,
    KeyRecord,
    RedisUserKeyStore,
    UserKeyStore,
    UserKeyStoreFactory,
    ValkeyUserKeyStore,
)
from agentkernel.cost.testing import UserKeyStoreContract
from agentkernel.identity.credential.store import CredentialCipher
from agentkernel.identity.errors import CredentialError

KEY_NAME = "AK_COST_KEY"
ALICE = "https://issuer.example|alice"
RECORD = KeyRecord(key="sk-ak-alice-value", alias="ak-alias", active=False)


def _cipher() -> CredentialCipher:
    return CredentialCipher(os.urandom(CredentialCipher.KEY_BYTES))


class _FakeRedisLikeClient:
    """The redis/valkey client commands the user-key store issues, `SET NX` honoured."""

    def __init__(self):
        self.values: dict[str, bytes] = {}
        self.sets: list[dict] = []

    def ping(self) -> bool:
        return True

    def set(self, key: str, value: bytes, ex: int | None = None, nx: bool = False) -> bool:
        self.sets.append({"key": key, "ex": ex, "nx": nx})
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    def getdel(self, key: str) -> bytes | None:
        return self.values.pop(key, None)

    def eval(self, script: str, numkeys: int, key: str, expected: bytes, value: bytes) -> int:
        # The driver's compare-and-swap script, run as the server runs it: in one step.
        self.sets.append({"key": key, "ex": None, "nx": False, "script": True})
        if self.values.get(key) != expected:
            return 0
        self.values[key] = value
        return 1

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.values.pop(key, None)


class _FakeDynamoDBDriver:
    """Stand-in for DynamoDBDriver: one item per user, with the conditional put."""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.reads: list[bool] = []

    def put_if_absent(self, item: dict) -> bool:
        if item["user_key"] in self.items:
            return False
        self.items[item["user_key"]] = dict(item)
        return True

    def put_if_equal(self, item: dict, attribute: str, expected: bytes) -> bool:
        held = self.items.get(item["user_key"])
        if held is None or held[attribute] != expected:
            return False
        self.items[item["user_key"]] = dict(item)
        return True

    def get(self, pk_value: str, sk_value=None, consistent: bool = False) -> dict | None:
        self.reads.append(consistent)
        item = self.items.get(pk_value)
        return None if item is None else dict(item)

    def delete(self, pk_value: str, sk_value=None, return_old: bool = False) -> dict | None:
        item = self.items.pop(pk_value, None)
        return item if return_old else None


# --- the backends -------------------------------------------------------------------------------------


class TestInMemoryUserKeyStore(UserKeyStoreContract):
    @pytest.fixture
    def make_store(self):
        return lambda cipher: InMemoryUserKeyStore(cipher)

    def test_it_is_kept_in_this_process_only(self):
        assert InMemoryUserKeyStore.shared is False

    def test_without_a_key_it_keeps_records_as_they_came_and_says_so(self, caplog):
        with caplog.at_level(logging.WARNING, logger="ak.cost.keys.in_memory"):
            store = InMemoryUserKeyStore(None)
        user = "https://issuer.example|plain"
        store.put_if_absent(user, RECORD)
        try:
            assert store.get(user) == RECORD and store._read(store.store_key(user)) == RECORD.to_plaintext()
            assert "unencrypted" in caplog.text
        finally:
            store.delete(user)


class TestRedisUserKeyStore(UserKeyStoreContract):
    @pytest.fixture
    def client(self) -> _FakeRedisLikeClient:
        return _FakeRedisLikeClient()

    @pytest.fixture
    def make_store(self, client):
        def _make(cipher):
            store = RedisUserKeyStore(url="redis://unused:6379", prefix="ak:cost:key:", cipher=cipher)
            store._driver._client = client  # an established client, so the driver never connects
            return store

        return _make

    def test_a_record_sits_under_the_prefix_by_the_hash_of_the_user_and_never_expires(self, store, client):
        store.put_if_absent(ALICE, RECORD)
        store.mark_active(ALICE, RECORD.key.get_secret_value())
        assert set(client.values) == {f"ak:cost:key:{hashlib.sha256(ALICE.encode()).hexdigest()}"}
        assert [(s["nx"], s["ex"], s.get("script", False)) for s in client.sets] == [(True, None, False), (False, None, True)]

    def test_without_a_key_it_refuses_to_be_built(self):
        with pytest.raises(AKConfigError, match="cost.key_store.encryption_key"):
            RedisUserKeyStore(url="redis://unused:6379", prefix="ak:cost:key:", cipher=None)


class TestValkeyUserKeyStore(UserKeyStoreContract):
    @pytest.fixture
    def make_store(self):
        client = _FakeRedisLikeClient()

        def _make(cipher):
            store = ValkeyUserKeyStore(url="valkey://unused:6379", prefix="ak:cost:key:", cipher=cipher)
            store._driver._client = client
            return store

        return _make

    def test_it_runs_on_the_valkey_driver(self):
        assert isinstance(ValkeyUserKeyStore(url="valkey://unused:6379", prefix="ak:cost:key:", cipher=_cipher())._driver, ValkeyDriver)

    def test_without_a_key_it_refuses_to_be_built(self):
        with pytest.raises(AKConfigError, match="cost.key_store.encryption_key"):
            ValkeyUserKeyStore(url="valkey://unused:6379", prefix="ak:cost:key:", cipher=None)


class TestDynamoDBUserKeyStore(UserKeyStoreContract):
    @pytest.fixture
    def driver(self) -> _FakeDynamoDBDriver:
        return _FakeDynamoDBDriver()

    @pytest.fixture
    def make_store(self, driver):
        def _make(cipher):
            store = DynamoDBUserKeyStore(table_name="ak-cost-keys", cipher=cipher)
            store._driver = driver
            return store

        return _make

    def test_a_record_is_one_item_read_consistently(self, store, driver):
        store.put_if_absent(ALICE, RECORD)
        store.get(ALICE)
        (item,) = driver.items.values()
        assert set(item) == {"user_key", "value"} and item["user_key"] == hashlib.sha256(ALICE.encode()).hexdigest()
        assert driver.reads == [True]

    def test_a_value_boto3_hands_back_as_binary_is_read(self, store, driver):
        store.put_if_absent(ALICE, RECORD)
        (key,) = driver.items
        driver.items[key]["value"] = Binary(driver.items[key]["value"])
        assert store.get(ALICE).key.get_secret_value() == "sk-ak-alice-value"

    def test_it_keys_the_table_by_user_key(self):
        assert DynamoDBUserKeyStore(table_name="ak-cost-keys", cipher=_cipher())._driver._partition_key == "user_key"

    def test_without_a_key_it_refuses_to_be_built(self):
        with pytest.raises(AKConfigError, match="cost.key_store.encryption_key"):
            DynamoDBUserKeyStore(table_name="ak-cost-keys", cipher=None)


class TestPutIfAbsent:
    def test_a_lost_race_whose_winner_is_gone_raises(self):
        class _Vanishing(InMemoryUserKeyStore):
            def _write_if_absent(self, key, data):
                return False  # another process won, then its record was deleted before this read

        with pytest.raises(CredentialError):
            _Vanishing(_cipher()).put_if_absent("https://issuer.example|vanished", RECORD)


# --- the factory --------------------------------------------------------------------------------------


class _VaultUserKeyStore(UserKeyStore):
    """A bring-your-own store, reading a setting of its own from the block."""

    shared = False

    def __init__(self, cipher, vault: str = ""):
        super().__init__(cipher)
        self.vault = vault

    @classmethod
    def from_config(cls, config, cipher):
        return cls(cipher, vault=config.model_extra["vault"])

    def _read(self, key):
        return None

    def _write_if_absent(self, key, data):
        return True

    def _replace_if(self, key, expected, data):
        return False

    def _remove(self, key):
        return None


class _NotAStore:
    pass


class TestUserKeyStoreFactory:
    @pytest.fixture
    def key(self, monkeypatch) -> str:
        monkeypatch.setenv(KEY_NAME, base64.urlsafe_b64encode(os.urandom(32)).decode())
        return KEY_NAME

    def test_the_default_is_the_in_memory_store(self):
        assert isinstance(UserKeyStoreFactory.create(_CostKeyStoreConfig()), InMemoryUserKeyStore)

    def test_with_a_key_the_in_memory_store_encrypts(self, key):
        store = UserKeyStoreFactory.create(_CostKeyStoreConfig(encryption_key=key))
        assert store._cipher is not None

    @pytest.mark.parametrize(
        "type_, block, expected",
        [
            ("redis", {"redis": _CostKeyRedisConfig(url="redis://cache:6379")}, RedisUserKeyStore),
            ("VALKEY", {"valkey": _CostKeyValkeyConfig(url="valkey://cache:6379")}, ValkeyUserKeyStore),
            ("dynamodb", {"dynamodb": _CostKeyDynamoDBConfig()}, DynamoDBUserKeyStore),
        ],
    )
    def test_each_shared_store_is_built_from_its_block(self, key, type_, block, expected):
        assert isinstance(UserKeyStoreFactory.create(_CostKeyStoreConfig(type=type_, encryption_key=key, **block)), expected)

    def test_the_redis_store_takes_the_prefix_of_its_block(self, key):
        store = UserKeyStoreFactory.create(_CostKeyStoreConfig(type="redis", encryption_key=key, redis=_CostKeyRedisConfig(prefix="p:")))
        assert store._driver.key("x") == "p:x"

    @pytest.mark.parametrize("type_", ["redis", "valkey", "dynamodb"])
    def test_a_shared_store_without_its_block_is_a_configuration_error(self, key, type_):
        with pytest.raises(AKConfigError, match=f"cost.key_store.{type_} must be set"):
            UserKeyStoreFactory.create(_CostKeyStoreConfig(type=type_, encryption_key=key))

    def test_a_shared_store_without_an_encryption_key_is_a_configuration_error(self):
        with pytest.raises(AKConfigError, match="cost.key_store.encryption_key"):
            UserKeyStoreFactory.create(_CostKeyStoreConfig(type="dynamodb", dynamodb=_CostKeyDynamoDBConfig()))

    def test_a_missing_secret_names_the_cost_field(self, monkeypatch):
        monkeypatch.delenv(KEY_NAME, raising=False)
        with pytest.raises(AKConfigError, match=f"^cost.key_store.encryption_key: secret '{KEY_NAME}' not found"):
            UserKeyStoreFactory.create(_CostKeyStoreConfig(encryption_key=KEY_NAME))

    def test_an_unknown_short_name_is_a_configuration_error(self):
        with pytest.raises(AKConfigError, match="unknown cost.key_store.type 'mongo'"):
            UserKeyStoreFactory.create(_CostKeyStoreConfig(type="mongo"))

    def test_a_dotted_path_builds_a_store_of_your_own_from_its_block(self):
        store = UserKeyStoreFactory.create(_CostKeyStoreConfig(type=f"{__name__}._VaultUserKeyStore", vault="kv/cost"))
        assert isinstance(store, _VaultUserKeyStore) and store.vault == "kv/cost"

    def test_a_dotted_path_to_something_else_is_a_configuration_error(self):
        with pytest.raises(AKConfigError):
            UserKeyStoreFactory.create(_CostKeyStoreConfig(type=f"{__name__}._NotAStore"))
