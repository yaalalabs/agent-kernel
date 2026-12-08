from agentkernel.crewai import CrewAIModule
from agentkernel.pipeline import AgentRunner
from agentkernel.secret import SecretManager

from crewai import LLM, Agent

# OPENAI_API_KEY from the environment when set, else from SSM (/ak/<prefix>/openai_api_key). The value is
# handed to the CrewAI LLM in memory; it is never written back to os.environ.
openai_key = SecretManager.current().get("OPENAI_API_KEY")

math_agent = Agent(
    role="math",
    goal="Specialist agent for math questions",
    backstory="You provide help with math problems. Do not provide reasoning or step-by-step explanations. Just give the final answer. \
         If prompted for anything else, refuse to answer.",
    verbose=False,
    llm=LLM(model="openai/gpt-6-luna", reasoning_effort="none", api_key=openai_key),
)

history_agent = Agent(
    role="history",
    goal="Specialist agent for historical questions",
    backstory="You provide assistance with historical queries. Explain important events and context clearly.",
    verbose=False,
    llm=LLM(model="openai/gpt-6-luna", reasoning_effort="none", api_key=openai_key),
)

CrewAIModule([math_agent, history_agent])

# The agent runner service: takes each request off the SQS input queue, runs the agent, and sends the
# reply to the output queue.
runner = AgentRunner.run

if __name__ == "__main__":
    runner()
