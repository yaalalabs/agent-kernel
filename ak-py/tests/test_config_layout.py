"""Safety net for the ``core/config`` package split (#1063): what ``agentkernel.core.config`` offers must not change.

``snapshots/akconfig_schema.json`` changes only with an intended config change; regenerate it with
``cd ak-py && uv run python tests/test_config_layout.py``. ``snapshots/akconfig_names.txt`` lists the names
``core/config.py`` defined before the split: it is never regenerated, and a new model needs no entry.
"""

import json
from pathlib import Path

import pytest

import agentkernel.core.config as config
from agentkernel.core.config import AKConfig

SNAPSHOTS = Path(__file__).parent / "snapshots"
SCHEMA_SNAPSHOT = SNAPSHOTS / "akconfig_schema.json"


def _schema() -> dict:
    schema = AKConfig.model_json_schema()
    # library_version defaults to the installed package version
    schema["properties"]["library_version"].pop("default")
    return schema


@pytest.fixture(autouse=True)
def reset_config():
    AKConfig._reset()
    yield
    AKConfig._reset()


def test_schema_matches_snapshot():
    assert _schema() == json.loads(SCHEMA_SNAPSHOT.read_text()), "if intended, regenerate: cd ak-py && uv run python tests/test_config_layout.py"


def test_every_frozen_name_still_importable():
    names = (SNAPSHOTS / "akconfig_names.txt").read_text().split()
    assert [name for name in names if not hasattr(config, name)] == []


def test_get_returns_one_instance_and_reset_clears_it(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    first = AKConfig.get()
    assert AKConfig.get() is first
    AKConfig._reset()
    assert AKConfig.get() is not first


if __name__ == "__main__":
    SCHEMA_SNAPSHOT.write_text(json.dumps(_schema(), indent=2, sort_keys=True) + "\n")
