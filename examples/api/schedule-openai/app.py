from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agentkernel.schedule import ScheduleRESTRequestHandler
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

assistant_agent = Agent(
    name="assistant",
    instructions="You are a helpful assistant. Give short and direct answers.",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

# The agent itself says nothing about scheduling: the `schedule` block in config.yaml is what
# enables the capability, and Agent Kernel injects the scheduling tools and their guidance into
# every agent's system prompt. The agent can therefore defer work on its own (create_schedule and
# friends), while a client can defer a chat request directly by sending a `schedule` block with it.
OpenAIModule([assistant_agent])

if __name__ == "__main__":
    # config.yaml selects the in_memory queue transport, so this call boots the whole
    # single-process pipeline. The schedule management routes (GET/PUT/DELETE /api/v1/schedules)
    # are mounted by the app, the way a Slack handler is. Who is calling comes from the `identity`
    # block in config.yaml: a task belongs to the principal whose request created it, so the
    # handler refuses to build without the block and every route serves the caller's own tasks.
    # Deferring and the agent tools work without mounting anything.
    RESTGateway.run(handlers=[ScheduleRESTRequestHandler()])
