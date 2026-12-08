from agentkernel.adk import GoogleADKModule
from agentkernel.pipeline import AgentRunner
from agentkernel.secret import SecretManager
from google.adk.agents import Agent, LlmAgent
from google.adk.models.lite_llm import LiteLlm

# OPENAI_API_KEY from the environment when set, else from SSM (/ak/<prefix>/openai_api_key). The value is
# handed to the LiteLLM model in memory; it is never written back to os.environ.
openai_key = SecretManager.current().get("OPENAI_API_KEY")

# Math specialist agent
math_agent = Agent(
    name="math",
    model=LiteLlm(model="openai/gpt-6-luna", reasoning_effort="none", api_key=openai_key),
    description="Specialist agent for math questions",
    instruction="""
    You provide help with math problems. Do not provide reasoning or step-by-step explanations. Just give the final answer. \
         If prompted for anything else, refuse to answer.
    """,
)

# General purpose agent
history_agent = Agent(
    name="history",
    model=LiteLlm(model="openai/gpt-6-luna", reasoning_effort="none", api_key=openai_key),
    description="Agent for history questions",
    instruction="""
    You provide assistance with history queries.
    Give short and direct answers.
    """,
)

triage_agent = LlmAgent(
    name="triage",
    model=LiteLlm(model="openai/gpt-6-luna", reasoning_effort="none", api_key=openai_key),
    description="Agent that routes the user to the appropriate specialist agent (math or history).",
    instruction="""
    You determine which agent to use based on the user's question.
    If it's a math problem, issue an action.transfer_to_agent to the agent named "math".
    Otherwise, if it's history related query, transfer to "history".
    """,
    sub_agents=[history_agent, math_agent],
)

GoogleADKModule([triage_agent, math_agent, history_agent])

# The agent runner service: takes each request off the SQS input queue, runs the agent, and sends the
# reply to the output queue.
runner = AgentRunner.run

if __name__ == "__main__":
    runner()
