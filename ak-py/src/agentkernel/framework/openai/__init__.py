"""
Agent Kernel support for OpenAI Agents SDK.

This package contains Agent Kernel support for agents built with OpenAI Agents SDK.
It provides the necessary classes and methods to integrate OpenAI agents into the Agent Kernel
framework, allowing for seamless interaction and execution of OpenAI based agents.
"""

import importlib.metadata

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .openai import OpenAIModule, OpenAIRealtimeRunner, OpenAIToolBuilder


def __getattr__(name):
    """The cost binding loads on first use, so importing the adapter never loads cost management or litellm."""
    if name == "GatewayLitellmModel":
        from .cost import GatewayLitellmModel

        return GatewayLitellmModel
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
