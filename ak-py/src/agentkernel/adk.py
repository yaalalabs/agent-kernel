import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.adk import *
from .framework.adk import __getattr__  # the cost binding, GatewayLiteLLMClient, loads on first use
