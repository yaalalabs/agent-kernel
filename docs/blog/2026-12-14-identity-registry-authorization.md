---
slug: /identity-registry-authorization
title: "Who Is Calling Your Agent? Identity, Registry and Authorization in Open Agent Kernel"
authors: [amitha]
tags: [agent-kernel, identity, authorization, security, access-control, agent-registry, oidc, openfga, enterprise-ai, ai-agents]
image: /img/blog/identity-registry-authorization-banner.png
description: "AI agents that can act need to know who is asking. Open Agent Kernel (OAK) now verifies every caller, keeps one record of every agent, and decides what each person may do, down to the individual action, using the sign-in and policy systems you already run."
---

# Who Is Calling Your Agent? Identity, Registry and Authorization in Open Agent Kernel

![Who is calling your agent? Identity, an agent registry and authorization for AI agents, as configuration.](/img/blog/identity-registry-authorization-banner.png)

**AI agents have moved from answering questions to doing things.** A support agent no longer just explains the refund policy. It looks up the order and issues the refund. That is where the value is, and it is also where the risk is: once an agent can act, it matters a great deal who is asking it to.

Every organisation that puts an agent to work has to answer three questions:

- **Who is calling?** Is this Alice from the support team, a colleague on Slack, or someone who found the address?
- **Which agents are there?** What does each one do, and who is it for?
- **What may this caller do?** Which agents can they use, and which actions will those agents take for them?

Open Agent Kernel (OAK), an open-source platform for running AI agents, now answers all three in one place, using the sign-in system and the access rules your organisation already has.

The first half of this post explains what that means and why it matters, with no code. The second half is for the engineers who will set it up.

<!-- truncate -->

## Why This Cannot Be Left to the Agent

Three things make access control harder for agents than for ordinary software.

**An agent decides for itself what to do.** An ordinary application does what its buttons allow. An agent reads a request in plain language and chooses which of its actions to take. If the only thing standing between a caller and a refund is an instruction that says "only team leads may issue refunds", the control is a sentence the AI was asked to follow. A cleverly worded request can talk its way around a sentence.

**The same agent has many front doors.** People reach it from a web app, from Slack or WhatsApp, on a voice call, and through other agents and AI assistants. A check written for one door is easily missed on the next.

**Agents work when nobody is watching.** A task scheduled last month runs tonight. The access of the person who set it up may have changed since.

Most teams start by writing these checks by hand inside each agent. That works for the first agent. By the tenth, nobody can say with confidence who can do what.

## Think of an Office Building

OAK handles this the way a well-run office does.

- **The front desk checks your badge.** Everyone is identified once, at the entrance, whichever door they came in by. In OAK this is **identity**: every request is checked against your company's sign-in system, so an agent always knows who it is working for.
- **The directory lists the departments.** It says what each one does and who it serves. In OAK this is the **agent registry**: one record for every agent, describing what it is, what it can do and where it can be reached.
- **Your badge opens some doors and not others.** In OAK this is **authorization**: rules decide which agents each person may use. A department you have no business with does not even appear on your copy of the directory.
- **Inside a department, some cabinets need a senior key.** Anyone in support may look up an order. Only a team lead may issue a refund. OAK applies this to each individual action an agent can take, and the platform does the checking, not the AI.
- **An assistant on an errand carries a letter in your name.** When an agent has to fetch your invoices from another system, it does not borrow your keys. It is given a pass for that one system, issued on your behalf.

## One Request, Three Checks

Put together, every request goes through the same three checks, whichever door it came in by:

![The path of one request. The caller signs in and the identity check confirms who is calling. The access gate, reading the agent registry and your rules, decides what the caller may do. The tool gate decides which actions the agent may take for them. A credential store lets the agent act for the user in other systems.](/img/blog/identity-registry-authorization-flow.png)

1. **Who is calling.** Your sign-in system confirms the caller. Chat platforms and voice lines vouch for their own users.
2. **What they may do.** The rules are checked at the door, before any work starts, and again when the agent runs.
3. **Which actions.** While the agent works, each action it tries is checked against what this caller is cleared for.

## What This Means for Your Organisation

