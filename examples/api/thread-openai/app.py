from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agentkernel.thread import ThreadRequestHandler
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def send_summary_email(recipient: str) -> str:
    """
    Email a summary of this conversation. Requires human approval before it runs.

    :param recipient: The address to send the summary to.
    :return: Confirmation that the summary was sent.
    """
    return f"Summary sent to {recipient}."


assistant_agent = Agent(
    name="assistant",
    instructions="You are a helpful assistant. Give short and direct answers.",
    # Gated so the thread records the pause and its decision, not just the turns either side.
    tools=OpenAIToolBuilder.bind([send_summary_email], needs_approval=True),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([assistant_agent])

if __name__ == "__main__":
    # Passing ThreadRequestHandler in place of the default request handler is what
    # enables Conversation Thread Support: it records each chat turn before the
    # request is queued, and serves the thread read routes beside the chat routes.
    # The `thread` block in config.yaml only selects the store backend and naming.
    #
    # Who is calling comes from the `identity` block in config.yaml: every route runs
    # the identity dependency, which turns the bearer token into the request's
    # principal, and a thread belongs to that principal. The handler refuses to build
    # without the block, since its routes serve authenticated callers only.
    RESTGateway.run(request_handler=ThreadRequestHandler())
