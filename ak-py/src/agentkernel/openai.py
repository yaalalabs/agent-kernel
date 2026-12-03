import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.openai import *
from .framework.openai import __getattr__  # the cost binding, GatewayLitellmModel, loads on first use
