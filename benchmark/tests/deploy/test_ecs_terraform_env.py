import hashlib
import os
import re
import subprocess
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[2] / "app" / "deploy" / "aws" / "ecs" / "websocket"


def source_env(tmp_path, deployment_id):
    """Source terraform_env.sh as deploy.sh does and return the variables it exports."""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "TF_PLUGIN_CACHE_DIR": str(tmp_path / "plugin-cache"),
        "AK_BENCH_OUTPUT": str(tmp_path),
        "AK_BENCH_DEPLOYMENT_ID": deployment_id,
    }
    script = 'source ./terraform_env.sh && echo "$TF_VAR_prefix" && echo "$TF_DATA_DIR"'
    out = subprocess.run(["bash", "-c", script], cwd=FOLDER, env=env, capture_output=True, text=True, check=True).stdout
    prefix, data_dir = out.split()
    return {"prefix": prefix, "data_dir": data_dir}


def test_prefix_is_akb_and_the_ids_sha256(tmp_path):
    deployment_id = "20261127T101500Z-ecs-websocket"
    prefix = source_env(tmp_path, deployment_id)["prefix"]
    assert prefix == "akb-" + hashlib.sha256(deployment_id.encode()).hexdigest()[:12]
    assert len(prefix) == 16
    assert re.fullmatch(r"akb-[0-9a-f]{12}", prefix)


def test_two_ids_give_two_prefixes(tmp_path):
    first = source_env(tmp_path, "20261127T101500Z-ecs-websocket")["prefix"]
    second = source_env(tmp_path, "20261127T101501Z-ecs-websocket")["prefix"]
    assert first != second


def test_terraform_data_dir_is_under_the_deployments_output(tmp_path):
    assert source_env(tmp_path, "20261127T101500Z-ecs-websocket")["data_dir"] == str(tmp_path / "ecs" / "terraform")
