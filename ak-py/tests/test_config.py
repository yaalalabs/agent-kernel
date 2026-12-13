import subprocess
import sys

import pytest
from pydantic import ValidationError

from agentkernel.core.config import (
    AKConfig,
    _A2AConfig,
    _AGUIConfig,
    _AuthorizationConfig,
    _AuthorizerMappingConfig,
    _AuthZENSubjectPropertiesConfig,
    _CredentialDynamoDBConfig,
    _CredentialRedisConfig,
    _CredentialsConfig,
    _CredentialStoreConfig,
    _CredentialValkeyConfig,
    _EngineAuthorizerConfig,
    _ExchangerConfig,
    _ExecutionConfig,
    _GrantConfig,
    _IdentityConfig,
    _IdentityProviderConfig,
    _MCPConfig,
    _RegistryAgentOverlayConfig,
    _RegistryConfig,
    _RegistryDynamoDBConfig,
    _RegistryRedisConfig,
    _RegistryValkeyConfig,
    _ScheduleConfig,
    _SecretConfig,
    _StaticProviderConfig,
    _SubjectMappingConfig,
    _ThreadStoreConfig,
    _ThreadValkeyConfig,
    _ToolPolicyConfig,
)
from agentkernel.core.model import AccessLevel, ExecutionMode
from agentkernel.core.util.factory import AKConfigError


@pytest.fixture(autouse=True)
def reset_config_singleton():
    AKConfig._reset()
    yield
    AKConfig._reset()


def test_config_defaults_no_file(monkeypatch):
    # Ensure no env interference
    monkeypatch.delenv("AK_SESSION_TYPE", raising=False)
    # Point at a nonexistent file so a config.yaml in the CWD can't interfere
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")

    cfg = AKConfig.get()
    assert cfg.session.type == "in_memory"

    # Defaults for nested redis should be None
    assert cfg.session.redis is None


@pytest.mark.usefixtures("tmp_path")
def test_config_yaml_and_env_override(tmp_path, monkeypatch):
    # Write YAML file
    yaml_text = "session:\n" "  type: redis\n" "  redis:\n" "    url: redis://example:6379\n" "    ttl: 120\n" "    prefix: 'ak:test:'\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)

    # Instance created before the yaml file and env overrides are in place gets defaults
    cfg_1 = AKConfig.get()
    assert cfg_1.session.type == "in_memory"
    assert cfg_1.session.redis is None

    # Environment should override nested value, and env_prefix AK_ with nested delimiter _

    monkeypatch.setenv("AK_SESSION__TYPE", "in_memory")
    monkeypatch.setenv("AK_SESSION__REDIS__TTL", "999")

    # Lets point to the file we created and reload
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    cfg_2 = AKConfig()  # object which loads yaml file and env settings

    # file values overridden by env
    assert cfg_2.session.type == "in_memory"
    assert cfg_2.session.redis is not None
    assert cfg_2.session.redis.ttl == 999

    # File-provided values preserved where env not set
    assert cfg_2.session.redis.url == "redis://example:6379"
    assert cfg_2.session.redis.prefix == "ak:test:"

    # Reset the singleton and check the reloaded instance picks up yaml + env
    AKConfig._reset()
    cfg_3 = AKConfig.get()

    # File values overridden by env
    assert cfg_3.session.type == "in_memory"
    assert cfg_3.session.redis is not None
    assert cfg_3.session.redis.ttl == 999

    # File-provided values preserved where env not set
    assert cfg_3.session.redis.url == "redis://example:6379"
    assert cfg_3.session.redis.prefix == "ak:test:"


def test_nested_env_cases(monkeypatch):
    # Set weird env that should not break or set anything

    cfg = AKConfig()
    # All values should remain defaults
    assert cfg.session.type == "in_memory"
    assert cfg.session.redis is None
    assert cfg.api.custom_router_prefix == "/custom"
    assert cfg.a2a.task_store_type == "in_memory"
    assert cfg.mcp.expose_agents is False
    assert cfg.api.enabled_routes.agents is True

    # -------------------------------------------------

    monkeypatch.setenv("AK_SESSION__TYPE", "redis")  # default is in-memory
    monkeypatch.setenv("AK_SESSION__REDIS__TTL", "1000")
    # should be ignored as no double underscore for SESSION module separator. Hence will be taken as 'session_redis_ttl' which does not exist
    monkeypatch.setenv("AK_SESSION_REDIS_TTL", "999")

    # should be ignored SESSION module has no key REDIS_XXX
    monkeypatch.setenv("AK_SESSION__REDIS_XXX", "999")

    monkeypatch.setenv("AK_API__CUSTOM_ROUTER_PREFIX", "/health")  # Should be valid
    monkeypatch.setenv("AK_A2A__TASK_STORE_TYPE", "redis")  # Should be valid
    monkeypatch.setenv("AK_MCP__EXPOSE_AGENTS", "true")  # Should be valid

    monkeypatch.setenv("AK_API__CUSTOM__ROUTER_PREFIX", "/incorrect")  # Should be ignored. No submodule custom in api
    monkeypatch.setenv("AK_API_CUSTOM_ROUTER_PREFIX", "/health")  # Should be ignored

    monkeypatch.setenv("AK_API__ENABLED_ROUTES__AGENTS", "false")  # Default is true. Should be valid

    cfg = AKConfig()
    assert cfg.session.type == "redis"
    assert cfg.session.redis is not None
    assert cfg.session.redis.ttl == 1000  # from double underscore env
    assert cfg.api.custom_router_prefix == "/health"
    assert cfg.a2a.task_store_type == "redis"
    assert cfg.mcp.expose_agents is True
    assert cfg.api.enabled_routes.agents is False


def test_valkey_config_default_none():
    cfg = AKConfig()
    assert cfg.session.valkey is None


def test_valkey_config_yaml_and_env_override(tmp_path, monkeypatch):
    yaml_text = "session:\n" "  type: valkey\n" "  valkey:\n" "    url: valkey://example:6379\n" "    ttl: 120\n" "    prefix: 'ak:test:'\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)

    monkeypatch.setenv("AK_SESSION__TYPE", "valkey")
    monkeypatch.setenv("AK_SESSION__VALKEY__TTL", "999")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    cfg = AKConfig()
    assert cfg.session.type == "valkey"
    assert cfg.session.valkey is not None
    # env overrides file
    assert cfg.session.valkey.ttl == 999
    # file value preserved where env not set
    assert cfg.session.valkey.url == "valkey://example:6379"
    assert cfg.session.valkey.prefix == "ak:test:"


