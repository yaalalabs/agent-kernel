"""Agent Kernel queue mode over Google Cloud Pub/Sub: the two-process pipeline.

Pub/Sub is a broker transport, so the pipeline is split across two processes that share the
topics and the response store:

    python app.py io        # Request Handler (REST API) + Response Handler
    python app.py runner    # Agent Runner

Both read the same config.yaml. Start the emulator first with ``python pubsub_tester.py up``.
"""

import os
import sys

# The Pub/Sub client libraries read this themselves, so pointing at the local emulator needs no
# Agent Kernel configuration. Remove it (or unset the variable) to use real Pub/Sub.
os.environ.setdefault("PUBSUB_EMULATOR_HOST", "localhost:8085")

from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import AgentRunner, IOHandler
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

from tool import fetch_customer_activity

general_agent = Agent(
    name="general",
    handoff_description="Agent for general questions",
    instructions="You provide assistance with general queries. Give short and direct answers.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

customer_support_agent = Agent(
    name="support",
    instructions="You are a customer feedback agent. When I give you the name of the customer you will generate "
    "the feedback conversation. I will also tell the banking operation this customer carried out. "
    "You will only ask questions on satisfaction based on only the activities the user carried out. "
    "When I provide the name and the work, you will assume you are having a conversation with this "
    "customer itself and mimic the conversation. Ask questions one by one and gather answers and show "
    "the summary once the conversation is over. Always write your full reply to the customer in your final "
    "answer, never leave it empty.",
    # Agent Kernel's builder turns plain functions into this framework's tool objects, which is
    # what keeps tool.py free of any framework import.
    tools=OpenAIToolBuilder.bind([fetch_customer_activity]),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

triage_agent = Agent(
    name="triage",
    instructions="You determine which agent to use based on the user's question.",
    handoffs=[general_agent, customer_support_agent],
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([triage_agent, general_agent, customer_support_agent])

# The two process entrypoints. RESTAPI.run() is deliberately not used here: it only boots the
# whole pipeline in-process when the transport resolves to in_memory, so on a broker transport the
# IO side is started explicitly through IOHandler.
ENTRYPOINTS = {"io": IOHandler.run, "runner": AgentRunner.run}


def main(argv: list[str]) -> int:
    role = argv[1] if len(argv) > 1 else ""
    if role not in ENTRYPOINTS:
        print(f"usage: python app.py [{' | '.join(ENTRYPOINTS)}]", file=sys.stderr)
        return 2
    ENTRYPOINTS[role]()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
