import os
import subprocess
import sys

from ak_bench.hosts.registry import HostRegistry

# The #914 design's "lambda host" table: fetcher names per list, in order
LAMBDA_LISTS = {
    "during_step": ["sqs"],
    "cooldown_checks": ["sqs", "aws.cloudwatch_metric.ConcurrentExecutions"],
    "after_step": [
        "aws.cloudwatch_logs",
        "aws.cloudwatch_metric.ConcurrentExecutions",
        "aws.lambda_insights",
        "aws.lambda_report_memory",
    ],
    "after_all_steps": [],
    "after_teardown": ["aws.cost_explorer"],
}


def test_lambda_host_passes_validate():
    host = HostRegistry.get("lambda")
    assert host.platform == "aws"


def test_lambda_lists_match_the_design():
    fetchers = HostRegistry.get("lambda").fetchers
    assert {name: [f.name for f in getattr(fetchers, name)] for name in LAMBDA_LISTS} == LAMBDA_LISTS
    assert fetchers.cooldown_checks[0].settle_window_s == 60


def test_no_two_fetcher_objects_share_a_name():
    every = HostRegistry.get("lambda").fetchers.all()
    assert len({f.name for f in every}) == len(every)


def test_import_needs_no_region_or_credentials(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env |= {"AWS_CONFIG_FILE": str(tmp_path / "none"), "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "none"), "AWS_EC2_METADATA_DISABLED": "true"}
    code = "from ak_bench.hosts.registry import HostRegistry; HostRegistry.get('lambda')"
    result = subprocess.run([sys.executable, "-c", code], check=False, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
