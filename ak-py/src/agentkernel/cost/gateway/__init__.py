"""LLM gateways (#954): the contract every gateway subclasses, and the factory that builds the configured one."""

from .base import GatewayCapabilities, LLMGateway, LLMGatewayFactory

__all__ = ["GatewayCapabilities", "LLMGateway", "LLMGatewayFactory"]
