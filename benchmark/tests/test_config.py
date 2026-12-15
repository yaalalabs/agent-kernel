import logging
import os
from pathlib import Path

import pytest
import yaml

from ak_bench.config import BenchConfig, MockAgentConfig
from ak_bench.errors import BenchConfigError
from ak_bench.hosts.registry import HostRegistry

EXAMPLE = Path(__file__).resolve().parent.parent / "ak-bench.example.yaml"
REQUIRED = {"step_run": {"throughput_latency_window_s": 1}, "fetchers": {"default": {"poll_interval_s": 5}}}


@pytest.fixture(autouse=True)
def fresh_config(monkeypatch):
    for name in [n for n in os.environ if n.startswith("AK_BENCH_")]:
        monkeypatch.delenv(name)
    # Recorded here, so the writes in load() are undone after each test.
    monkeypatch.setenv("AK_BENCH_CONFIG_PATH_OVERRIDE", "/nonexistent/ak-bench.yaml")
    BenchConfig._reset()
    yield
    BenchConfig._reset()


def write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "ak-bench.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def load(path: Path) -> BenchConfig:
    os.environ["AK_BENCH_CONFIG_PATH_OVERRIDE"] = str(path)
    BenchConfig._reset()
    return BenchConfig.get()


def test_example_lists_every_key(tmp_path):
    config = load(write(tmp_path, REQUIRED))
    example = yaml.safe_load(EXAMPLE.read_text())

    assert config.hosts is None and config.modes is None and config.mock_agent is None
    assert config.test_types == example["test_types"]
    assert config.load_steps == example["load_steps"]
    # the example may set a run's value in place of a default (its comment names the default), but lists every key
    assert config.step_run.model_dump().keys() == example["step_run"].keys()
    assert config.steady_traffic.model_dump().keys() == example["steady_traffic"].keys()
    assert config.host_settings == {}


def test_example_file_loads():
    config = load(EXAMPLE)
    example = yaml.safe_load(EXAMPLE.read_text())
    assert config.hosts == example["hosts"]
    assert config.mock_agent.delays() == (example["mock_agent"]["min_delay"], example["mock_agent"]["max_delay"])


def test_example_fetcher_keys_fit_the_builtin_hosts():
    # deploy refuses a fetchers.<name> key no built-in host has, so the example must only name their fetchers
    load(EXAMPLE).fetchers.check_names({f.name for name in HostRegistry.names() for f in HostRegistry.get(name).fetchers.all()})


@pytest.mark.parametrize(
    "data, key",
    [
        ({"fetchers": REQUIRED["fetchers"], "step_run": {}}, "step_run.throughput_latency_window_s"),
        ({"step_run": REQUIRED["step_run"], "fetchers": {"sqs": {"poll_interval_s": 5}}}, "fetchers.default.poll_interval_s"),
        ({"step_run": REQUIRED["step_run"], "fetchers": {"default": {}}}, "fetchers.default.poll_interval_s"),
        ({"step_run": REQUIRED["step_run"]}, "fetchers"),
    ],
)
def test_missing_required_key_is_named(tmp_path, data, key):
    with pytest.raises(BenchConfigError, match=key.replace(".", r"\.")):
        load(write(tmp_path, data))


def test_unknown_top_level_key_is_named(tmp_path):
    with pytest.raises(BenchConfigError, match="unknown key.*load_step"):
        load(write(tmp_path, {**REQUIRED, "load_step": [1]}))


def test_unknown_key_is_named(tmp_path):
    data = {**REQUIRED, "step_run": {"throughput_latency_window_s": 1, "befor_window_s": 2}}
    with pytest.raises(BenchConfigError, match=r"step_run\.befor_window_s"):
        load(write(tmp_path, data))


@pytest.mark.parametrize(
    "extra",
    [
        {"load_steps": []},
        {"load_steps": [0]},
        {"load_steps": [1, 1]},
        {"steady_traffic": {"min_send_interval_s": 5, "max_send_interval_s": 1}},
        {"steady_traffic": {"min_send_interval_s": 0}},
        {"steady_traffic": {"load_time_s": 0}},
        {"test_types": ["spike"]},
    ],
)
def test_invalid_values_refused(tmp_path, extra):
    with pytest.raises(BenchConfigError):
        load(write(tmp_path, {**REQUIRED, **extra}))


