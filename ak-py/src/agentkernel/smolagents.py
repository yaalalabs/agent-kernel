import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework import smolagents as _framework
from .framework.smolagents import *


def __getattr__(name):
    """Delegate to the framework package's lazy exports (the cost binding)."""
    return getattr(_framework, name)
