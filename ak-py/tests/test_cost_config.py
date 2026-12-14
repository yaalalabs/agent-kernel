"""The `cost` configuration block (#954): parsed and validated; nothing reads it yet."""

import textwrap

import pytest
from pydantic import ValidationError

from agentkernel.core.config import (
    AKConfig,
    _CostBudgetConfig,
    _CostConfig,
    _CostKeyDynamoDBConfig,
    _CostKeyRedisConfig,
    _CostKeyStoreConfig,
    _CostKeyValkeyConfig,
    _CredentialRedisConfig,
)
from agentkernel.core.util.factory import AKConfigError

GATEWAY = {"type": "litellm", "base_url": "http://litellm:4000"}


@pytest.fixture(autouse=True)
def reset_config_singleton(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    AKConfig._reset()
    yield
    AKConfig._reset()


def test_the_block_is_absent_by_default():
    assert AKConfig.get().cost is None


def test_the_block_is_read_from_yaml(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(textwrap.dedent("""
        cost:
          gateway:
            type: agentgateway
            base_url: http://agentgateway:3000
            admin_url: http://agentgateway:15000
          budget:
            default:
              max_budget: 10
              duration: 720h
            authorizer: my_app.budgets.AdminsOnly
          key_store:
            type: redis
            encryption_key: AK_COST_KEY
            redis:
              url: redis://redis:6379
        """))
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(path))

    cost = AKConfig.get().cost

    assert (cost.gateway.type, cost.gateway.base_url, cost.gateway.admin_url) == (
        "agentgateway",
        "http://agentgateway:3000",
        "http://agentgateway:15000",
    )
    assert (cost.budget.default.max_budget, cost.budget.default.duration) == (10, "720h")
    assert cost.budget.authorizer == "my_app.budgets.AdminsOnly"
    assert (cost.key_store.type, cost.key_store.encryption_key) == ("redis", "AK_COST_KEY")
    assert (cost.key_store.redis.url, cost.key_store.redis.prefix) == ("redis://redis:6379", "ak:cost:key:")


def test_the_block_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("AK_COST__GATEWAY__TYPE", "litellm")
    monkeypatch.setenv("AK_COST__GATEWAY__BASE_URL", "http://litellm:4000")
    monkeypatch.setenv("AK_COST__BUDGET__DEFAULT__MAX_BUDGET", "5")
    monkeypatch.setenv("AK_COST__BUDGET__DEFAULT__DURATION", "30d")
    monkeypatch.setenv("AK_COST__KEY_STORE__TYPE", "dynamodb")
    monkeypatch.setenv("AK_COST__KEY_STORE__DYNAMODB__TABLE_NAME", "my-keys")

    cost = AKConfig.get().cost

    assert (cost.gateway.type, cost.gateway.base_url) == ("litellm", "http://litellm:4000")
    assert (cost.budget.default.max_budget, cost.budget.default.duration) == (5, "30d")
    assert (cost.key_store.type, cost.key_store.dynamodb.table_name) == ("dynamodb", "my-keys")


def test_a_stray_variable_does_not_enable_a_half_configured_block(monkeypatch):
    # An AK_COST__* variable materialises the block, so the gateway fields it then lacks fail the load.
    monkeypatch.setenv("AK_COST__BUDGET__AUTHORIZER", "my_app.budgets.AdminsOnly")

    with pytest.raises(ValidationError, match="gateway"):
        AKConfig.get()


@pytest.mark.parametrize("missing", ["type", "base_url"])
def test_the_gateway_type_and_model_endpoint_are_required(missing):
    gateway = {k: v for k, v in GATEWAY.items() if k != missing}

    with pytest.raises(ValidationError, match=missing):
        _CostConfig.model_validate({"gateway": gateway})


def test_the_defaults():
    cost = _CostConfig.model_validate({"gateway": GATEWAY})

    assert (cost.gateway.admin_url, cost.gateway.admin_key, cost.gateway.admin_key_key) == ("", "", "LLM_GATEWAY_ADMIN_KEY")
    assert (cost.budget.default, cost.budget.authorizer) == (None, None)
    assert (cost.key_store.type, cost.key_store.encryption_key) == ("in_memory", None)
    assert (cost.key_store.redis, cost.key_store.valkey, cost.key_store.dynamodb) == (None, None, None)


def test_the_store_blocks_default_to_the_cost_prefix_and_table():
    assert (_CostKeyRedisConfig().prefix, _CostKeyRedisConfig().ttl) == ("ak:cost:key:", 0)
    assert (_CostKeyValkeyConfig().prefix, _CostKeyValkeyConfig().ttl) == ("ak:cost:key:", 0)
    assert (_CostKeyDynamoDBConfig().table_name, _CostKeyDynamoDBConfig().ttl) == ("ak-cost-keys", 0)


@pytest.mark.parametrize("block, model", [("redis", _CostKeyRedisConfig), ("valkey", _CostKeyValkeyConfig), ("dynamodb", _CostKeyDynamoDBConfig)])
def test_a_key_store_block_refuses_a_ttl_naming_its_own_section(block, model):
    with pytest.raises(AKConfigError, match=f"^cost.key_store.{block}.ttl is not supported: a user's gateway key does not expire"):
        model.model_validate({"ttl": 3600})

    assert model.model_validate({"ttl": 0}).ttl == 0


def test_the_credential_store_keeps_its_own_ttl_message():
    with pytest.raises(AKConfigError) as raised:
        _CredentialRedisConfig.model_validate({"ttl": 3600})

    assert str(raised.value) == (
        "identity.credentials.store.redis.ttl is not supported: each credential expires with the token it holds. Remove the "
        "setting; identity.credentials.inbound_ttl caps how long an inbound credential is kept"
    )


@pytest.mark.parametrize("max_budget", [0, -1])
def test_a_default_budget_must_be_positive(max_budget):
    with pytest.raises(ValidationError, match="max_budget"):
        _CostBudgetConfig.model_validate({"default": {"max_budget": max_budget, "duration": "30d"}})


@pytest.mark.parametrize(
    "block",
    [
        {"gateway": GATEWAY, "enabled": True},
        {"gateway": GATEWAY, "budget": {"max_budget": 10}},
        {"gateway": GATEWAY, "budget": {"default": {"max_budget": 10, "duration": "30d", "currency": "EUR"}}},
    ],
)
def test_a_key_the_block_does_not_take_is_refused(block):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        _CostConfig.model_validate(block)


def test_a_bring_your_own_gateway_and_store_keep_their_own_settings():
    cost = _CostConfig.model_validate(
        {
            "gateway": {**GATEWAY, "type": "my_app.gateways.Portkey", "virtual_key": "vk"},
            "key_store": {"type": "my_app.stores.VaultKeyStore", "mount": "kv/ak"},
        }
    )

    assert cost.gateway.model_extra == {"virtual_key": "vk"}
    assert cost.key_store.model_extra == {"mount": "kv/ak"}
    assert isinstance(cost.key_store, _CostKeyStoreConfig)
