"""The edge Container App: the REST API behind APIM, plus the Service Bus output-queue consumer.

It puts each chat request on the input queue, consumes replies from the output queue into the Redis
response store, and answers the waiting REST call from there. Agents run in the agent runner app
(app_agent_runner.py); they are registered here only so this process knows their names.
"""

from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway

from app_agents import history_agent, math_agent, triage_agent

OpenAIModule([triage_agent, math_agent, history_agent])


def main():
    RESTGateway.run()


if __name__ == "__main__":
    main()
