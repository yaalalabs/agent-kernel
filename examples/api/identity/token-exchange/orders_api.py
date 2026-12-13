"""The orders API: the downstream service the agent's tool calls, standing in for one of your own.

It knows nothing of Open Agent Kernel. Like any API that checks its tokens, it accepts a bearer token only when
the Keycloak realm signed it, it has not expired, and its audience (`aud`) names this API. The token a user signs
in with names ak-api and ak-agent, never orders-api, so it is refused here: what this API serves is a token
Keycloak issued for it, to the agent's client (`azp`), on the user's behalf (`sub`).
"""

import os
from typing import Any

import jwt
import uvicorn
from fastapi import FastAPI, Header, HTTPException

ISSUER = os.environ.get("ORDERS_API_ISSUER", "http://localhost:8180/realms/ak")
PORT = int(os.environ.get("ORDERS_API_PORT", "8090"))


class OrdersAPI:
    """Serves each caller the orders of the user its token names."""

    AUDIENCE = "orders-api"
    ORDERS = {"alice": ["ORD-1001", "ORD-1002"], "bob": ["ORD-2001"]}

    def __init__(self, issuer: str):
        """
        :param issuer: The realm whose tokens are accepted, exactly as their `iss` claim reads.
        """
        self._issuer = issuer
        # The realm's signing keys, fetched when the first token arrives and cached.
        self._keys = jwt.PyJWKClient(f"{issuer}/protocol/openid-connect/certs")
        self.app = FastAPI(title="Orders API")
        self.app.get("/health")(self.health)
        self.app.get("/orders")(self.orders)

    def health(self) -> dict[str, str]:
        return {"status": "ok"}

    def orders(self, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        """The caller's orders, with the user they were served for and the client that asked."""
        claims = self._verified(authorization)
        customer = claims.get("preferred_username", claims["sub"])
        return {"customer": customer, "orders": self.ORDERS.get(customer, []), "requested_by": claims.get("azp")}

    def _verified(self, authorization: str | None) -> dict[str, Any]:
        """The claims of the bearer token, once its signature, issuer, audience and expiry are checked."""
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="a bearer token is required")
        try:
            key = self._keys.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.AUDIENCE,
                issuer=self._issuer,
                options={"require": ["exp", "sub"]},
            )
        except jwt.PyJWTError as error:
            # The kind of refusal and nothing of the token.
            raise HTTPException(status_code=401, detail=f"token refused: {type(error).__name__}") from None
        return claims


if __name__ == "__main__":
    uvicorn.run(OrdersAPI(ISSUER).app, host="127.0.0.1", port=PORT)
