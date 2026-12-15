import boto3
from botocore.client import BaseClient


def offline_client(service: str) -> BaseClient:
    """A real boto3 client that needs no credentials or network: every call is stubbed with botocore's Stubber."""
    return boto3.client(service, region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="x")


class FakeClients:
    """Stands in for AwsClients: hands out one given client and records the (service, region) asked for."""

    def __init__(self, client: BaseClient | None):
        self.client = client
        self.calls: list[tuple[str, str]] = []

    def get(self, service: str, region: str) -> BaseClient | None:
        self.calls.append((service, region))
        return self.client
