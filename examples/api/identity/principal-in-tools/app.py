from agentkernel.core import AgentReplyText, PreHook, Session, ToolContext
from agentkernel.core.model import AgentReply, AgentRequest
from agentkernel.openai import OpenAIModule, OpenAIToolBuilder
from agentkernel.pipeline import RESTGateway
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning


def whoami() -> str:
    """Report who this run acts as: the caller the identity provider authenticated."""
    principal = ToolContext.get().principal
    return (
        f"subject={principal.subject}; kind={principal.kind}; provider={principal.provider}; "
        f"namespace={principal.namespace or 'none'}; groups={','.join(principal.groups) or 'none'}; "
        f"roles={','.join(principal.roles) or 'none'}; email={principal.claims.get('email', 'none')}"
    )


def who_is_acting() -> str:
    """Report the agent acting on the caller's behalf, as the runtime attaches it to the principal."""
    actor = ToolContext.get().principal.actor
    if actor is None:
        return "actor=none"
    return f"actor={actor.subject}; kind={actor.kind}; provider={actor.provider}"


def session_owner() -> str:
    """Report who owns this session: the first authenticated caller that ran in it."""
    owner = ToolContext.get().session.get_owner()
    if owner is None:
        return "owner=none"
    return f"owner={owner.subject}; provider={owner.provider}; namespace={owner.namespace}"


class SupportGroupOnly(PreHook):
    """Lets only the support group reach the agent it is attached to.

    A hook reads the run's principal from the session. Returning a reply ends the run before the
    agent (and the model) is called at all.
    """

    async def on_run(self, session: Session, agent, requests: list[AgentRequest]) -> list[AgentRequest] | AgentReply:
        principal = session.get_principal()
        if principal is None or principal.is_anonymous:
            return AgentReplyText(response="The support desk needs you to sign in first.")
        if "support" not in principal.groups:
            return AgentReplyText(
                response=f"The support desk serves the support group only, and {principal.subject} is not in it."
            )
        return requests

    def name(self) -> str:
        return "support-group-only"


INSTRUCTIONS = (
    "You report facts about the current caller. For every question call the tool the user names, "
    "or the one that fits best, and repeat its answer verbatim on a single line. Never guess."
)
TOOLS = [whoami, who_is_acting, session_owner]

# Open to every caller, signed in or not: its tools show what the principal looks like for each.
assistant = Agent(
    name="assistant",
    instructions=INSTRUCTIONS,
    tools=OpenAIToolBuilder.bind(TOOLS),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

# The same tools behind a hook that reads the principal first.
support_desk = Agent(
    name="support-desk",
    instructions=INSTRUCTIONS,
    tools=OpenAIToolBuilder.bind(TOOLS),
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([assistant, support_desk]).pre_hook(support_desk, [SupportGroupOnly()])

if __name__ == "__main__":
    # Every route runs the identity dependency: the `identity` block in config.yaml turns the
    # bearer token into the request's principal. Nothing here validates a credential.
    RESTGateway.run()
