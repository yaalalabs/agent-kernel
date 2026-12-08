"""The agent runner Container App: consumes the Service Bus input queue and runs the agent.

The Terraform module starts it with agent_runner_command (python app_agent_runner.py) in the same
image as the edge. OPENAI_API_KEY and the entra settings come from the environment the module injects
into both apps.
"""

from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner

from app_agents import assistant

OpenAIModule([assistant])


def main():
    AgentRunner.run()


if __name__ == "__main__":
    main()
