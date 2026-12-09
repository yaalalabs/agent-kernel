from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agentkernel.thread import ThreadRequestHandler
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

general_agent = Agent(
    name="general",
    instructions="You provide assistance with general queries. Give short and clear answers",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([general_agent])

if __name__ == "__main__":
    # Passing ThreadRequestHandler in place of the default request handler is what
    # enables Conversation Thread Support: it records each chat turn before the
    # request is queued, and serves the thread read routes beside the chat routes.
    # The `thread` block in config.yaml only selects the store backend and naming.
    #
    # Who is calling comes from the `identity` block in config.yaml: the bearer token
    # becomes the request's principal, and a thread belongs to that principal. The
    # handler refuses to build without the block.
    RESTGateway.run(request_handler=ThreadRequestHandler())
