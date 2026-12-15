"""Cost management through an LLM gateway (#954): per-user gateway keys, budgets and usage.

Exports are lazy (same pattern as ``agentkernel.pipeline.ws``), so importing the package never loads the
optional `cost` extra (httpx, litellm, cryptography).
"""

import importlib
from typing import TYPE_CHECKING, Any

_LAZY_EXPORTS = {
    "AttributionResolver": ".attribution",
    "BudgetChangeAuthorizer": ".budget",
    "BudgetChangeRequest": ".handler",
    "BudgetChangeAuthorizerFactory": ".budget",
    "GatewayAttributionError": ".errors",
    "GatewayLiteLLM": ".client",
    "GatewayLiteLLMModule": ".client",
    "UnsupportedCapabilityError": ".errors",
    "UsageRetrievalError": ".errors",
    "AgentgatewayGateway": ".gateway.agentgateway",
    "GatewayCapabilities": ".gateway.base",
    "LLMGateway": ".gateway.base",
    "LLMGatewayFactory": ".gateway.base",
    "LiteLLMGateway": ".gateway.litellm",
    "DynamoDBUserKeyStore": ".keys.dynamodb",
    "InMemoryUserKeyStore": ".keys.in_memory",
    "UserKeyManager": ".keys.manager",
    "RedisUserKeyStore": ".keys.redis",
    "UserKeyStore": ".keys.store",
    "UserKeyStoreFactory": ".keys.store",
    "ValkeyUserKeyStore": ".keys.valkey",
    "Attribution": ".model",
    "Budget": ".model",
    "BudgetChange": ".model",
    "CostRESTRequestHandler": ".handler",
    "CostManager": ".manager",
    "KeyRecord": ".model",
    "ModelUsage": ".model",
    "UsageCursor": ".model",
    "UsageQuery": ".model",
    "UsageReport": ".model",
    "UserKey": ".model",
}

__all__ = sorted(_LAZY_EXPORTS)

if TYPE_CHECKING:  # pragma: no cover: static resolution only, preserves laziness at runtime
    from .attribution import AttributionResolver
    from .budget import BudgetChangeAuthorizer, BudgetChangeAuthorizerFactory
    from .client import GatewayLiteLLM, GatewayLiteLLMModule
    from .errors import GatewayAttributionError, UnsupportedCapabilityError, UsageRetrievalError
    from .gateway.agentgateway import AgentgatewayGateway
    from .gateway.base import GatewayCapabilities, LLMGateway, LLMGatewayFactory
    from .gateway.litellm import LiteLLMGateway
    from .handler import BudgetChangeRequest, CostRESTRequestHandler
    from .keys.dynamodb import DynamoDBUserKeyStore
    from .keys.in_memory import InMemoryUserKeyStore
    from .keys.manager import UserKeyManager
    from .keys.redis import RedisUserKeyStore
    from .keys.store import UserKeyStore, UserKeyStoreFactory
    from .keys.valkey import ValkeyUserKeyStore
    from .manager import CostManager
    from .model import Attribution, Budget, BudgetChange, KeyRecord, ModelUsage, UsageCursor, UsageQuery, UsageReport, UserKey


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_path, __name__)
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(__all__)
