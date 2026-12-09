from agentkernel.langgraph import LangGraphModule, LangGraphToolBuilder
from agentkernel.pipeline import RESTGateway
from langchain_openai import ChatOpenAI

from langgraph.prebuilt import create_react_agent

model = ChatOpenAI(model="gpt-6-luna", reasoning_effort="none", temperature=0.0)

general_agent = create_react_agent(
    name="general",
    model=model,
    tools=LangGraphToolBuilder.bind([]),
    prompt="You provide assistance with general queries. Give short and clear answers",
)

LangGraphModule([general_agent])

if __name__ == "__main__":
    RESTGateway.run()
