"""The rest service: serves the API, puts each chat request on the SQS input queue, and answers from the
response store once the agent runner service has run the agent."""

from agentkernel.pipeline import IOHandler

runner = IOHandler.run

if __name__ == "__main__":
    runner()
