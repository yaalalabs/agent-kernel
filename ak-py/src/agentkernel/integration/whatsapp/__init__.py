"""
Agent Kernel Integration with WhatsApp

This package contains the Agent Kernel integration implementations for Whats App chats.

The calling classes are lazy exports, so a text-only deployment never imports ``aiortc`` or ``av``
(the ``whatsapp-calling`` extra).
"""

import importlib
import importlib.metadata
from typing import TYPE_CHECKING, Any

from ...core.util.factory import require_extra

try:
    __version__ = importlib.metadata.version("agentkernel")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.1.0"

from .adapter import WhatsAppInboundAdapter, WhatsAppOutboundAdapter

_LAZY_EXPORTS = {
    "WhatsAppCallingEdgeAdapter": ".calling",
    "WhatsAppCallingLifecycleAdapter": ".calling",
    "WhatsAppWebhookRESTRequestHandler": ".calling",
}

__all__ = [
    "WhatsAppInboundAdapter",
    "WhatsAppOutboundAdapter",
    "WhatsAppCallingEdgeAdapter",
    "WhatsAppCallingLifecycleAdapter",
    "WhatsAppWebhookRESTRequestHandler",
]

if TYPE_CHECKING:  # pragma: no cover: static resolution only, preserves laziness at runtime
    from .calling import WhatsAppCallingEdgeAdapter, WhatsAppCallingLifecycleAdapter, WhatsAppWebhookRESTRequestHandler


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    with require_extra("whatsapp-calling", "WhatsApp calling"):
        module = importlib.import_module(module_path, __name__)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(__all__)
