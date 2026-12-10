"""The agent runner service of the messaging harness: takes each message off the SQS input queue, runs the
agent, and sends the reply to the output queue for the rest service to deliver."""

from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import AgentRunner
from agents import Agent as OpenAIAgent
from agents import ModelSettings
from openai.types.shared import Reasoning

general_agent = OpenAIAgent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You are an integration test agent. Reply to every message with a short, one-sentence answer.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([general_agent])


def main():
    AgentRunner.run()


if __name__ == "__main__":
    main()
