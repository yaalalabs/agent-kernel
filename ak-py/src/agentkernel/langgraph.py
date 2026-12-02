import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.langgraph import *
from .framework.langgraph import __getattr__  # the cost binding, GatewayChatLiteLLM, loads on first use
