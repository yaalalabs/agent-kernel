"""The platform extras ship what both serverless Lambdas import (#760 Q5).

A static guard over ``pyproject.toml``: the development venv has every extra installed, so an
import test here could not notice a dependency missing from an extra.
"""

import re
import tomllib
from pathlib import Path

import pytest

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
WEBHOOK_EXTRAS = ["slack", "teams", "telegram", "whatsapp", "messenger", "instagram"]


def _requirement_names(extra: str) -> set[str]:
    extras = tomllib.loads(PYPROJECT.read_text())["project"]["optional-dependencies"]
    return {re.split(r"[\s<>=!~\[;]", requirement, maxsplit=1)[0].lower() for requirement in extras[extra]}


@pytest.mark.parametrize("extra", WEBHOOK_EXTRAS)
def test_each_webhook_platform_extra_ships_fastapi(extra):
    assert "fastapi" in _requirement_names(extra)


def test_the_slack_extra_ships_aiohttp():
    assert "aiohttp" in _requirement_names("slack")


def test_the_gmail_extra_stays_fastapi_free():
    assert "fastapi" not in _requirement_names("gmail")


def test_the_a2a_extra_pins_one_exact_sdk_version():
    """#762 D5: an unbounded range is what let 1.x break the import."""
    extras = tomllib.loads(PYPROJECT.read_text())["project"]["optional-dependencies"]

    assert "a2a-sdk[http-server]==1.2.3" in extras["a2a"]


def test_the_a2a_extra_ships_the_server_it_is_served_by():
    """a2a-sdk 1.x's http-server extra dropped fastapi, which 0.3's brought; RESTAPI serves A2A (#762)."""
    assert {"fastapi", "uvicorn"} <= _requirement_names("a2a")


def test_the_pubsub_extra_ships_the_pubsub_client():
    """#886: the pubsub transport imports google-cloud-pubsub, and nothing else installs it."""
    assert "google-cloud-pubsub" in _requirement_names("pubsub")


def test_the_cost_agentgateway_extra_ships_psycopg_and_the_cost_dependencies():
    """It is installed on its own, so it repeats the cost extra's requirements (no extra refers to another)."""
    assert {"psycopg", "httpx", "litellm"} <= _requirement_names("cost-agentgateway")
    assert _requirement_names("cost") <= _requirement_names("cost-agentgateway")


def test_the_cost_agentgateway_extra_repeats_the_cost_pins_exactly():
    """The two copies drift when someone bumps `cost` alone; the whole requirement, bounds included, must match."""
    extras = tomllib.loads(PYPROJECT.read_text())["project"]["optional-dependencies"]
    assert set(extras["cost"]) <= set(extras["cost-agentgateway"])
