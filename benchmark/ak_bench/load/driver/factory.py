from typing import ClassVar

from ak_bench.errors import BenchConfigError
from ak_bench.load.driver.base import ClientDriver
from ak_bench.load.driver.ws_complete import WebSocketCompleteDriver


class DriverFactory:
    """Built-in client drivers by Agent Kernel execution mode (`execution.mode`)."""

    BUILTINS: ClassVar[tuple[str, ...]] = ("websocket",)

    @staticmethod
    def driver_class(mode: str) -> type[ClientDriver]:
        if mode == "websocket":
            return WebSocketCompleteDriver
        raise BenchConfigError(f"no client driver for mode {mode}; built-ins: {', '.join(DriverFactory.BUILTINS)}")
