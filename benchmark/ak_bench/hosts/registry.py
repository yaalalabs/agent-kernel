from typing import ClassVar

from ak_bench.errors import BenchConfigError
from ak_bench.hosts import aws
from ak_bench.hosts.host import Host


class HostRegistry:
    """Built-in hosts by name. ecs comes with #915."""

    _BUILTINS: ClassVar[dict[str, Host]] = {**aws.HOSTS}

    @classmethod
    def get(cls, name: str) -> Host:
        """The host. Not validated here: deploy and step validate its fetchers, so a saved deployment can always be torn down."""
        host = cls._BUILTINS.get(name)
        if host is None:
            raise BenchConfigError(f"unknown host '{name}'; built-ins: {', '.join(cls.names()) or '(none)'}")
        return host

    @classmethod
    def names(cls) -> list[str]:
        return list(cls._BUILTINS)