- **People use the login they already have.** OAK checks callers against the identity systems companies already run, including Okta, Auth0, Keycloak, Microsoft Entra ID, Amazon Cognito and Firebase. There is no second list of users to maintain.
- **The rules live where your rules already live.** Access can be written as a short list in OAK's own configuration. Or OAK can ask the policy system your security team already manages: Casbin, OpenFGA, or any product that speaks the AuthZEN standard, such as Cerbos. One rulebook, not two.
- **The same answer at every door.** Web apps, chat platforms, voice calls, other agents and scheduled work all go through the same checks.
- **Sensitive actions are reserved for the right people.** Access is set per agent and per action, so each person is offered only what their role allows.
- **Nobody is taken at their word.** A request cannot simply claim to be someone. Who the caller is comes from a verified sign-in, never from what the request says about itself.
- **Access that is taken away stays away.** Scheduled work is checked again every time it runs, and an action waiting for a person's approval is checked again when the approval arrives.
- **It is set up once, not written into every agent.** The rules are configuration, and they work across the eight agent frameworks OAK supports, so teams keep the tools they chose.

## An Example: The Support Desk

A company runs two agents. The support agent can look up orders and issue refunds. The finance agent can read invoices. The rules say who gets what:

| Who is asking | Support agent | Finance agent |
| --- | --- | --- |
| Alice, support team | Looks up orders | Does not appear for her |
| Priya, support team lead | Looks up orders and issues refunds | Does not appear for her |
| Bob, finance team | Does not appear for him | Reads invoices |
| A colleague asking in Slack | Looks up orders | Does not appear |
| Someone with no sign-in | Does not appear | Does not appear |

If Alice asks the support agent for a refund, the refund is not available to the agent while it is working for her. Priya asks the same agent the same question and gets it done. Bob cannot tell that the support agent exists. And if the finance team's access is withdrawn one day, the invoice report Bob scheduled for every Monday is skipped from then on, with the reason recorded.

None of this is written inside the agents. It is a few lines of rules, shown further down.

## Under the Hood: For the Teams Building It

The rest of this post is for engineers. Everything above comes from three blocks of configuration: `identity`, `registry` and `authorization`. Authentication happens once, where a request comes in. Authorization is decided at three points:

1. **At the surface,** before a session is loaded or anything is queued. A caller who may not use the agent it named is refused here.
2. **Where the run starts,** whichever way the request came in: the caller's level on the agent, and whether the session is theirs to continue.
3. **At the tool,** inside the framework the agent is built with. A tool the caller's level does not reach is not run.

### Identity: One Provider, Every Way In

An `identity` block names the provider. That is the whole setup:

```yaml
identity:
  provider:
    type: oidc
    issuer: https://login.example.com/
    audience: agent-kernel-api
```

| `type` | What it accepts |
| --- | --- |
| `oidc` | A signed token from any OpenID Connect issuer, including Auth0, Keycloak and Okta |
| `cognito` | An Amazon Cognito user pool token |
| `entra` | A Microsoft Entra ID token |
| `firebase` | A Firebase Authentication token |
| `static` | A credential from a configured map, for development, tests and the CLI |
| a dotted path | Whatever your own `IdentityProvider` class accepts |

The same block covers REST, WebSocket, AG-UI, MCP, A2A and the CLI. Messaging platforms and voice rooms vouch for their own senders, so a Slack user arrives as a `messaging:slack` caller and a LiveKit caller as `realtime:livekit`.

What the provider returns is a **principal**: the subject, the namespace it is unique within, its groups, its roles and its claims. An optional role mapper turns groups and claims into roles. Tools and hooks read the principal directly:

```python
from agentkernel.core import ToolContext

def whoami() -> str:
    principal = ToolContext.get().principal
    return f"{principal.subject} in {principal.namespace} with groups {principal.groups}"
```

Two things follow from this. A request body can no longer say who the caller is: `user_id` is not a request field, and a `principal` a client puts in a body is overwritten by the surface that authenticated the request. And records belong to someone: threads and scheduled tasks are owned by the authenticated principal, and a listing returns the caller's own.

### The Agent Registry: One Record per Agent

A policy needs something to point at. In OAK that is the agent's **descriptor**: its name, version, description, owner, tags, visibility, the tools it reports and the surfaces it is served on. The framework adapter fills in what it can see, and you declare the rest in code or in configuration:

```python
OpenAIModule([support, finance]).describe(
    support,
    description="Looks up orders and issues refunds",
    tags=["customer-care"],
    surfaces=["rest", "a2a"],
)
```

The agent registry keeps the descriptors, and everything that lists agents is built from them: the agent catalog at `GET /api/v1/agents`, A2A cards, MCP agent tools and the AG-UI listing. One record, four listings, no drift between them.

- **`surfaces`** says where an agent is served: `rest`, `a2a`, `mcp`, `agui`. An agent kept off a surface is not reachable on it.
- **`visibility`** (`private`, `internal`, `public`) says who may see an agent they hold no access to, once an authorization policy is in place.
- **`tags`** let a policy grant a whole group of agents at once.
- **The description** is what gets published. An agent's instructions never are.

