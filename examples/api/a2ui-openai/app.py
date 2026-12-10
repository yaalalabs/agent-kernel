"""An agent that answers with an interface, over plain REST, with history that replays as one.

Three things make this work, and only the first is A2UI-specific:

1. The agent is told the format, with a catalog of the components *this* application's frontend can
   draw. Agent Kernel ships no catalog, because one listing components a frontend cannot draw is
   worse than useless — the model emits them confidently and nothing renders.
2. The ``a2ui`` block in config.yaml is turned on. From there the framework labels the reply, and
   the REST response carries the payload as an object rather than a string.
3. ``ThreadRequestHandler`` replaces the pipeline's chat handler. The agent runs behind the queue
   (in-process here, since config.yaml declares no broker), and the handler records the user
   message before the request is enqueued; the runner records the reply on the other side. It also
   serves the two read routes the frontend's thread list uses. A recorded reply keeps its label, so
   a form that rendered live renders again on reload rather than coming back as a wall of JSON text.

Mounting is what enables threads; the ``thread`` block only picks the store. Note the one cost: a
thread belongs to someone, so every route of this handler, chat and read alike, takes a bearer
token. The ``identity`` block in config.yaml names the provider that turns it into the request's
principal; the frontend sends the same token everywhere.

There is no post-hook here. That is the point: handling what comes back is two config keys.
"""

from agentkernel.openai import OpenAIModule
from agentkernel.pipeline import RESTGateway
from agentkernel.thread import ThreadRequestHandler
from agents import Agent, ModelSettings
from openai.types.shared import Reasoning

CATALOG = """
You may answer with a user interface instead of prose when the answer is better shown than
described — a form to fill in, a table of results, a confirmation to approve.

To do so, reply with ONLY a JSON object in the A2UI format, and nothing else — no prose before or
after it, no markdown fence:

{
  "version": "v1.0",
  "createSurface": {
    "surfaceId": "<a short name for this surface>",
    "components": [
      {"id": "root", "component": {"Card": {"children": ["<child ids, in order>"]}}},
      ...
    ]
  }
}

One component MUST have "id": "root". The components this client can draw, and nothing else:

  Card        {"children": [ids]}
  Text        {"text": "..."}
  Heading     {"text": "..."}
  Field       {"label": "...", "value": "..."}      read-only: shows a value already recorded
  TextField   {"label": "...", "name": "..."}
  NumberField {"label": "...", "name": "..."}
  DateField   {"label": "...", "name": "..."}
  Select      {"label": "...", "name": "...", "options": ["..."]}
  Button      {"label": "..."}

For anything that does not need an interface — a greeting, a question, an explanation — reply with
ordinary prose. Most turns are prose. A surface built only from Card, Heading and Text carries
nothing a sentence does not: send the sentence instead.

When the user asks to file, submit or fill in something that needs several values from them, such as
an expense claim, send a form: a Card holding a Heading, one input per value (TextField, NumberField,
DateField or Select) and a Button. Do not ask for the values one by one in prose.

When the user's message is a list of "field: value" pairs, that is a form you already showed coming
back submitted. Never show the editable form again — that reads as if the submission was lost.

  - everything needed is present -> confirm it with a surface: a Card holding a Heading and one
    Field per value you recorded. Use Field, never TextField; nothing here is being collected.
  - something required is missing -> reply with ordinary prose, naming only the field that is
    missing and asking for that one thing.

The confirmation is a surface rather than prose on purpose. A Field carries its value inside the
payload, so the values are part of what gets stored and come back on reload; a sentence of prose
reads the same today and is just a sentence tomorrow.
"""


expenses_agent = Agent(
    name="expenses",
    instructions=f"You help staff file expense claims.\n\n{CATALOG}",
    model="openai/gpt-6-luna",
    model_settings=ModelSettings(reasoning=Reasoning(effort="none")),
)

OpenAIModule([expenses_agent])

if __name__ == "__main__":
    RESTGateway.run(request_handler=ThreadRequestHandler())
