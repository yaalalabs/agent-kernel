import importlib.metadata
from typing import Any

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .integration import whatsapp as _integration_whatsapp
from .integration.whatsapp import WhatsAppInboundAdapter, WhatsAppOutboundAdapter

__all__ = _integration_whatsapp.__all__


def __getattr__(name: str) -> Any:
    """Delegate to integration.whatsapp's lazy __getattr__ so `from agentkernel.whatsapp import WhatsAppInboundAdapter`
    doesn't import the calling classes (and aiortc/av) of the `whatsapp-calling` extra."""
    return getattr(_integration_whatsapp, name)
