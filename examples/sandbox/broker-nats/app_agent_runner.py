"""The runner process: consumes the input queue and executes the agents.

This is the entry point behind the chart's agent-runner Deployment. The sandbox capability is
enabled in config.yaml, so Agent Kernel attaches the sandbox tools and their usage guidance
automatically; sandbox executions leave this pod as queue messages (the 'queue' broker
flavor) and run in pods the sandbox worker creates. The REST side lives in app_rest_gateway.py.
"""

from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

coder_agent = Agent(
    name="coder",
    instructions="You are a coding assistant. Run the user's computations in the sandbox and answer "
    "only from what actually executed. Follow the user's output-format instructions exactly.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([coder_agent])


def main():
    AgentRunner.run()


if __name__ == "__main__":
    main()
