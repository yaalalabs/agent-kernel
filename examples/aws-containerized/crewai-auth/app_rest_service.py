from agentkernel.api import RESTAPI
from agentkernel.pipeline import RESTGateway
from fastapi import APIRouter

# The rest service: serves the API, puts each chat request on the SQS input queue, and answers from the
# response store once the agent runner service has run the agent. It authenticates every request.

router = APIRouter()


# Adding a custom route
# Example custom route to support application-specific endpoints.
# All custom routes are prefixed with "/custom" by default. Refer to the config documentation for more details.
# Custom routes run the identity dependency too: a token, if sent, must be valid (a refused one is a
# 401); without one the route runs as the anonymous principal.
@router.get("/version")
def get_app_name():
    return {"name": "my_custom_app", "version": "1.0.0"}


RESTAPI.add(router)


def main():
    # Authentication is configuration, not code: the `identity` block in config.yaml names the
    # provider every route authenticates the bearer token with (the static provider here; swap it
    # for oidc, cognito, entra or firebase to validate real tokens).
    RESTGateway.run()


if __name__ == "__main__":
    main()
