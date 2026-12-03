"""Identity for Agent Kernel: who a request acts as, the roles that follow from it, and what it may do.

Names resolve lazily through the PEP 562 ``__getattr__`` below, the ``agentkernel.knowledgebase``
pattern, so that ``import agentkernel.identity`` costs one module import and pulls no optional SDK:
the OIDC family's JWT and HTTP dependencies (the ``auth`` extra) load only when a provider needs them.

The contract suites live in ``agentkernel.identity.provider.testing``,
``agentkernel.identity.authz.testing`` and ``agentkernel.identity.credential.testing`` and are imported
explicitly from test code (they depend on pytest), so they are deliberately not re-exported.
"""

import importlib
from typing import TYPE_CHECKING, Any

# name -> submodule providing it, resolved lazily by __getattr__.
_LAZY_EXPORTS = {
    "AuthenticationError": ".errors",
    "AuthorizerError": ".errors",
    "CredentialError": ".errors",
    "CredentialCipher": ".credential.store",
    "CredentialStore": ".credential.store",
    "CredentialStoreFactory": ".credential.store",
    "InMemoryCredentialStore": ".credential.in_memory",
    "CredentialManager": ".credential.manager",
    "CredentialBroker": ".credential.broker",
    "TokenExchanger": ".credential.exchange",
    "IssuedToken": ".credential.exchange",
    "PassthroughTokenExchanger": ".credential.exchange",
    "RFC8693TokenExchanger": ".credential.rfc8693",
    "TokenExchangerFactory": ".credential.exchange",
    "IdentityProvider": ".provider.base",
    "RequestContext": ".provider.base",
    "IdentityProviderFactory": ".provider.factory",
    "RequestAuthenticator": ".provider.request",
    "StaticIdentityProvider": ".provider.static",
    "OIDCIdentityProvider": ".provider.oidc",
    "JWKSCache": ".provider.oidc",
    "CognitoIdentityProvider": ".provider.cognito",
    "EntraIdentityProvider": ".provider.entra",
    "FirebaseIdentityProvider": ".provider.firebase",
    "RoleMapper": ".provider.roles",
    "MappingRoleMapper": ".provider.roles",
    "MappedIdentityProvider": ".provider.roles",
    "RoleMapperFactory": ".provider.roles",
    "Authorizer": ".authz.base",
    "AuthorizerCapabilities": ".authz.base",
    "Decision": ".authz.base",
    "AuthorizerFactory": ".authz.factory",
    "StaticAuthorizer": ".authz.static",
    "CasbinAuthorizer": ".authz.casbin",
    "OpenFGAAuthorizer": ".authz.openfga",
    "AuthZENAuthorizer": ".authz.authzen",
    "EngineAuthorizer": ".authz.engine",
    "EngineQuestion": ".authz.engine",
    "AuthorizerMapping": ".authz.mapping",
    "Subject": ".authz.mapping",
}

__all__ = sorted(_LAZY_EXPORTS)

# Not executed at runtime (preserves laziness); lets type checkers and IDEs resolve the names.
if TYPE_CHECKING:
    from .authz.authzen import AuthZENAuthorizer
    from .authz.base import Authorizer, AuthorizerCapabilities, Decision
    from .authz.casbin import CasbinAuthorizer
    from .authz.engine import EngineAuthorizer, EngineQuestion
    from .authz.factory import AuthorizerFactory
    from .authz.mapping import AuthorizerMapping, Subject
    from .authz.openfga import OpenFGAAuthorizer
    from .authz.static import StaticAuthorizer
    from .credential.broker import CredentialBroker
    from .credential.exchange import IssuedToken, PassthroughTokenExchanger, TokenExchanger, TokenExchangerFactory
    from .credential.in_memory import InMemoryCredentialStore
    from .credential.manager import CredentialManager
    from .credential.rfc8693 import RFC8693TokenExchanger
    from .credential.store import CredentialCipher, CredentialStore, CredentialStoreFactory
    from .errors import AuthenticationError, AuthorizerError, CredentialError
    from .provider.base import IdentityProvider, RequestContext
    from .provider.cognito import CognitoIdentityProvider
    from .provider.entra import EntraIdentityProvider
    from .provider.factory import IdentityProviderFactory
    from .provider.firebase import FirebaseIdentityProvider
    from .provider.oidc import JWKSCache, OIDCIdentityProvider
    from .provider.request import RequestAuthenticator
    from .provider.roles import MappedIdentityProvider, MappingRoleMapper, RoleMapper, RoleMapperFactory
    from .provider.static import StaticIdentityProvider


def __getattr__(name: str) -> Any:
    try:
        module_name = _LAZY_EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    return getattr(importlib.import_module(module_name, __name__), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