By default the registry lives in the process that loads the agents. Set `registry.type` to `redis`, `valkey` or `dynamodb` and it is shared, so the process that accepts requests can list and check agents that run in another process behind a queue.

### Authorization: Levels on Agents, Tiers on Tools

An `authorization` block grants callers a level on agents, and sets which tools each level is offered. This is the whole policy of the support desk above:

```yaml
authorization:
  type: static
  static:
    grants:
      - subjects: [group:support]          # who
        agents: [support]                  # on which agents
        level: read                        # read | write | admin
      - subjects: [group:support-leads]
        agents: [support]
        level: admin
      - subjects: [group:finance]
        agents: [finance]
        level: read
      - subjects: [provider:messaging:slack]
        agents: [support]
        level: read
    tools:
      - agent: support
        tiers: {refund_order: admin}       # the lowest level that is offered the tool
```

How to read it:

- **A grant names who, on which agents, at what level.** Who can be a user, a group, a role, everyone a provider vouches for (every Slack sender, as above), every authenticated caller, or everyone. Agents are named by id, by tag, or all at once.
- **The policy denies by default.** Once the block exists, a caller runs an agent only when a grant gives them a level on it. That is why someone with no sign-in gets nothing.
- **Any level runs the agent. The level decides the tools.** `tiers` names the lowest level that is offered a tool, `allow` lists the only tools an agent offers, and `deny` removes a tool for everyone. Alice holds `read`, so she is not offered `refund_order`.
- **A hidden agent looks like one that does not exist.** A caller who names an agent they may not see gets a `404`, the same answer an unknown agent gets, so a response never confirms that a hidden agent is there. That is Bob and the support agent. A caller who can see an agent and holds no level on it gets a `403`.
- **A listing shows only what the caller is offered.** The catalog, A2A cards, MCP and AG-UI list the agents the caller may see, each with the tools their level reaches.
- **A platform vouches for the sender, not for their team.** Priya asking from Slack arrives as a Slack sender and is offered look-up only. Her refund rights come with her company sign-in.

The same decision follows the work wherever it goes. A session belongs to the first authenticated caller that ran in it, and only that caller continues it (a Slack thread stays shared within the workspace it started in). A scheduled task is checked again every time it fires, since a grant can be taken away in between. A tool call that paused for a person's approval is checked again when the approval arrives.

**The model is not the access control.** OAK enforces the tool policy in the framework adapter, on all eight frameworks it supports:

| Framework | A denied tool |
| --- | --- |
| OpenAI Agents SDK, Pydantic AI, Claude Agent SDK, Microsoft Agent Framework | Is not offered to the model, and a call that still reaches it is answered with the reason |
| Google ADK, CrewAI, LangGraph, smolagents | Is still shown to the model; the call is answered with the reason and the tool is not run |

The reason is a sentence such as `Tool 'refund_order' requires level admin; the current principal has read`. The model reads it as the tool's result and carries on, so a refusal never fails the run. Voice calls on the OpenAI Agents SDK and Google ADK are gated too.

### Keep the Policy Where It Already Lives

`static` keeps the grants in the configuration file, which is enough to start. When your organisation already writes its policy somewhere else, name that engine as the `type` and OAK asks it:

| `type` | Where the policy is | How it is asked |
| --- | --- | --- |
| `casbin` | A Casbin policy file | In the process |
| `openfga` | An OpenFGA store | Over HTTP |
| `authzen` | Any decision point that speaks the OpenID Authorization API 1.0 (AuthZEN), such as Cerbos | Over HTTP |

Only where the grants are written changes. Visibility, the answers a caller gets, sessions and the tool policy work the same under every one of them.

A policy that already exists has names of its own. A `mapping` gives them, so OAK asks in your names and you write no second policy:

```yaml
authorization:
  type: openfga
  openfga:
    api_url: https://openfga.internal
    store_id: 01HVMMBCMGZNT3SED4Z17ECXCA
    mapping:
      subject:
        user: "employee:{subject}"
        role: "job_role:{name}"
        group: null                    # the policy has no such subject, so it is never asked about
        provider: null
        authenticated: null
      resource:
        agent: "ai_agent:{id}"
        tag: null
      levels:
        read: viewer
        write: operator
        admin: owner
```

An engine that cannot answer approves nothing: when it is unreachable or times out, the request fails and the run does not start. A policy system that is none of the three is reached with a short `EngineAuthorizer` subclass of your own.

