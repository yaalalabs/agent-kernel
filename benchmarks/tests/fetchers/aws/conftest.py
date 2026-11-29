import pytest


@pytest.fixture(autouse=True)
def _no_aws_profile(monkeypatch):
    """Offline clients ignore the dev shell's AWS profile: one that doesn't exist would fail client creation."""
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
