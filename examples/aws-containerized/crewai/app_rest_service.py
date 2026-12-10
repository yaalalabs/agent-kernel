from agentkernel.api import RESTAPI, RESTRequestHandler
from agentkernel.pipeline import RESTGateway
from fastapi import APIRouter

# The rest service: serves the API, puts each chat request on the SQS input queue, and answers from the
# response store once the agent runner service has run the agent. The routes below are this app's own.

router = APIRouter()


# Adding a custom route - Option 1
# Example custom route to support application-specific endpoints.
# All custom routes are prefixed with "/custom" by default. Refer to the config documentation for more details.
@router.get("/version")
def get_app_name():
    return {"name": "my_custom_app", "version": "1.0.0"}


RESTAPI.add(router)


# Adding a custom route - Option 2
# A handler of your own, served beside the chat routes: build a router with the routes you want.
class CustomHandler(RESTRequestHandler):
    def get_router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/whoami")
        def whoami():
            return {"whoami": "I am a custom application built with Agent Kernel!"}

        return router


def main():
    RESTGateway.run(handlers=[CustomHandler()])


if __name__ == "__main__":
    main()