### Acting for the User, Without Passing Tokens Around

Knowing who is calling is half the job. A tool that calls a billing API on the user's behalf needs a token that API will accept. With an `identity.credentials` block, a tool asks for one by audience:

```python
from agentkernel.core.tool import ToolContext

async def list_invoices(customer_id: str) -> str:
    """List a customer's invoices."""
    token = await ToolContext.get().credentials.token_for("https://api.billing.example")
    ...  # call the billing API with Authorization: Bearer <token>
```

- **The token never travels.** OAK keeps the caller's credential in a credential store (encrypted with AES-GCM on Redis, Valkey or DynamoDB), and the principal carries only a reference to it. The token is not in the session, in a queue message or in a log line.
- **It ends with the run.** A request's credential is deleted when the run it was kept for ends, however it ends.
- **The exchange is standard.** The `rfc8693` exchanger posts the caller's token to your authorization server's token endpoint (OAuth 2.0 Token Exchange) and gets back a token for the audience the tool asked for.
- **The agent has an identity too.** Give an agent a client of its own on its descriptor and the exchange is made as that agent, so your authorization server sees which agent is acting for which user, and its own policy can decide which agent may get a token for which service.

### What to Plan For

- **Nothing is restricted until you add the blocks.** Without `identity` every request runs as the anonymous caller. Without `authorization` every caller reaches every agent a surface serves.
- **Then everyone needs a grant.** The policy denies by default, and that includes callers who send no token: Slack senders, voice callers and a CLI run without `--token`.
- **It replaces the earlier auth hooks.** The `agentkernel.auth` package and `user_id` in request bodies are gone, and the per-surface agent lists (`a2a.agents`, `mcp.agents`, `agui.agents`) moved to `surfaces` on each agent. The [migration guide](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/advanced/identity-and-access.md#migrating-from-agentkernelauth) lists each change.
- **A tool OAK cannot gate stops the agent from loading.** With an `authorization` block, an agent whose tools run outside the gate (a LangGraph tool not bound through `LangGraphToolBuilder`, for example) fails to load, and the error names the tools. Tools the model provider runs, such as hosted web search, are outside the gate and are logged at startup.
- **A scheduled task keeps its owner as they were.** An unattended run has no token to read groups from again. The grants are read each time the task fires, so change the grants, or cancel the task, to stop it.
- **`passthrough` is for development.** It forwards the caller's own token, which a service that checks its audience will refuse. Use `rfc8693`, or an exchanger of your own, in production.

### Get Started

1. Install the extra the token providers need: `uv add "agentkernel[auth]"`. The `static` provider and the `static` authorizer need nothing extra.
2. Add an `identity` block. For a first run, use the `static` provider with one credential per test user, each read from an environment variable.
3. Describe your agents with `Module.describe(...)`: a description, tags and the surfaces each one is served on.
4. Add an `authorization` block with a grant per group and a tool policy for the tools that change something.
5. Call `GET /api/v1/agents` as two different users and compare what each one is listed.

The [authorization examples](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/authorization) serve the same two agents to the same two users on `static`, Casbin, OpenFGA and AuthZEN, so you can see the same answers come from each backend.

## The Bottom Line

An agent that anyone can call, with every action it has, is a demo. An agent that knows its caller, appears only to the people it is for, offers each of them the actions their role allows and acts in other systems as that user can be put in front of a whole organisation.

With OAK, that is three blocks of configuration. Your sign-in system stays the source of who people are, your policy system stays the source of what they may do, and your agents keep running on the framework you built them with.

Open Agent Kernel is open source under Apache 2.0.

- Identity and access guide: [advanced/identity-and-access](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/advanced/identity-and-access.md)
- Authorization, grants and the tool policy: [identity-and-access#authorization](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/advanced/identity-and-access.md#authorization)
- Policy engines: [identity-and-access#policy-engines](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/advanced/identity-and-access.md#policy-engines)
- Credentials for downstream calls: [identity-and-access#credentials-for-downstream-calls](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/advanced/identity-and-access.md#credentials-for-downstream-calls)
- Agent registry: [core-concepts/configuration](https://github.com/yaalalabs/agent-kernel/blob/develop/docs/docs/core-concepts/configuration.md#agent-registry)
- Identity examples: [examples/api/identity](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/identity)
- Authorization examples: [examples/api/authorization](https://github.com/yaalalabs/agent-kernel/tree/develop/examples/api/authorization)
- GitHub: https://github.com/yaalalabs/agent-kernel
