"""Errors raised by cost management (#954). GatewayError and GatewayAdminError live in core, which must recognise them."""

from ..core.util.error_util import GatewayAdminError


class UnsupportedCapabilityError(Exception):
    """The configured gateway cannot do what was asked, such as filtering usage by request id on LiteLLM."""


class UsageRetrievalError(GatewayAdminError):
    """Reading usage from the gateway failed. Users see GatewayAdminError.MESSAGE; the detail is for logs."""


class GatewayAttributionError(Exception):
    """An LLM call has no run context and no explicit user, so it cannot be attributed and is not sent."""
