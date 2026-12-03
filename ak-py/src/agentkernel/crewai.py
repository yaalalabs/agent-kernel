import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .framework.crewai import *
from .framework.crewai import __getattr__  # the cost binding, GatewayCrewLLM, loads on first use
