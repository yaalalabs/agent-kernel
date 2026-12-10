"""The agent runner service: takes each request off the SQS input queue, runs the agent, and sends the
reply to the output queue."""

from agentkernel.pipeline import AgentRunner

import app  # noqa: F401  (registers the agent and loads the RAG index)

runner = AgentRunner.run

if __name__ == "__main__":
    runner()
