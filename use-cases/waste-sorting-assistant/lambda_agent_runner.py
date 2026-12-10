from agentkernel.aws import ServerlessAgentRunner
from agentkernel.openai import OpenAIModule

from agent import AGENTS

OpenAIModule(AGENTS)

# Runs each request the request handler queued, and sends the reply to the output queue.
handler = ServerlessAgentRunner.handle
