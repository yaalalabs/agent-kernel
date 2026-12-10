from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

# There is no identity code in this app: no pre-hook, no principal resolver, no token handling.
# config.yaml does all of it. The `identity` block authenticates each request into the run's
# principal, the `sandbox` block's `secure` profile asks for `identity.mode: user`, and the
# sandbox's default resolver hands the provider the run's principal (its subject and groups).
coder_agent = Agent(
    name="coder",
    instructions=(
        "You are a coding assistant with access to an execution sandbox. Run the code you are asked to run, "
        "exactly as given, and report the sandbox's actual output verbatim. If the sandbox refuses or fails, "
        "report its error message verbatim instead. Never invent output."
    ),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([coder_agent])

if __name__ == "__main__":
    RESTGateway.run()
