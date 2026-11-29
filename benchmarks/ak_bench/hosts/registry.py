from typing import ClassVar

from ak_bench.errors import BenchConfigError
from ak_bench.hosts import aws
from ak_bench.hosts.host import Host


class HostRegistry:
    """Built-in hosts by name. ecs comes with #915."""

    _BUILTINS: ClassVar[dict[str, Host]] = {**aws.HOSTS}

    @classmethod
    def get(cls, name: str) -> Host:
        """The host, with its fetcher lists validated."""
        host = cls._BUILTINS.get(name)
        if host is None:
            raise BenchConfigError(f"unknown host '{name}'; built-ins: {', '.join(cls.names()) or '(none)'}")
        host.fetchers.validate(name)
        return host

    @classmethod
    def names(cls) -> list[str]:
        return list(cls._BUILTINS)
