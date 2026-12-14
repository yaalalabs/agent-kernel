import pytest


@pytest.fixture(autouse=True)
def _no_aws_profile(monkeypatch):
    """Offline clients ignore the dev shell's AWS profile: one that doesn't exist would fail client creation.

    Dummy keys end the credential lookup at the environment, so making a client never calls the EC2 metadata endpoint.
    """
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