def test_response_store_valkey_config(tmp_path, monkeypatch):
    yaml_text = (
        "execution:\n" "  mode: rest_polling\n" "  response_store:\n" "    type: valkey\n" "    valkey:\n" "      url: valkey://example:6379\n"
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    cfg = AKConfig()
    assert cfg.execution.response_store.type == "valkey"
    assert cfg.execution.response_store.valkey is not None
    assert cfg.execution.response_store.valkey.url == "valkey://example:6379"
    # prefix default is overridden to the response-store default
    assert cfg.execution.response_store.valkey.prefix == "ak:responses:"


def test_session_cache_default():
    cfg = AKConfig()
    assert cfg.session is not None
    assert cfg.session.cache is None


def test_session_cache_env(monkeypatch):
    monkeypatch.setenv("AK_SESSION__CACHE__SIZE", "500")
    cfg = AKConfig()
    assert cfg.session is not None
    assert cfg.session.cache is not None
    assert cfg.session.cache.size == 500


def test_batch_size_default():
    cfg = AKConfig()
    assert cfg.execution.queues.batch_size is None


def test_batch_size_env_override(tmp_path, monkeypatch):
    """A deployment tunes the declared block through env vars; the type stays the config's."""
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("execution:\n" "  queues:\n" "    type: sqs\n")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    monkeypatch.setenv("AK_EXECUTION__QUEUES__BATCH_SIZE", "5")
    cfg = AKConfig()
    assert cfg.execution.queues.type == "sqs"
    assert cfg.execution.queues.batch_size == 5


def test_guardrail_pii_default():
    cfg = AKConfig()
    assert cfg.guardrail.input.pii is True
    assert cfg.guardrail.output.pii is True


def test_guardrail_pii_env_override(monkeypatch):
    monkeypatch.setenv("AK_GUARDRAIL__INPUT__PII", "false")
    monkeypatch.setenv("AK_GUARDRAIL__OUTPUT__PII", "false")
    cfg = AKConfig()
    assert cfg.guardrail.input.pii is False
    assert cfg.guardrail.output.pii is False


def test_config_has_no_test_section(tmp_path, monkeypatch):
    # The test harness configuration moved to AKTestConfig / test-config.yaml
    assert "test" not in AKConfig.model_fields

    # A legacy config.yaml still carrying a test: section loads without error
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("test:\n  mode: fuzzy\nsession:\n  type: in_memory\n")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    cfg = AKConfig()
    assert cfg.session.type == "in_memory"
    assert not hasattr(cfg, "test")


def test_lazy_singleton_identity():
    cfg_1 = AKConfig.get()
    cfg_2 = AKConfig.get()
    assert cfg_1 is cfg_2

    AKConfig._reset()
    cfg_3 = AKConfig.get()
    assert cfg_3 is not cfg_1


def test_thread_valkey_defaults():
    # _ThreadValkeyConfig narrows _ValkeyConfig for thread use: a 30-day TTL and a
    # thread-scoped key prefix, rather than session's 7-day TTL / "ak:sessions:".
    cfg = _ThreadValkeyConfig()
    assert cfg.url == "valkey://localhost:6379"
    assert cfg.ttl == 2592000
    assert cfg.prefix == "ak:thread:"


def test_thread_valkey_absent_by_default():
    # Every thread backend sub-block is opt-in; the store guards on it being None.
    assert _ThreadStoreConfig().valkey is None


def test_thread_type_valkey_from_yaml(tmp_path, monkeypatch):
    yaml_text = "thread:\n" "  type: valkey\n" "  valkey:\n" "    url: valkey://example:6379\n" "    ttl: 120\n" "    prefix: 'ak:t:'\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    AKConfig._reset()

    cfg = AKConfig.get()
    assert cfg.thread.type == "valkey"
    assert cfg.thread.valkey.url == "valkey://example:6379"
    assert cfg.thread.valkey.ttl == 120
    assert cfg.thread.valkey.prefix == "ak:t:"
    # Sibling backends stay unset
    assert cfg.thread.redis is None


def test_schedule_block_absent_by_default(monkeypatch):
    # Absence of the block is the capability-disabled signal, so it must never default to a value.
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")

    assert AKConfig.get().schedule is None


def test_schedule_defaults_make_a_bare_block_usable():
    # A bare 'schedule:' block must work for local development without naming any backend.
    cfg = _ScheduleConfig()
    assert cfg.provider.type == "local"
    assert cfg.store.type == "in_memory"
    assert cfg.agents is None
    # Backend sub-blocks stay opt-in, and schedules never expire by default.
    assert cfg.provider.eventbridge is None
    assert cfg.store.dynamodb is None


def test_schedule_from_yaml(tmp_path, monkeypatch):
    yaml_text = (
        "schedule:\n"
        "  provider:\n"
        "    type: eventbridge\n"
        "    eventbridge:\n"
        "      group_name: ak-schedules\n"
        "      role_arn: arn:aws:iam::123456789012:role/ak-scheduler\n"
        "      queue_arn: arn:aws:sqs:us-east-1:123456789012:ak-input.fifo\n"
        "  store:\n"
        "    type: dynamodb\n"
        "    dynamodb:\n"
        "      table_name: ak-schedules\n"
        "  agents:\n"
        "    - planner\n"
    )
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    AKConfig._reset()

    schedule = AKConfig.get().schedule
    assert schedule is not None
    assert schedule.provider.type == "eventbridge"
    assert schedule.provider.eventbridge.group_name == "ak-schedules"
    assert schedule.provider.eventbridge.queue_arn == "arn:aws:sqs:us-east-1:123456789012:ak-input.fifo"
    assert schedule.store.type == "dynamodb"
    assert schedule.store.dynamodb.table_name == "ak-schedules"
    assert schedule.store.dynamodb.ttl == 0
    assert schedule.agents == ["planner"]


def test_schedule_env_var_materializes_the_block(monkeypatch):
    # Same behavior threads have: any AK_SCHEDULE__* variable enables the capability with
    # defaults for everything it does not name.
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_SCHEDULE__STORE__TYPE", "redis")

    schedule = AKConfig.get().schedule
    assert schedule is not None
    assert schedule.store.type == "redis"
    assert schedule.provider.type == "local"


def test_secret_defaults(monkeypatch):
    # The block is always present and zero-configuration: the env provider with a 5-minute cache.
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")

    secret = AKConfig.get().secret
    assert secret.prefix == ""
    assert secret.provider.type == "env"
    assert secret.cache_ttl == 300
    assert secret.provider.kubernetes.mount_path == "/var/run/secrets/agentkernel"
    # Resolution order is fixed, so there is no manager selector.
    assert "type" not in _SecretConfig.model_fields


def test_secret_env_vars(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_SECRET__PREFIX", "myproduct-dev-agents")
    monkeypatch.setenv("AK_SECRET__PROVIDER__TYPE", "aws_ssm")
    monkeypatch.setenv("AK_SECRET__CACHE_TTL", "0")
    monkeypatch.setenv("AK_SECRET__PROVIDER__KUBERNETES__MOUNT_PATH", "/run/secrets")

    secret = AKConfig.get().secret
    assert secret.prefix == "myproduct-dev-agents"
    assert secret.provider.type == "aws_ssm"
    assert secret.cache_ttl == 0
    assert secret.provider.kubernetes.mount_path == "/run/secrets"


def test_secret_kubernetes_empty_mount_path_keeps_default(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_SECRET__PROVIDER__KUBERNETES__MOUNT_PATH", "")

    assert AKConfig.get().secret.provider.kubernetes.mount_path == "/var/run/secrets/agentkernel"


def test_secret_negative_cache_ttl_rejected(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_SECRET__CACHE_TTL", "-1")

    with pytest.raises(ValidationError):
        AKConfig.get()


def test_import_does_not_load_config(tmp_path):
    # Fresh interpreter so imports are clean; cwd without a config.yaml so the
    # missing-file warning would show up if AKConfig were loaded at import.
    code = (
        "import agentkernel\n"
        "from agentkernel.core.config import AKConfig\n"
        "assert AKConfig._instance is None, 'AKConfig loaded by import agentkernel'\n"
        "from agentkernel.test import Test, AKTestConfig\n"
        "assert AKConfig._instance is None, 'AKConfig loaded by agentkernel.test import'\n"
        "assert AKTestConfig._instance is None, 'AKTestConfig loaded at import'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Could not open yaml settings file" not in result.stdout


def test_queues_transport_defaults(monkeypatch):
    """No queues block at all still runs: the single-process transport is the default topology."""
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    cfg = AKConfig.get()
    assert cfg.execution.queues.type == "in_memory"
    assert cfg.execution.queues.in_memory is None


def test_declared_queues_block_requires_a_transport_type(tmp_path, monkeypatch):
    """The transport is declared, never inferred: a block without a type is a config error."""
    yaml_text = "execution:\n" "  queues:\n" "    input:\n" "      url: https://sqs.test/input\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    AKConfig._reset()
    with pytest.raises(ValidationError, match="execution.queues.type"):
        AKConfig.get()


def test_queues_transport_yaml_and_env(tmp_path, monkeypatch):
    yaml_text = "execution:\n" "  queues:\n" "    type: in_memory\n" "    in_memory:\n" "      ack_wait: 1.5\n" "      dedup_window: 60\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    AKConfig._reset()
    cfg = AKConfig.get()
    assert cfg.execution.queues.type == "in_memory"
    assert cfg.execution.queues.in_memory.ack_wait == 1.5
    assert cfg.execution.queues.in_memory.dedup_window == 60

    # Env var override uses the AK_ double-underscore nesting for the new field
    monkeypatch.setenv("AK_EXECUTION__QUEUES__TYPE", "kafka")
    AKConfig._reset()
    assert AKConfig.get().execution.queues.type == "kafka"


def test_pubsub_block_absent_by_default(monkeypatch):
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    assert AKConfig.get().execution.queues.pubsub is None


def test_pubsub_block_defaults_and_yaml(tmp_path, monkeypatch):
    yaml_text = "execution:\n" "  queues:\n" "    type: pubsub\n" "    pubsub:\n" "      project_id: my-project\n" "      auto_provision: true\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    pubsub = AKConfig.get().execution.queues.pubsub

    assert AKConfig.get().execution.queues.type == "pubsub"
    assert (pubsub.project_id, pubsub.auto_provision) == ("my-project", True)
    assert (pubsub.input_topic, pubsub.input_subscription) == ("agent-input", "agent-input")
    assert (pubsub.output_topic, pubsub.output_subscription) == ("agent-output", "agent-output")
    assert (pubsub.dlq_suffix, pubsub.ack_wait, pubsub.request_timeout) == ("-dlq", 300.0, 10.0)


def test_pubsub_block_from_env_beside_a_declared_type(tmp_path, monkeypatch):
    """Terraform injects only coordinates; the application's config.yaml declares the type (#886)."""
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("execution:\n  queues:\n    type: pubsub\n")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))
    monkeypatch.setenv("AK_EXECUTION__QUEUES__PUBSUB__PROJECT_ID", "env-project")
    monkeypatch.setenv("AK_EXECUTION__QUEUES__PUBSUB__INPUT_TOPIC", "prod-agent-input")
    monkeypatch.setenv("AK_EXECUTION__QUEUES__PUBSUB__DLQ_SUFFIX", "-dead")

    pubsub = AKConfig.get().execution.queues.pubsub

    assert (pubsub.project_id, pubsub.input_topic, pubsub.dlq_suffix) == ("env-project", "prod-agent-input", "-dead")


def test_injected_pubsub_coordinates_without_a_declared_type_fail_at_load(monkeypatch):
    """A deployment cannot pick the transport for the application: the type stays mandatory."""
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
    monkeypatch.setenv("AK_EXECUTION__QUEUES__PUBSUB__INPUT_TOPIC", "prod-agent-input")

    with pytest.raises(ValidationError, match="execution.queues.type"):
        AKConfig.get()


def test_servicebus_queue_block_yaml_and_env(tmp_path, monkeypatch):
    yaml_text = "execution:\n" "  queues:\n" "    type: servicebus\n" "    servicebus:\n" "      ack_wait: 120\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    cfg = AKConfig.get()
    assert cfg.execution.queues.type == "servicebus"
    assert cfg.execution.queues.servicebus.ack_wait == 120
    assert cfg.execution.queues.servicebus.connection_string is None

    monkeypatch.setenv("AK_EXECUTION__QUEUES__SERVICEBUS__ACK_WAIT", "30")
    monkeypatch.setenv("AK_EXECUTION__QUEUES__SERVICEBUS__CONNECTION_STRING", "Endpoint=sb://localhost/;UseDevelopmentEmulator=true")
    AKConfig._reset()
    servicebus = AKConfig.get().execution.queues.servicebus
    assert servicebus.ack_wait == 30
    assert servicebus.connection_string == "Endpoint=sb://localhost/;UseDevelopmentEmulator=true"


def test_queues_block_without_servicebus_leaves_it_unset(tmp_path, monkeypatch):
    """Old YAML loads unchanged: the servicebus block is optional."""
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("execution:\n  queues:\n    type: sqs\n")
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    assert AKConfig.get().execution.queues.servicebus is None


def test_response_store_accepts_in_memory_type(tmp_path, monkeypatch):
    yaml_text = "execution:\n" "  response_store:\n" "    type: in_memory\n"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml_text)
    monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

    AKConfig._reset()
    cfg = AKConfig.get()
    assert cfg.execution.response_store.type == "in_memory"


def test_response_store_accepts_dotted_path_type():
    """The type field takes built-in short names or a BYO dotted path (#541 factory pattern);
    unknown short names fail loudly at store-build time (see test_response_store_in_memory)."""
    from agentkernel.core.config import _ResponseStoreConfig

    assert _ResponseStoreConfig(type="my_pkg.stores.MyResponseStore").type == "my_pkg.stores.MyResponseStore"


def test_every_messaging_platform_accepts_an_outbound_adapter_override():
    """#524: the outbound half is resolved by name, so bring-your-own goes through config."""
    config = AKConfig()
    for platform in ("slack", "whatsapp", "messenger", "instagram", "telegram", "teams", "gmail"):
        assert getattr(config, platform).outbound_adapter == "", platform


def test_the_outbound_adapter_override_binds_from_the_environment(monkeypatch):
    monkeypatch.setenv("AK_SLACK__OUTBOUND_ADAPTER", "my_pkg.adapters.MySlackOutbound")

    assert AKConfig().slack.outbound_adapter == "my_pkg.adapters.MySlackOutbound"


class TestA2UIConfig:
    """The capability's two keys, and the defaults that keep it inert."""

    def test_defaults_to_disabled_for_every_agent(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()

        config = AKConfig.get()

        assert config.a2ui.enabled is False
        assert config.a2ui.agents is None

    def test_reads_the_env_vars(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_A2UI__ENABLED", "true")
        monkeypatch.setenv("AK_A2UI__AGENTS", '["expenses"]')
        AKConfig._reset()

        config = AKConfig.get()

        assert config.a2ui.enabled is True
        assert config.a2ui.agents == ["expenses"]


class TestAttendeeConfig:
    """The ``attendee`` block: empty by default, so nothing changes until an Attendee adapter is built (#1035)."""

    @pytest.fixture(autouse=True)
    def _no_attendee_env(self, monkeypatch, tmp_path):
        # A developer running the example has these exported or in a .env; the tests must read only what they set themselves.
        monkeypatch.chdir(tmp_path)
        for field in ("AGENT", "URL", "PUBLIC_URL", "API_KEY", "WEBHOOK_SECRET"):
            monkeypatch.delenv(f"AK_ATTENDEE__{field}", raising=False)

    def test_defaults_are_all_empty(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        AKConfig._reset()

        block = AKConfig.get().attendee

        assert (block.agent, block.url, block.public_url, block.api_key, block.webhook_secret) == ("", "", "", "", "")

    def test_reads_the_env_vars(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_ATTENDEE__AGENT", "max")
        monkeypatch.setenv("AK_ATTENDEE__URL", "http://attendee:8000")
        monkeypatch.setenv("AK_ATTENDEE__PUBLIC_URL", "https://ak.example.com")
        monkeypatch.setenv("AK_ATTENDEE__API_KEY", "k")
        monkeypatch.setenv("AK_ATTENDEE__WEBHOOK_SECRET", "c2VjcmV0")
        AKConfig._reset()

        block = AKConfig.get().attendee

        assert (block.agent, block.url, block.public_url, block.api_key, block.webhook_secret) == (
            "max",
            "http://attendee:8000",
            "https://ak.example.com",
            "k",
            "c2VjcmV0",
        )

    def test_reads_yaml(self, monkeypatch, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("attendee:\n  agent: max\n  url: http://attendee:8000\n  public_url: https://ak.example.com\n")
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(config_file))
        AKConfig._reset()

        block = AKConfig.get().attendee

        assert (block.agent, block.url, block.public_url, block.api_key) == ("max", "http://attendee:8000", "https://ak.example.com", "")


_MODES = ["rest", "rest_streaming", "rest_polling", "websocket", "websocket_streaming", "realtime"]


class TestExecutionMode:
    """One name per working reply mode; every removed spelling fails at load (#1045)."""

    @pytest.mark.parametrize("mode", _MODES)
    def test_every_name_is_accepted(self, mode):
        assert _ExecutionConfig(mode=mode).mode.value == mode

    @pytest.mark.parametrize(
        "mode, is_websocket, is_delta, is_sse",
        [
            (None, False, False, False),
            ("rest", False, False, False),
            ("rest_streaming", False, True, True),
            ("rest_polling", False, False, False),
            ("websocket", True, False, False),
            ("websocket_streaming", True, True, False),
            # Realtime streams, but has its own runner and delivery, so it is not a streaming mode.
            ("realtime", False, False, False),
        ],
    )
    def test_predicates(self, mode, is_websocket, is_delta, is_sse):
        config = _ExecutionConfig(mode=mode)
        assert config.is_websocket is is_websocket
        assert config.is_delta is is_delta
        assert config.is_sse is is_sse

    def test_env_vars_load_websocket_streaming(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", "websocket_streaming")
        execution = AKConfig.get().execution
        assert execution.mode == ExecutionMode.WEBSOCKET_STREAMING
        assert execution.is_websocket and execution.is_delta

    @pytest.mark.parametrize("removed", sorted(_ExecutionConfig.REMOVED_MODES))
    def test_every_removed_mode_from_yaml_names_its_replacement(self, removed, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(f"execution:\n  mode: {removed}\n")
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        with pytest.raises(AKConfigError) as exc:
            AKConfig.get()

        assert removed in str(exc.value)
        assert _ExecutionConfig.REMOVED_MODES[removed] in str(exc.value)

    @pytest.mark.parametrize("removed", sorted(_ExecutionConfig.REMOVED_MODES))
    def test_every_removed_mode_from_env_names_its_replacement(self, removed, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", removed)

        with pytest.raises(AKConfigError) as exc:
            AKConfig.get()

        assert removed in str(exc.value)
        assert _ExecutionConfig.REMOVED_MODES[removed] in str(exc.value)

    @pytest.mark.parametrize("removed, replacement", [("rest_sync", "rest_streaming"), ("async", "websocket_streaming")])
    def test_an_ambiguous_old_name_offers_both_replacements(self, removed, replacement):
        """`rest_sync` and `async` each meant two things; naming one would silently drop streaming."""
        with pytest.raises(AKConfigError) as exc:
            _ExecutionConfig(mode=removed)

        assert replacement in str(exc.value)

    def test_message_type_from_yaml_is_refused(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text("execution:\n  mode: rest\n  message_type: delta\n")
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        with pytest.raises(AKConfigError) as exc:
            AKConfig.get()

        assert str(exc.value) == _ExecutionConfig.MESSAGE_TYPE_REMOVED_MESSAGE

    def test_message_type_from_the_environment_is_refused(self, monkeypatch):
        """The load-bearing case: the model declares no such field, so only a `before` validator
        sees the key at all. Without this check a stale AK_EXECUTION__MESSAGE_TYPE would be
        dropped in silence and the deployment would quietly change behaviour."""
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_EXECUTION__MODE", "rest")
        monkeypatch.setenv("AK_EXECUTION__MESSAGE_TYPE", "delta")

        with pytest.raises(AKConfigError) as exc:
            AKConfig.get()

        assert str(exc.value) == _ExecutionConfig.MESSAGE_TYPE_REMOVED_MESSAGE

    def test_an_explicitly_null_message_type_is_still_refused(self):
        """The key's presence is what is refused: `message_type:` left empty is still a stale setting."""
        with pytest.raises(AKConfigError):
            _ExecutionConfig(mode="rest", message_type=None)

    def test_message_type_is_reported_before_a_removed_mode(self):
        """A config carrying both is told about the setting that no longer exists: that message
        is the one explaining the new naming."""
        with pytest.raises(AKConfigError) as exc:
            _ExecutionConfig(mode="rest_sync", message_type="delta")

        assert str(exc.value) == _ExecutionConfig.MESSAGE_TYPE_REMOVED_MESSAGE

    def test_a_typo_is_left_to_pydantic_and_lists_every_valid_name(self):
        """Not a removed name, so no migration message: the enum error already names the six."""
        with pytest.raises(ValidationError) as exc:
            _ExecutionConfig(mode="rest_syncc")

        assert all(name in str(exc.value) for name in _MODES)

    def test_uppercase_stream_fails_as_unknown_mode(self):
        with pytest.raises(ValidationError):
            _ExecutionConfig(mode="STREAM")

    def test_execution_mode_has_no_removed_member(self):
        assert {m.value for m in ExecutionMode}.isdisjoint(_ExecutionConfig.REMOVED_MODES)


class TestIdentityConfig:
    """The `identity` block (#603): absent by default, present means configured, and a block that cannot
    authenticate anyone fails at load time rather than on the first request."""

    def test_absent_by_default(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        assert AKConfig.get().identity is None

    def test_a_static_block_parses_from_yaml(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            "identity:\n"
            "  provider:\n"
            "    type: static\n"
            "    static:\n"
            "      principals:\n"
            "        ALICE_TOKEN:\n"
            "          subject: alice\n"
            "          groups: [ops]\n"
            "  role_mapper:\n"
            "    mapping:\n"
            "      ops: [operator]\n"
        )
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        identity = AKConfig.get().identity

        assert identity is not None and identity.provider.type == "static"
        assert identity.provider.static.principals["ALICE_TOKEN"].groups == ["ops"]
        assert identity.provider.static.principals["ALICE_TOKEN"].kind == "user"
        assert identity.role_mapper.type == "mapping" and identity.role_mapper.mapping == {"ops": ["operator"]}

    def test_the_default_provider_is_oidc_and_needs_issuer_and_audience(self):
        assert _IdentityProviderConfig(issuer="https://issuer.example", audience="ak").type == "oidc"
        with pytest.raises(AKConfigError, match="identity.provider.issuer and identity.provider.audience"):
            _IdentityConfig()

    @pytest.mark.parametrize("name", ["cognito", "entra", "firebase", "static"])
    def test_a_named_provider_needs_its_block(self, name):
        with pytest.raises(AKConfigError, match=f"identity.provider.{name}"):
            _IdentityProviderConfig(type=name)

    def test_a_dotted_provider_validates_its_own_settings(self):
        assert _IdentityProviderConfig(type="my.module.Provider").type == "my.module.Provider"

    def test_a_static_block_without_principals_still_parses(self):
        """An empty map parses; StaticIdentityProvider refuses it at construction (test_identity_providers)."""
        assert _IdentityProviderConfig(type="static", static=_StaticProviderConfig()).static.principals == {}

    def test_an_identity_env_var_materializes_the_block_and_fails_fast(self, monkeypatch):
        """Any AK_IDENTITY__* variable creates the block; the default oidc type without an issuer is the intended startup failure."""
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_IDENTITY__PROVIDER__LEEWAY", "10")
        with pytest.raises(AKConfigError, match="identity.provider.issuer"):
            AKConfig.get()

    def test_claim_paths_and_algorithms_default(self):
        provider = _IdentityProviderConfig(issuer="https://issuer.example", audience="ak")
        assert (provider.claims.subject, provider.claims.groups) == ("sub", "groups")
        assert (provider.algorithms, provider.leeway, provider.required_claims) == (["RS256", "ES256"], 30, [])


class TestRegistryConfig:
    """The `registry` block (#603): absent by default (an in-memory registry), a backend selector with its
    connection block, and the per-agent overlay of deployment-owned catalog fields."""

    def test_absent_by_default(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        assert AKConfig.get().registry is None

    def test_a_block_parses_from_yaml_with_its_backend_and_overlay(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            "registry:\n"
            "  type: redis\n"
            "  redis:\n"
            "    url: redis://cache:6379\n"
            "  agents:\n"
            "    support-triage:\n"
            "      version: 1.2.0\n"
            "      description: Triage support tickets\n"
            "      owner: cx-platform\n"
            "      tags: [support]\n"
            "      visibility: internal\n"
            "      surfaces: [rest, agui]\n"
            "      identity:\n"
            "        subject: svc-triage\n"
        )
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        registry = AKConfig.get().registry

        assert (registry.type, registry.redis.url) == ("redis", "redis://cache:6379")
        overlay = registry.agents["support-triage"]
        assert (overlay.version, overlay.description, overlay.owner) == ("1.2.0", "Triage support tickets", "cx-platform")
        assert (overlay.tags, overlay.visibility, overlay.surfaces) == (["support"], "internal", ["rest", "agui"])
        assert overlay.identity.subject == "svc-triage"

    def test_a_bare_block_is_the_in_memory_registry_with_no_overlay(self):
        registry = _RegistryConfig()

        assert registry.type == "in_memory"
        assert (registry.redis, registry.valkey, registry.dynamodb) == (None, None, None)
        assert registry.agents == {}

    def test_the_store_blocks_default_to_the_registry_prefix_and_table_and_never_expire(self):
        # Unlike the session defaults these inherit from: a descriptor that expired would drop a running agent from the catalog.
        assert (_RegistryRedisConfig().prefix, _RegistryRedisConfig().ttl) == ("ak:registry:", 0)
        assert (_RegistryValkeyConfig().prefix, _RegistryValkeyConfig().ttl) == ("ak:registry:", 0)
        assert (_RegistryDynamoDBConfig().table_name, _RegistryDynamoDBConfig().ttl) == ("ak-agent-registry", 0)

    @pytest.mark.parametrize(
        "block, model", [("redis", _RegistryRedisConfig), ("valkey", _RegistryValkeyConfig), ("dynamodb", _RegistryDynamoDBConfig)]
    )
    def test_a_store_block_refuses_a_ttl(self, block, model):
        # Nothing registers a hosted agent again while its process runs, so an expiry would remove running agents
        # from every listing. Refused at load rather than accepted and left to do that.
        with pytest.raises(AKConfigError, match=f"registry.{block}.ttl is not supported"):
            model.model_validate({"ttl": 3600})

        assert model.model_validate({"ttl": 0}).ttl == 0

    def test_a_ttl_set_through_the_environment_fails_at_load(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_REGISTRY__TYPE", "redis")
        monkeypatch.setenv("AK_REGISTRY__REDIS__TTL", "600")

        with pytest.raises(AKConfigError, match="registry.redis.ttl is not supported"):
            AKConfig.get()

    def test_a_key_the_registry_block_does_not_take_is_rejected(self):
        # `agent:` for `agents:` would otherwise drop every per-agent restriction beneath it without a word.
        with pytest.raises(ValueError, match="agent"):
            _RegistryConfig.model_validate({"agent": {"billing": {"surfaces": []}}})

    def test_a_misspelt_registry_key_in_the_environment_fails_at_load(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_REGISTRY__AGENT__BILLING__SURFACES", "[]")

        with pytest.raises(ValueError, match="registry"):
            AKConfig.get()

    def test_an_overlay_entry_sets_nothing_by_default(self):
        assert _RegistryAgentOverlayConfig().model_dump(exclude_none=True) == {}

    def test_an_overlay_key_the_descriptor_does_not_take_is_rejected(self):
        # A misspelt `surfaces` silently ignored would leave an agent on every surface.
        with pytest.raises(ValueError, match="surface"):
            _RegistryAgentOverlayConfig.model_validate({"surface": ["rest"]})

    @pytest.mark.parametrize("field, value", [("visibility", "secret"), ("surfaces", ["grpc"])])
    def test_an_overlay_value_outside_the_descriptors_choices_is_rejected(self, field, value):
        with pytest.raises(ValueError, match=field):
            _RegistryAgentOverlayConfig.model_validate({field: value})

    def test_a_registry_env_var_materializes_the_block(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_REGISTRY__TYPE", "valkey")

        assert AKConfig.get().registry.type == "valkey"


class TestCredentialsConfig:
    """`identity.credentials` (#603, iteration 24): where the inbound credential of a run is kept, encrypted, and
    the exchangers that turn it into tokens for downstream services. Absent, nothing is kept."""

    def test_absent_from_an_identity_block_by_default(self):
        identity = _IdentityConfig.model_validate({"provider": {"type": "static", "static": {"principals": {"ALICE_TOKEN": {"subject": "alice"}}}}})

        assert identity.credentials is None

    def test_a_block_parses_from_yaml_with_its_store_key_and_exchangers(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            "identity:\n"
            "  provider:\n"
            "    type: static\n"
            "    static:\n"
            "      principals:\n"
            "        ALICE_TOKEN: {subject: alice}\n"
            "  credentials:\n"
            "    encryption_key: AK_CREDENTIAL_KEY\n"
            "    inbound_ttl: 120\n"
            "    store:\n"
            "      type: redis\n"
            "      redis:\n"
            "        url: redis://cache:6379\n"
            "    exchangers:\n"
            "      - audience: https://api.billing.example\n"
            "        scopes: [invoices.read]\n"
        )
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        credentials = AKConfig.get().identity.credentials

        assert (credentials.encryption_key, credentials.inbound_ttl) == ("AK_CREDENTIAL_KEY", 120)
        assert (credentials.store.type, credentials.store.redis.url) == ("redis", "redis://cache:6379")
        exchanger = credentials.exchangers[0]
        assert (exchanger.audience, exchanger.type, exchanger.scopes) == ("https://api.billing.example", "passthrough", ["invoices.read"])

    def test_a_bare_block_is_an_in_memory_store_with_no_key_and_no_exchanger(self):
        credentials = _CredentialsConfig()

        assert credentials.store.type == "in_memory"
        assert (credentials.store.redis, credentials.store.valkey, credentials.store.dynamodb) == (None, None, None)
        assert (credentials.encryption_key, credentials.inbound_ttl, credentials.exchangers) == (None, 300, [])

    def test_the_store_blocks_default_to_the_credential_prefix_and_table(self):
        assert (_CredentialRedisConfig().prefix, _CredentialRedisConfig().ttl) == ("ak:cred:", 0)
        assert (_CredentialValkeyConfig().prefix, _CredentialValkeyConfig().ttl) == ("ak:cred:", 0)
        assert (_CredentialDynamoDBConfig().table_name, _CredentialDynamoDBConfig().ttl) == ("ak-credentials", 0)

    @pytest.mark.parametrize(
        "block, model", [("redis", _CredentialRedisConfig), ("valkey", _CredentialValkeyConfig), ("dynamodb", _CredentialDynamoDBConfig)]
    )
    def test_a_store_block_refuses_a_ttl(self, block, model):
        # Each credential expires with the token it holds; a store-wide TTL would keep one past that, or drop it early.
        with pytest.raises(AKConfigError, match=f"identity.credentials.store.{block}.ttl is not supported"):
            model.model_validate({"ttl": 3600})

        assert model.model_validate({"ttl": 0}).ttl == 0

    def test_a_ttl_set_through_the_environment_fails_at_load(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_IDENTITY__PROVIDER__ISSUER", "https://issuer.example/")
        monkeypatch.setenv("AK_IDENTITY__PROVIDER__AUDIENCE", "agents")
        monkeypatch.setenv("AK_IDENTITY__CREDENTIALS__STORE__TYPE", "redis")
        monkeypatch.setenv("AK_IDENTITY__CREDENTIALS__STORE__REDIS__TTL", "600")

        with pytest.raises(AKConfigError, match="identity.credentials.store.redis.ttl is not supported"):
            AKConfig.get()

    def test_a_key_the_credentials_block_does_not_take_is_rejected(self):
        # A misspelt `encryption_key` silently ignored would keep the credentials in plaintext.
        with pytest.raises(ValueError, match="encryption-key"):
            _CredentialsConfig.model_validate({"encryption-key": "AK_CREDENTIAL_KEY"})

    def test_a_bring_your_own_store_keeps_its_own_settings(self):
        store = _CredentialStoreConfig.model_validate({"type": "my_app.stores.VaultCredentialStore", "mount": "kv/ak"})

        assert store.model_extra == {"mount": "kv/ak"}

    def test_an_exchanger_names_its_audience(self):
        with pytest.raises(ValueError, match="audience"):
            _ExchangerConfig.model_validate({"type": "passthrough"})

    def test_a_bring_your_own_exchanger_keeps_its_own_settings(self):
        exchanger = _ExchangerConfig.model_validate({"audience": "https://api.example", "type": "my_app.Exchanger", "realm": "corp"})

        assert exchanger.model_extra == {"realm": "corp"}

    RFC8693 = {"token_endpoint": "https://idp.example/realms/corp/protocol/openid-connect/token"}

    def test_an_rfc8693_exchanger_names_its_token_endpoint_and_defaults_the_rest(self):
        exchanger = _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": self.RFC8693})

        block = exchanger.rfc8693
        assert block.token_endpoint == "https://idp.example/realms/corp/protocol/openid-connect/token"
        # No default client: every agent that exchanges declares its own.
        assert (block.client_id, block.client_secret_key, block.client_auth) == (None, None, "basic")
        assert (block.subject_token_type, block.requested_token_type) == ("urn:ietf:params:oauth:token-type:access_token", None)
        assert block.timeout == 10.0

    def test_an_rfc8693_exchanger_takes_a_default_client_and_how_it_authenticates(self):
        block = _ExchangerConfig.model_validate(
            {
                "audience": "orders-api",
                "type": "RFC8693",
                "rfc8693": {
                    **self.RFC8693,
                    "client_id": "oak-agents",
                    "client_secret_key": "OAK_AGENTS_SECRET",
                    "client_auth": "post",
                    "subject_token_type": "urn:ietf:params:oauth:token-type:id_token",
                    "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "timeout": 3,
                },
            }
        ).rfc8693

        assert (block.client_id, block.client_secret_key, block.client_auth, block.timeout) == ("oak-agents", "OAK_AGENTS_SECRET", "post", 3.0)
        assert block.subject_token_type == "urn:ietf:params:oauth:token-type:id_token"
        assert block.requested_token_type == "urn:ietf:params:oauth:token-type:access_token"

    @pytest.mark.parametrize("entry", [{"type": "rfc8693"}, {"type": "RFC8693"}, {"type": "rfc8693", "rfc8693": None}])
    def test_the_rfc8693_type_requires_its_block(self, entry):
        with pytest.raises(
            AKConfigError,
            match=r"identity\.credentials\.exchangers\[\]: the exchanger for audience 'orders-api' is of type rfc8693 and has no rfc8693 block",
        ):
            _ExchangerConfig.model_validate({"audience": "orders-api", **entry})

    @pytest.mark.parametrize("entry", [{}, {"type": "passthrough"}, {"type": "my_app.Exchanger"}], ids=["no-type", "passthrough", "a-dotted-path"])
    def test_an_rfc8693_block_under_another_type_is_refused(self, entry):
        # With no type the entry is a passthrough: the user's own token would go to the audience, with no word of it.
        named = entry.get("type", "passthrough")
        with pytest.raises(AKConfigError) as refused:
            _ExchangerConfig.model_validate({"audience": "orders-api", "rfc8693": self.RFC8693, **entry})

        assert str(refused.value) == (
            f"identity.credentials.exchangers[]: the exchanger for audience 'orders-api' has an rfc8693 block and is of type {named}; "
            "set its type to rfc8693"
        )

    def test_an_rfc8693_block_requires_the_token_endpoint(self):
        with pytest.raises(ValueError, match=r"rfc8693\.token_endpoint"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {}})

    @pytest.mark.parametrize("key", ["client_secret", "token_url", "audience", "scopes"])
    def test_a_key_the_rfc8693_block_does_not_take_is_rejected(self, key):
        # `client_secret` among them: the secret is named by a key, never written into the configuration.
        with pytest.raises(ValueError, match=rf"rfc8693\.{key}"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {**self.RFC8693, key: "x"}})

    @pytest.mark.parametrize(
        ("client", "said"),
        [
            ({"client_id": "oak-agents"}, "client_id is set and client_secret_key is not"),
            ({"client_secret_key": "OAK_AGENTS_SECRET"}, "client_secret_key is set and client_id is not"),
        ],
        ids=["no-secret", "no-id"],
    )
    def test_half_a_default_client_is_refused(self, client, said):
        with pytest.raises(ValueError, match=f"{said}: the default client is named by both, or by neither"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {**self.RFC8693, **client}})

    @pytest.mark.parametrize("client_auth", ["jwt", "BASIC", ""])
    def test_the_client_authenticates_by_basic_or_by_post(self, client_auth):
        with pytest.raises(ValueError, match=r"rfc8693\.client_auth"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {**self.RFC8693, "client_auth": client_auth}})

    @pytest.mark.parametrize("timeout", [0, -3])
    def test_an_rfc8693_timeout_is_more_than_no_time(self, timeout):
        with pytest.raises(ValueError, match=r"rfc8693\.timeout"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {**self.RFC8693, "timeout": timeout}})

    @pytest.mark.parametrize("field", ["subject_token_type", "requested_token_type", "client_id", "client_secret_key"])
    def test_an_rfc8693_setting_is_never_an_empty_string(self, field):
        with pytest.raises(ValueError, match=rf"rfc8693\.{field}"):
            _ExchangerConfig.model_validate({"audience": "orders-api", "type": "rfc8693", "rfc8693": {**self.RFC8693, field: ""}})

    def test_the_exchanger_type_is_described_by_the_two_that_ship(self):
        description = _ExchangerConfig.model_fields["type"].description

        assert "passthrough" in description and "rfc8693" in description and "dotted path" in description

    def test_an_rfc8693_exchanger_is_read_from_yaml_beside_a_passthrough(self, tmp_path, monkeypatch):
        config = tmp_path / "config.yaml"
        config.write_text(
            "identity:\n"
            "  provider:\n"
            "    type: static\n"
            "    static:\n"
            "      principals:\n"
            "        ALICE_TOKEN: {subject: alice}\n"
            "  credentials:\n"
            "    exchangers:\n"
            "      - audience: https://api.dev.example\n"
            "      - audience: orders-api\n"
            "        type: rfc8693\n"
            "        scopes: [orders.read]\n"
            "        rfc8693:\n"
            "          token_endpoint: https://idp.example/token\n"
            "          client_id: oak-agents\n"
            "          client_secret_key: OAK_AGENTS_SECRET\n"
        )
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(config))

        passthrough, exchange = AKConfig.get().identity.credentials.exchangers

        assert (passthrough.type, passthrough.rfc8693) == ("passthrough", None)
        assert (exchange.type, exchange.scopes, exchange.rfc8693.client_id) == ("rfc8693", ["orders.read"], "oak-agents")

    @pytest.mark.parametrize("ttl", [0, -5])
    def test_the_inbound_ttl_is_a_positive_number_of_seconds(self, ttl):
        with pytest.raises(ValueError, match="inbound_ttl"):
            _CredentialsConfig.model_validate({"inbound_ttl": ttl})


class TestAuthorizationConfig:
    """The `authorization` block (#603): absent by default (nothing is restricted). When present it names the
    authorizer, and each built-in backend keeps its settings in a section of its own: the static backend's
    policy (grants binding subjects to agents at a level, and a per-agent tool policy) is `authorization.static`."""

    def test_absent_by_default(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        assert AKConfig.get().authorization is None

    def test_a_block_parses_from_yaml_with_its_grants_and_tool_policies(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text(
            "authorization:\n"
            "  type: static\n"
            "  static:\n"
            "    grants:\n"
            '      - {subjects: role:admin, agents: "*", level: admin}\n'
            "      - {subjects: [group:support, role:cx-lead], agents: [support-triage, faq], level: write}\n"
            "      - {subjects: authenticated, agents: tag:support, level: read}\n"
            "    tools:\n"
            "      - agent: support-triage\n"
            "        tiers: {lookup_ticket: read, create_ticket: write, refund: admin}\n"
            "        allow: [lookup_ticket, create_ticket, refund]\n"
            "        deny: [delete_ticket]\n"
        )
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        authorization = AKConfig.get().authorization

        assert authorization.type == "static"
        assert [(grant.subjects, grant.agents, grant.level) for grant in authorization.static.grants] == [
            (["role:admin"], ["*"], AccessLevel.ADMIN),
            (["group:support", "role:cx-lead"], ["support-triage", "faq"], AccessLevel.WRITE),
            (["authenticated"], ["tag:support"], AccessLevel.READ),
        ]
        [policy] = authorization.static.tools
        assert policy.agent == "support-triage"
        assert policy.tiers == {"lookup_ticket": AccessLevel.READ, "create_ticket": AccessLevel.WRITE, "refund": AccessLevel.ADMIN}
        assert (policy.allow, policy.deny) == (["lookup_ticket", "create_ticket", "refund"], ["delete_ticket"])

    @pytest.mark.parametrize("block", [{}, {"type": "static"}, {"type": "Static"}, {"static": None}], ids=["bare", "named", "any-case", "null"])
    def test_the_static_type_requires_its_section(self, block):
        # The same rule as an identity provider: the backend the block names is one it can be built for.
        with pytest.raises(AKConfigError, match=r"authorization\.type static requires the authorization\.static block"):
            _AuthorizationConfig.model_validate(block)

    def test_an_empty_static_section_is_a_policy_with_no_grants(self):
        authorization = _AuthorizationConfig.model_validate({"static": {}})

        assert (authorization.type, authorization.static.grants, authorization.static.tools) == ("static", [], [])

    @pytest.mark.parametrize("name", ["cedar", "acme.authz.PolicyServer"])
    def test_another_type_needs_no_static_section(self, name):
        assert _AuthorizationConfig(type=name).static is None

    def test_a_grant_takes_one_subject_or_agent_as_a_bare_string(self):
        grant = _GrantConfig.model_validate({"subjects": "group:support", "agents": "faq", "level": "read"})

        assert (grant.subjects, grant.agents) == (["group:support"], ["faq"])

    def test_a_grant_level_outside_the_three_tiers_is_rejected(self):
        with pytest.raises(ValueError, match="level"):
            _GrantConfig.model_validate({"subjects": "*", "agents": "faq", "level": "owner"})

    def test_a_grant_key_the_model_does_not_take_is_rejected(self):
        # `agent:` for `agents:` must fail where it is written, not leave a grant that names no agent.
        with pytest.raises(ValueError, match="agent"):
            _GrantConfig.model_validate({"subjects": "*", "agent": "faq", "agents": "faq", "level": "read"})

    def test_a_tool_policy_restricts_nothing_until_it_says_so(self):
        policy = _ToolPolicyConfig(agent="support-triage")

        # No allow-list (None) is every tool; an empty one would be none of them.
        assert (policy.tiers, policy.allow, policy.deny) == ({}, None, [])

    def test_a_tool_policy_key_the_model_does_not_take_is_rejected(self):
        # A misspelt `deny` silently ignored would leave the tool callable.
        with pytest.raises(ValueError, match="denied"):
            _ToolPolicyConfig.model_validate({"agent": "support-triage", "denied": ["delete_ticket"]})

    def test_a_tool_tier_outside_the_three_tiers_is_rejected(self):
        with pytest.raises(ValueError, match="tiers"):
            _ToolPolicyConfig.model_validate({"agent": "support-triage", "tiers": {"refund": "owner"}})

    @pytest.mark.parametrize("key", ["grants", "tools", "statc"])
    def test_a_key_the_block_does_not_take_is_rejected_for_a_built_in_backend(self, key):
        # A policy written beside `type`, or under a misspelt `static`, would otherwise be dropped without a word.
        with pytest.raises(
            AKConfigError,
            match=rf"authorization\.{key} is not a setting of the authorization block; it takes type, static, casbin, openfga and authzen",
        ):
            _AuthorizationConfig.model_validate({"type": "static", "static": {}, key: []})

    def test_grants_written_beside_the_type_are_named_before_the_missing_section(self):
        # The flat form is the likely mistake: the error says which key is misplaced, not only that `static` is missing.
        with pytest.raises(AKConfigError, match=r"authorization\.grants is not a setting of the authorization block"):
            _AuthorizationConfig.model_validate({"grants": [{"subjects": "*", "agents": "*", "level": "read"}]})

    @pytest.mark.parametrize("key", ["tool", "grant"])
    def test_a_misspelt_key_of_the_static_section_is_rejected(self, key):
        # `tool:` for `tools:` would otherwise drop every tier and deny list beneath it without a word.
        with pytest.raises(ValueError, match=rf"static\.{key}"):
            _AuthorizationConfig.model_validate({"static": {key: []}})

    def test_a_bring_your_own_authorizer_keeps_the_settings_of_its_own(self):
        authorization = _AuthorizationConfig.model_validate({"type": "acme.authz.PolicyServer", "endpoint": "https://pdp.acme.test"})

        assert authorization.model_extra == {"endpoint": "https://pdp.acme.test"}

    def test_naming_the_static_type_in_the_environment_alone_is_refused(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_AUTHORIZATION__TYPE", "static")

        # A block with no policy at all is refused when it is loaded, in place of denying every agent later.
        with pytest.raises(AKConfigError, match=r"authorization\.type static requires the authorization\.static block"):
            AKConfig.get()

    def test_grants_set_through_the_environment_are_parsed(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_AUTHORIZATION__STATIC__GRANTS", '[{"subjects": "*", "agents": ["faq"], "level": "read"}]')

        [grant] = AKConfig.get().authorization.static.grants

        assert (grant.subjects, grant.agents, grant.level) == (["*"], ["faq"], AccessLevel.READ)

    def test_an_engine_section_takes_the_tool_policy_and_a_mapping_that_is_oaks_names_by_default(self):
        # What every policy engine's section shares (spec 10.2a): with no `mapping`, an engine is asked in OAK's names.
        section = _EngineAuthorizerConfig()

        assert section.tools == []
        assert section.mapping.subject.model_dump() == {
            "everyone": "*",
            "authenticated": "authenticated",
            "user": "user:{subject}",
            "group": "group:{name}",
            "role": "role:{name}",
            "provider": "provider:{name}",
        }
        assert section.mapping.resource.model_dump() == {"agent": "agent:{id}", "tag": "tag:{name}"}
        assert section.mapping.levels.model_dump() == {"read": "read", "write": "write", "admin": "admin"}
        assert section.mapping.tool is None

    def test_a_tool_mapping_takes_its_defaults_once_it_is_present(self):
        mapping = _AuthorizerMappingConfig.model_validate({"tool": {}})

        assert mapping.tool.model_dump() == {"resource": "tool:{agent}/{tool}", "action": "call", "names": {}}

    def test_a_name_of_the_mapping_may_be_null(self):
        # Null is how a mapping says the engine has no such thing: the form is never sent, the level never asked.
        mapping = _AuthorizerMappingConfig.model_validate(
            {"subject": {"everyone": None, "provider": None}, "resource": {"tag": None}, "levels": {"read": None}}
        )

        assert (mapping.subject.everyone, mapping.subject.provider, mapping.resource.tag, mapping.levels.read) == (None, None, None, None)
        assert mapping.subject.user == "user:{subject}"

    def test_an_agent_resource_cannot_be_null(self):
        with pytest.raises(ValueError, match="agent"):
            _AuthorizerMappingConfig.model_validate({"resource": {"agent": None}})

    @pytest.mark.parametrize("selected", ["casbin", "static"])
    def test_a_tool_policy_beside_a_tool_mapping_is_refused_naming_its_section(self, selected):
        # Two deciders for a tool: the deny list would be dropped without a word once the engine is asked. The
        # error names the section, whether or not `type` selects it: a load that fails must say where to look.
        both = {"policy": "policy.csv", "tools": [{"agent": "billing", "deny": ["purge"]}], "mapping": {"tool": {}}}

        with pytest.raises(AKConfigError) as refused:
            _AuthorizationConfig.model_validate({"type": selected, "static": {}, "casbin": both})

        assert str(refused.value) == "authorization.casbin.tools and authorization.casbin.mapping.tool both decide tools; keep one"

    def test_an_empty_tool_policy_beside_a_tool_mapping_is_accepted(self):
        section = _EngineAuthorizerConfig.model_validate({"tools": [], "mapping": {"tool": {"names": {"refund": "payments.refund"}}}})

        assert section.mapping.tool.names == {"refund": "payments.refund"}

    @pytest.mark.parametrize(
        ("mapping", "where"),
        [
            ({"subjects": {}}, "subjects"),
            ({"subject": {"team": "team:{name}"}}, "subject.team"),
            ({"resource": {"tool": "tool:{tool}"}}, "resource.tool"),
            ({"levels": {"owner": "owner"}}, "levels.owner"),
            ({"tool": {"name": {}}}, "tool.name"),
        ],
    )
    def test_a_misspelt_key_of_the_mapping_is_rejected(self, mapping, where):
        with pytest.raises(ValueError, match=rf"mapping\.{where}"):
            _EngineAuthorizerConfig.model_validate({"mapping": mapping})

    def test_a_mapping_under_the_static_section_is_refused(self):
        # The static backend holds its policy in OAK's own terms: there is no other system's names to map to.
        with pytest.raises(ValueError, match=r"static\.mapping"):
            _AuthorizationConfig.model_validate({"static": {"mapping": {}}})

    @pytest.mark.parametrize("block", [{"type": "casbin"}, {"type": "Casbin"}, {"type": "casbin", "casbin": None}, {"type": "casbin", "static": {}}])
    def test_the_casbin_type_requires_its_section(self, block):
        with pytest.raises(AKConfigError, match=r"authorization\.type casbin requires the authorization\.casbin block"):
            _AuthorizationConfig.model_validate(block)

    def test_a_casbin_section_names_its_policy_file_and_takes_the_packaged_model_by_default(self):
        casbin = _AuthorizationConfig.model_validate({"type": "casbin", "casbin": {"policy": "/etc/ak/policy.csv"}}).casbin

        assert (casbin.policy, casbin.model, casbin.tools) == ("/etc/ak/policy.csv", None, [])
        assert casbin.mapping.subject.user == "user:{subject}" and casbin.mapping.tool is None

    def test_a_casbin_section_takes_a_model_a_tool_policy_and_a_mapping(self):
        casbin = _AuthorizationConfig.model_validate(
            {
                "type": "casbin",
                "casbin": {
                    "model": "model.conf",
                    "policy": "policy.csv",
                    "tools": [{"agent": "billing", "deny": ["purge"]}],
                    "mapping": {"subject": {"group": "team:{name}"}, "levels": {"read": "viewer"}},
                },
            }
        ).casbin

        assert (casbin.model, casbin.tools[0].deny) == ("model.conf", ["purge"])
        assert (casbin.mapping.subject.group, casbin.mapping.levels.read) == ("team:{name}", "viewer")

    def test_a_casbin_section_requires_its_policy(self):
        with pytest.raises(ValueError, match=r"casbin\.policy"):
            _AuthorizationConfig.model_validate({"type": "casbin", "casbin": {}})

    @pytest.mark.parametrize("key", ["polcy", "grants", "enforcer"])
    def test_a_key_the_casbin_section_does_not_take_is_rejected(self, key):
        with pytest.raises(ValueError, match=rf"casbin\.{key}"):
            _AuthorizationConfig.model_validate({"type": "casbin", "casbin": {"policy": "policy.csv", key: []}})

    def test_the_casbin_section_refuses_a_tool_policy_beside_a_tool_mapping(self):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.casbin\.tools and authorization\.casbin\.mapping\.tool both decide tools; keep one$"
        ):
            _AuthorizationConfig.model_validate(
                {"type": "casbin", "casbin": {"policy": "policy.csv", "tools": [{"agent": "billing"}], "mapping": {"tool": {}}}}
            )

    def test_a_section_of_a_backend_that_is_not_selected_is_left_alone(self):
        # Kept beside the active one while a deployment moves from one backend to the other.
        authorization = _AuthorizationConfig.model_validate({"type": "static", "static": {}, "casbin": {"policy": "policy.csv"}})

        assert authorization.type == "static" and authorization.casbin.policy == "policy.csv"

    def test_the_casbin_section_is_read_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_AUTHORIZATION__TYPE", "casbin")
        monkeypatch.setenv("AK_AUTHORIZATION__CASBIN__POLICY", "/etc/ak/policy.csv")
        monkeypatch.setenv("AK_AUTHORIZATION__CASBIN__MAPPING__LEVELS__READ", "viewer")

        authorization = AKConfig.get().authorization

        assert (authorization.type, authorization.casbin.policy, authorization.casbin.mapping.levels.read) == (
            "casbin",
            "/etc/ak/policy.csv",
            "viewer",
        )

    OPENFGA = {"api_url": "http://openfga:8080", "store_id": "01JDF0T9Z8Q5X8V4N7K2M6R3WY"}

    @pytest.mark.parametrize(
        "block", [{"type": "openfga"}, {"type": "OpenFGA"}, {"type": "openfga", "openfga": None}, {"type": "openfga", "static": {}}]
    )
    def test_the_openfga_type_requires_its_section(self, block):
        with pytest.raises(AKConfigError, match=r"authorization\.type openfga requires the authorization\.openfga block"):
            _AuthorizationConfig.model_validate(block)

    def test_an_openfga_section_names_the_server_and_the_store_and_defaults_the_rest(self):
        openfga = _AuthorizationConfig.model_validate({"type": "openfga", "openfga": self.OPENFGA}).openfga

        assert (openfga.api_url, openfga.store_id) == ("http://openfga:8080", "01JDF0T9Z8Q5X8V4N7K2M6R3WY")
        assert (openfga.authorization_model_id, openfga.api_token_key) == (None, None)  # the store's latest model, no token
        assert (openfga.timeout, openfga.membership_relation, openfga.tools) == (5.0, "member", [])
        assert openfga.mapping.tool is None

    def test_the_openfga_mapping_changes_the_two_defaults_openfga_cannot_take(self):
        subject = _AuthorizationConfig.model_validate({"type": "openfga", "openfga": self.OPENFGA}).openfga.mapping.subject

        # OpenFGA names an object by type and id, and reaches everyone through a public tuple of its own.
        assert (subject.everyone, subject.authenticated) == (None, "access:authenticated")
        assert subject.model_dump(exclude={"everyone", "authenticated"}) == _SubjectMappingConfig().model_dump(exclude={"everyone", "authenticated"})

    def test_an_openfga_section_takes_a_model_id_a_token_a_tool_policy_and_a_mapping(self):
        openfga = _AuthorizationConfig.model_validate(
            {
                "type": "openfga",
                "openfga": {
                    **self.OPENFGA,
                    "authorization_model_id": "01JDF0T9Z8Q5X8V4N7K2M6R3WZ",
                    "api_token_key": "OPENFGA_API_TOKEN",
                    "timeout": 2,
                    "membership_relation": "belongs",
                    "tools": [{"agent": "billing", "deny": ["purge"]}],
                    "mapping": {"subject": {"group": "team:{name}", "everyone": "segment:all"}, "levels": {"read": "viewer"}},
                },
            }
        ).openfga

        assert (openfga.authorization_model_id, openfga.api_token_key) == ("01JDF0T9Z8Q5X8V4N7K2M6R3WZ", "OPENFGA_API_TOKEN")
        assert (openfga.timeout, openfga.membership_relation, openfga.tools[0].deny) == (2.0, "belongs", ["purge"])
        assert (openfga.mapping.subject.group, openfga.mapping.subject.everyone, openfga.mapping.levels.read) == (
            "team:{name}",
            "segment:all",
            "viewer",
        )
        assert openfga.mapping.subject.authenticated == "access:authenticated"  # a default the section did not replace

    @pytest.mark.parametrize("missing", ["api_url", "store_id"])
    def test_an_openfga_section_requires_the_server_and_the_store(self, missing):
        section = {key: value for key, value in self.OPENFGA.items() if key != missing}

        with pytest.raises(ValueError, match=rf"openfga\.{missing}"):
            _AuthorizationConfig.model_validate({"type": "openfga", "openfga": section})

    @pytest.mark.parametrize("key", ["store", "api_token", "grants", "model"])
    def test_a_key_the_openfga_section_does_not_take_is_rejected(self, key):
        # `api_token` among them: the token is named by a secret, never written into the configuration.
        with pytest.raises(ValueError, match=rf"openfga\.{key}"):
            _AuthorizationConfig.model_validate({"type": "openfga", "openfga": {**self.OPENFGA, key: "x"}})

    @pytest.mark.parametrize("timeout", [0, 0.1, -3])
    def test_an_openfga_timeout_is_more_than_a_tenth_of_a_second(self, timeout):
        with pytest.raises(ValueError, match=r"openfga\.timeout"):
            _AuthorizationConfig.model_validate({"type": "openfga", "openfga": {**self.OPENFGA, "timeout": timeout}})

    def test_the_openfga_section_refuses_a_tool_policy_beside_a_tool_mapping(self):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.openfga\.tools and authorization\.openfga\.mapping\.tool both decide tools; keep one$"
        ):
            _AuthorizationConfig.model_validate(
                {"type": "openfga", "openfga": {**self.OPENFGA, "tools": [{"agent": "billing"}], "mapping": {"tool": {}}}}
            )

    def test_a_key_the_openfga_mapping_does_not_take_is_rejected(self):
        with pytest.raises(ValueError, match=r"openfga\.mapping\.subject\.groups"):
            _AuthorizationConfig.model_validate({"type": "openfga", "openfga": {**self.OPENFGA, "mapping": {"subject": {"groups": "team:{name}"}}}})

    def test_the_openfga_section_is_read_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_AUTHORIZATION__TYPE", "openfga")
        monkeypatch.setenv("AK_AUTHORIZATION__OPENFGA__API_URL", "http://openfga:8080")
        monkeypatch.setenv("AK_AUTHORIZATION__OPENFGA__STORE_ID", "01JDF0T9Z8Q5X8V4N7K2M6R3WY")
        monkeypatch.setenv("AK_AUTHORIZATION__OPENFGA__MAPPING__LEVELS__READ", "viewer")

        authorization = AKConfig.get().authorization

        assert (authorization.type, authorization.openfga.store_id, authorization.openfga.mapping.levels.read) == (
            "openfga",
            "01JDF0T9Z8Q5X8V4N7K2M6R3WY",
            "viewer",
        )
        assert authorization.openfga.mapping.subject.everyone is None

    def test_the_type_is_described_by_every_built_in_and_the_name_still_reserved(self):
        # The description is what the generated configuration reference shows.
        description = _AuthorizationConfig.model_fields["type"].description

        assert all(f" {name}," in description for name in _AuthorizationConfig._SECTIONS)
        assert "cedar is a reserved name, not shipped yet" in description

    AUTHZEN = {"pdp_url": "https://pdp.internal"}

    @pytest.mark.parametrize(
        "block", [{"type": "authzen"}, {"type": "AuthZEN"}, {"type": "authzen", "authzen": None}, {"type": "authzen", "static": {}}]
    )
    def test_the_authzen_type_requires_its_section(self, block):
        with pytest.raises(AKConfigError, match=r"authorization\.type authzen requires the authorization\.authzen block"):
            _AuthorizationConfig.model_validate(block)

    def test_an_authzen_section_names_the_decision_point_and_defaults_the_rest(self):
        authzen = _AuthorizationConfig.model_validate({"type": "authzen", "authzen": self.AUTHZEN}).authzen

        assert (authzen.pdp_url, authzen.token_key) == ("https://pdp.internal", None)  # no token is sent
        assert (authzen.timeout, authzen.batch_size, authzen.tools) == (5.0, 50, [])
        assert authzen.mapping.tool is None
        # Its names are Open Agent Kernel's own: a decision point takes any string for a name a caller goes by.
        assert authzen.mapping.model_dump() == _AuthorizerMappingConfig().model_dump()

    def test_the_subject_properties_default_to_the_names_of_the_facts(self):
        properties = _AuthorizationConfig.model_validate({"type": "authzen", "authzen": self.AUTHZEN}).authzen.subject_properties

        assert properties.model_dump() == {
            "subjects": "subjects",
            "groups": "groups",
            "roles": "roles",
            "provider": "provider",
            "namespace": "namespace",
            "anonymous": "anonymous",
        }

    def test_an_authzen_section_takes_a_token_a_batch_size_property_names_a_tool_policy_and_a_mapping(self):
        authzen = _AuthorizationConfig.model_validate(
            {
                "type": "authzen",
                "authzen": {
                    **self.AUTHZEN,
                    "token_key": "PDP_TOKEN",
                    "timeout": 2,
                    "batch_size": 20,
                    "subject_properties": {"roles": "cerbos.roles", "subjects": None},
                    "tools": [{"agent": "billing", "deny": ["purge"]}],
                    "mapping": {"subject": {"user": "employee:{subject}"}, "levels": {"read": "view"}},
                },
            }
        ).authzen

        assert (authzen.token_key, authzen.timeout, authzen.batch_size) == ("PDP_TOKEN", 2.0, 20)
        assert (authzen.subject_properties.roles, authzen.subject_properties.subjects) == ("cerbos.roles", None)
        assert authzen.subject_properties.groups == "groups"  # a default the section did not replace
        assert (authzen.tools[0].deny, authzen.mapping.subject.user, authzen.mapping.levels.read) == (["purge"], "employee:{subject}", "view")

    def test_an_authzen_section_requires_the_decision_point(self):
        with pytest.raises(ValueError, match=r"authzen\.pdp_url"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {}})

    @pytest.mark.parametrize("key", ["url", "token", "grants", "properties"])
    def test_a_key_the_authzen_section_does_not_take_is_rejected(self, key):
        # `token` among them: the token is named by a secret, never written into the configuration.
        with pytest.raises(ValueError, match=rf"authzen\.{key}"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, key: "x"}})

    @pytest.mark.parametrize("timeout", [0, -3])
    def test_an_authzen_timeout_is_more_than_no_time(self, timeout):
        with pytest.raises(ValueError, match=r"authzen\.timeout"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, "timeout": timeout}})

    @pytest.mark.parametrize("batch_size", [0, -1, 2.5])
    def test_an_authzen_batch_size_is_a_whole_number_of_at_least_one(self, batch_size):
        with pytest.raises(ValueError, match=r"authzen\.batch_size"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, "batch_size": batch_size}})

    def test_a_subject_property_the_section_does_not_have_is_rejected(self):
        with pytest.raises(ValueError, match=r"authzen\.subject_properties\.department"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, "subject_properties": {"department": "dept"}}})

    def test_a_subject_property_with_an_empty_name_is_rejected(self):
        with pytest.raises(ValueError, match=r"authzen\.subject_properties\.roles"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, "subject_properties": {"roles": ""}}})

    def test_two_subject_properties_under_one_name_are_rejected(self):
        with pytest.raises(ValueError, match=r"groups and roles would both be sent as 'memberOf': a property holds one of them"):
            _AuthorizationConfig.model_validate(
                {"type": "authzen", "authzen": {**self.AUTHZEN, "subject_properties": {"groups": "memberOf", "roles": "memberOf"}}}
            )

    def test_subject_properties_left_out_may_be_several(self):
        properties = _AuthZENSubjectPropertiesConfig.model_validate({"groups": None, "roles": None, "namespace": None})

        assert (properties.groups, properties.roles, properties.namespace, properties.provider) == (None, None, None, "provider")

    def test_the_authzen_section_refuses_a_tool_policy_beside_a_tool_mapping(self):
        with pytest.raises(
            AKConfigError, match=r"^authorization\.authzen\.tools and authorization\.authzen\.mapping\.tool both decide tools; keep one$"
        ):
            _AuthorizationConfig.model_validate(
                {"type": "authzen", "authzen": {**self.AUTHZEN, "tools": [{"agent": "billing"}], "mapping": {"tool": {}}}}
            )

    def test_a_key_the_authzen_mapping_does_not_take_is_rejected(self):
        with pytest.raises(ValueError, match=r"authzen\.mapping\.subject\.groups"):
            _AuthorizationConfig.model_validate({"type": "authzen", "authzen": {**self.AUTHZEN, "mapping": {"subject": {"groups": "team:{name}"}}}})

    def test_a_section_of_a_backend_that_is_not_selected_is_left_alone_beside_authzen(self):
        # A deployment moving from one backend to the other keeps both sections for a while.
        authorization = _AuthorizationConfig.model_validate({"type": "static", "static": {}, "authzen": self.AUTHZEN})

        assert (authorization.type, authorization.authzen.pdp_url) == ("static", "https://pdp.internal")

    def test_the_authzen_section_is_read_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_AUTHORIZATION__TYPE", "authzen")
        monkeypatch.setenv("AK_AUTHORIZATION__AUTHZEN__PDP_URL", "https://pdp.internal")
        monkeypatch.setenv("AK_AUTHORIZATION__AUTHZEN__BATCH_SIZE", "25")
        monkeypatch.setenv("AK_AUTHORIZATION__AUTHZEN__SUBJECT_PROPERTIES__ROLES", "cerbos.roles")
        monkeypatch.setenv("AK_AUTHORIZATION__AUTHZEN__MAPPING__LEVELS__READ", "view")

        authorization = AKConfig.get().authorization

        assert (authorization.type, authorization.authzen.pdp_url, authorization.authzen.batch_size) == ("authzen", "https://pdp.internal", 25)
        assert (authorization.authzen.subject_properties.roles, authorization.authzen.mapping.levels.read) == ("cerbos.roles", "view")


class TestRemovedAgentLists:
    """`a2a.agents`, `mcp.agents` and `agui.agents` are gone (#603): an agent's surfaces are part of its
    descriptor. A configuration that still sets one fails at load with where the setting went, rather than
    being ignored and leaving every agent on the surface."""

    @pytest.mark.parametrize("block, model", [("a2a", _A2AConfig), ("mcp", _MCPConfig), ("agui", _AGUIConfig)])
    def test_a_block_that_still_lists_agents_fails_with_the_migration_message(self, block, model):
        with pytest.raises(AKConfigError, match=f"{block}.agents was removed: set registry.agents.<id>.surfaces instead"):
            model.model_validate({"agents": ["triage"]})

    @pytest.mark.parametrize("block, model", [("a2a", _A2AConfig), ("mcp", _MCPConfig), ("agui", _AGUIConfig)])
    def test_the_blocks_no_longer_carry_an_agents_field(self, block, model):
        assert "agents" not in model.model_fields

    def test_a_yaml_file_that_still_sets_one_fails_at_load(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "config.yaml"
        cfg_path.write_text("mcp:\n  enabled: true\n  agents: ['*']\n")
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", str(cfg_path))

        with pytest.raises(AKConfigError, match="mcp.agents was removed"):
            AKConfig.get()

    def test_an_environment_variable_that_still_sets_one_fails_at_load(self, monkeypatch):
        monkeypatch.setenv("AK_CONFIG_PATH_OVERRIDE", "/nonexistent/config.yaml")
        monkeypatch.setenv("AK_A2A__AGENTS", '["triage"]')

        with pytest.raises(AKConfigError, match="a2a.agents was removed"):
            AKConfig.get()

    def test_the_tool_scoping_lists_under_agui_are_untouched(self):
        agui = _AGUIConfig.model_validate({"state": {"enabled": True, "agents": ["a"]}, "client_context": {"agents": ["b"]}})

        assert (agui.state.agents, agui.client_context.agents) == (["a"], ["b"])


@pytest.mark.parametrize("section", ["AK", "SYSTEM"])
def test_logging_level_trace_accepted(monkeypatch, section):
    monkeypatch.setenv(f"AK_LOGGING__{section}__LEVEL", "TRACE")
    cfg = AKConfig()
    assert getattr(cfg.logging, section.lower()).level == "TRACE"


def test_logging_level_unknown_rejected(monkeypatch):
    monkeypatch.setenv("AK_LOGGING__AK__LEVEL", "VERBOSE")
    with pytest.raises(ValidationError):
        AKConfig()
