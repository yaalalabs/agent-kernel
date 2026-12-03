import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.maf import *
from .framework.maf import __getattr__  # the cost binding, GatewayChatClient, loads on first use
