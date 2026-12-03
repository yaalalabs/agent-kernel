import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.smolagents import *
from .framework.smolagents import __getattr__  # the cost binding, GatewayLiteLLMModel, loads on first use
