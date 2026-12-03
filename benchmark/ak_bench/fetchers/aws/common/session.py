import threading

import boto3
from botocore.client import BaseClient


class AwsClients:
    """boto3 clients per (service, region), made on first use; credentials from the default chain."""

    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], BaseClient] = {}
        self._lock = threading.Lock()

    def get(self, service: str, region: str) -> BaseClient:
        # boto3 clients are thread-safe, sessions are not: one new session per client, made under the lock
        with self._lock:
            key = (service, region)
            if key not in self._clients:
                self._clients[key] = boto3.session.Session().client(service, region_name=region)
            return self._clients[key]
