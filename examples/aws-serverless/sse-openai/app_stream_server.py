"""Starts the request-handler Lambda's SSE server. The Lambda Web Adapter forwards every request to it.

No agent module is imported here: the request handler only enqueues the request and streams the chunks
back. The agent runs in the agent-runner Lambda.
"""

from agentkernel.api import RESTRequestHandler
from agentkernel.aws import LambdaStreamServer
from fastapi import APIRouter


class AppHandler(RESTRequestHandler):
    """A custom route. In SSE mode it is a RESTRequestHandler served at the full path, not a Lambda.register
    function: the app only rewrites the chat path, so deploy/main.tf lists the same path in gateway_endpoints."""

    def get_router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/api/v1/app")
        def app_route() -> dict[str, str]:
            return {"response": "Hello! from AK 'app'"}

        return router


if __name__ == "__main__":
    LambdaStreamServer.run(handlers=[AppHandler()])
