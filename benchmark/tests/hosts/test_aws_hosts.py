import os
import subprocess
import sys

import pytest

from ak_bench.hosts.registry import HostRegistry

# The #914 design's "lambda host" table: fetcher names per list, in order
LAMBDA_LISTS = {
    "during_step": ["sqs"],
    "cooldown_checks": ["sqs"],
    "after_step": [],
    "after_all_steps": [
        "aws.cloudwatch_logs",
        "aws.lambda_invocations",
        "aws.lambda_insights",
    ],
    "after_teardown": [],
}

# The #915 spec's "ecs host": fetcher names per list, in order
ECS_LISTS = {
    "during_step": ["aws.ecs_api", "sqs"],
    "cooldown_checks": ["sqs", "aws.ecs_api"],
    "after_step": [],
    "after_all_steps": ["aws.cloudwatch_logs", "aws.ecs_container_insights"],
    "after_teardown": [],
}


def test_lambda_host_passes_validate():
    host = HostRegistry.get("lambda")
    host.fetchers.validate("lambda")
    assert host.platform == "aws"


def test_lambda_lists_match_the_design():
    fetchers = HostRegistry.get("lambda").fetchers
    assert {name: [f.name for f in getattr(fetchers, name)] for name in LAMBDA_LISTS} == LAMBDA_LISTS
    assert fetchers.cooldown_checks[0].settle_window_s == 60


def test_ecs_host_passes_validate():
    host = HostRegistry.get("ecs")
    host.fetchers.validate("ecs")
    assert host.platform == "aws"


def test_ecs_lists_match_the_design():
    fetchers = HostRegistry.get("ecs").fetchers
    assert {name: [f.name for f in getattr(fetchers, name)] for name in ECS_LISTS} == ECS_LISTS
    assert fetchers.cooldown_checks[0].settle_window_s == 60


@pytest.mark.parametrize("host", ["lambda", "ecs"])
def test_no_two_fetcher_objects_share_a_name(host):
    every = HostRegistry.get(host).fetchers.all()
    assert len({f.name for f in every}) == len(every)


def test_import_needs_no_region_or_credentials(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env |= {"AWS_CONFIG_FILE": str(tmp_path / "none"), "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none"), "AWS_EC2_METADATA_DISABLED": "true"}
    code = "from ak_bench.hosts.registry import HostRegistry; HostRegistry.get('lambda'); HostRegistry.get('ecs')"
    result = subprocess.run([sys.executable, "-c", code], check=False, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