def test_modes_must_be_agent_kernel_execution_modes(tmp_path):
    assert load(write(tmp_path, {**REQUIRED, "modes": ["websocket", "rest"]})).modes == ["websocket", "rest"]
    with pytest.raises(BenchConfigError, match="unknown mode stream; Agent Kernel execution modes: rest, .*websocket"):
        load(write(tmp_path, {**REQUIRED, "modes": ["websocket", "stream"]}))


def test_cli_refuses_an_unknown_mode(tmp_path, capsys):
    from ak_bench.cli import BenchCli

    for args in (["deploy", "--host", "h", "--mode", "websockt"], ["run", "--mode", "websockt"]):
        with pytest.raises(SystemExit):
            BenchCli().run(["--config", str(write(tmp_path, REQUIRED)), *args])
        assert "invalid choice: 'websockt'" in capsys.readouterr().err


def test_missing_and_invalid_files(tmp_path):
    with pytest.raises(BenchConfigError, match="not found"):
        load(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("step_run: [")
    with pytest.raises(BenchConfigError, match="invalid YAML"):
        load(bad)
    with pytest.raises(BenchConfigError, match="can't read"):
        load(tmp_path)


def test_host_settings_accept_any_key_and_override_max_cooldown():
    config = BenchConfig.model_validate({**REQUIRED, "host_settings": {"lambda": {"anything": "x", "max_cooldown_s": 60}, "ecs": {"other": 1}}})
    assert config.host_settings["lambda"].model_extra == {"anything": "x"}
    assert config.max_cooldown_for("lambda") == 60
    assert config.max_cooldown_for("ecs") == 1800
    assert config.max_cooldown_for("unknown") == 1800


def test_poll_interval_for():
    config = BenchConfig.model_validate({**REQUIRED, "fetchers": {"default": {"poll_interval_s": 5}, "sqs": {"poll_interval_s": 2}}})
    assert config.fetchers.poll_interval_for("sqs") == 2
    assert config.fetchers.poll_interval_for("aws.ecs_api") == 5
    # yaml entry, then the fetcher's own interval, then default
    assert config.fetchers.poll_interval_for("sqs", 60) == 2
    assert config.fetchers.poll_interval_for("aws.ecs_api", 60) == 60


@pytest.mark.parametrize("width", [0, -1, 1e-7])
def test_throughput_latency_window_must_be_positive(width):
    with pytest.raises(ValueError, match="throughput_latency_window_s"):
        BenchConfig.model_validate({**REQUIRED, "step_run": {"throughput_latency_window_s": width}})


def test_old_time_window_key_is_refused_naming_the_new_one():
    with pytest.raises(ValueError, match="time_window_s was renamed to step_run.throughput_latency_window_s"):
        BenchConfig.model_validate({**REQUIRED, "step_run": {"time_window_s": 1, "throughput_latency_window_s": 1}})


def test_poll_interval_0_is_kept_and_below_0_refused():
    config = BenchConfig.model_validate({**REQUIRED, "fetchers": {"default": {"poll_interval_s": 5}, "sqs": {"poll_interval_s": 0}}})
    assert config.fetchers.poll_interval_for("sqs", 60) == 0
    assert config.fetchers.poll_interval_for("aws.ecs_api", 0) == 0  # the fetcher's own 0 is not swapped for the default
    with pytest.raises(ValueError, match="poll_interval_s"):
        BenchConfig.model_validate({**REQUIRED, "fetchers": {"default": {"poll_interval_s": -1}}})


def test_after_all_steps_wait_must_not_be_negative():
    with pytest.raises(ValueError, match="after_all_steps_wait_s"):
        BenchConfig.model_validate({**REQUIRED, "step_run": {"throughput_latency_window_s": 1, "after_all_steps_wait_s": -1}})


def test_check_names_refuses_unknown_name_listing_known():
    config = BenchConfig.model_validate({**REQUIRED, "fetchers": {"default": {"poll_interval_s": 5}, "aws.ecs-api": {"poll_interval_s": 5}}})
    with pytest.raises(BenchConfigError, match=r"fetchers\.aws\.ecs-api: .*known: aws\.ecs_api, sqs"):
        config.fetchers.check_names({"sqs", "aws.ecs_api"})
    config.fetchers.check_names({"aws.ecs-api"})


@pytest.mark.parametrize(
    "block, result",
    [
        ({"min_delay": 1, "max_delay": 5}, (1, 5)),
        ({"min_delay": 2, "max_delay": 2}, (2, 2)),
        ({}, (2, 4)),
        ({"min_delay": 1}, (1, 4)),
    ],
)
def test_mock_agent_delays(block, result):
    assert MockAgentConfig(**block).delays() == result


@pytest.mark.parametrize(
    "block, key",
    [
        ({"min_delay": -1, "max_delay": 1}, "mock_agent.min_delay must not be negative"),
        ({"min_delay": 0, "max_delay": -1}, "mock_agent.max_delay must not be negative"),
        ({"min_delay": 5, "max_delay": 1}, "mock_agent.min_delay .* greater"),
        ({"min_delay": 5}, "mock_agent.min_delay .* greater"),
    ],
)
def test_mock_agent_refusals(block, key):
    with pytest.raises(BenchConfigError, match=key):
        MockAgentConfig(**block).delays()


def test_mock_agent_bad_block_loads(tmp_path):
    # A bad block is a deploy refusal, not a load error: step / plot / post-run must still load the file.
    config = load(write(tmp_path, {**REQUIRED, "mock_agent": {"min_delay": 5}}))
    assert config.mock_agent.min_delay == 5


def test_fast_config(fast_config):
    assert fast_config.step_run.throughput_latency_window_s == 0.1
    assert fast_config.fetchers.poll_interval_for("x") == 0.05


def test_env_vars_override_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AK_BENCH_STEP_RUN__THROUGHPUT_LATENCY_WINDOW_S", "7")
    monkeypatch.setenv("AK_BENCH_LOAD_STEPS", "[2, 4]")
    config = load(write(tmp_path, REQUIRED))
    assert config.step_run.throughput_latency_window_s == 7
    assert config.load_steps == [2, 4]


def test_unrelated_ak_bench_env_vars_are_ignored(tmp_path, monkeypatch):
    # The deploy contract's variables share the prefix; they must not trip extra="forbid".
    monkeypatch.setenv("AK_BENCH_AUTH_SECRET", "s3cret")
    monkeypatch.setenv("AK_BENCH_MOCK_AGENT_MIN_DELAY_S", "1")
    assert load(write(tmp_path, REQUIRED)).mock_agent is None


def test_get_is_a_singleton(tmp_path):
    first = load(write(tmp_path, REQUIRED))
    assert BenchConfig.get() is first


def test_cli_config_flag_sets_the_path(tmp_path):
    from ak_bench.cli import BenchCli

    path = write(tmp_path, REQUIRED)
    # The config loads from --config; the plot is then refused (no deployments) with exit code 1
    assert BenchCli().run(["--config", str(path), "--results-dir", str(tmp_path), "plot", "--run-id", "r"]) == 1
    assert BenchConfig.get().step_run.throughput_latency_window_s
    assert os.environ["AK_BENCH_CONFIG_PATH_OVERRIDE"] == str(path)


def test_repeated_cli_runs_add_one_console_handler(tmp_path):
    from ak_bench.cli import BenchCli

    for _ in range(3):
        BenchCli().run(["--config", str(tmp_path / "missing.yaml"), "--results-dir", str(tmp_path), "plot", "--run-id", "r"])
    assert len(logging.getLogger("ak_bench").handlers) == 1


def test_cli_build_ak_local_flag_reaches_deploy_and_run(tmp_path, monkeypatch):
    from ak_bench.cli import BenchCli

    seen = []
    monkeypatch.setattr("ak_bench.cli.Deploy.execute", lambda self, *args: seen.append(("deploy", args[-1])))
    monkeypatch.setattr("ak_bench.cli.Run.execute", lambda self, *args: seen.append(("run", args[-1])))
    cli, path = BenchCli(), str(write(tmp_path, REQUIRED))
    cli.run(["--config", path, "deploy", "--host", "h", "--mode", "websocket", "--build-ak-local"])
    cli.run(["--config", path, "deploy", "--host", "h", "--mode", "websocket"])
    cli.run(["--config", path, "run", "--build-ak-local"])
    assert seen == [("deploy", True), ("deploy", False), ("run", True)]
