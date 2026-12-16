---
slug: /agent-kernel-is-now-open-agent-kernel
title: "Agent Kernel Is Now Open Agent Kernel"
authors: [amitha]
tags: [agent-kernel, announcement, opensource, helm, terraform]
image: /img/blog/oak-moves-home-banner.png
description: "Agent Kernel is now Open Agent Kernel (OAK), with a home of its own at openagentkernel.ai and in the open-agent-kernel GitHub organization. The code and the license stay the same, and everything you built on it keeps running."
---

# Agent Kernel Is Now Open Agent Kernel

![Agent Kernel is now Open Agent Kernel, at openagentkernel.ai and github.com/open-agent-kernel.](/img/blog/oak-moves-home-banner.png)

**Agent Kernel has a new name: Open Agent Kernel, or OAK for short.**

The name comes with a home of its own. The website, the documentation and this blog are now at [openagentkernel.ai](https://openagentkernel.ai), and the code is in the [open-agent-kernel](https://github.com/open-agent-kernel) organization on GitHub.

The project itself has not changed. It is the same code, under the same license, and everything you built on it keeps running.

<!-- truncate -->

## What the Name Stands For

OAK is the open-source runtime for scalable, compliant AI agents. You build agents in the framework you already use, and OAK runs them in production, with sessions, guardrails, identity, tracing and messaging channels supplied by the platform.

"Open" describes how it has worked from the start:

- **Open source.** The code is on GitHub under the Apache 2.0 license.
- **Open to your framework.** OAK runs agents written with the OpenAI Agents SDK, LangGraph, CrewAI, Google ADK and others, without asking you to rewrite them.
- **Open to your stack.** Session memory, guardrails, tracing, messaging channels, identity and code sandboxes are each a list to choose from: Redis or DynamoDB for sessions, Langfuse or Logfire for tracing, Slack or WhatsApp for messaging, Cognito or Entra for identity, Docker or Kubernetes for sandboxes, and more. If your choice is not on the list, bring your own and name it in the configuration.
- **Open to your cloud.** The same agent runs on AWS, Azure, GCP or your own Kubernetes cluster.

## A Home of Its Own

- **Website, docs and blog:** [openagentkernel.ai](https://openagentkernel.ai)
- **Code:** [github.com/open-agent-kernel/agent-kernel](https://github.com/open-agent-kernel/agent-kernel)
- **Community:** [Discord](https://discord.gg/snrPzb46uu)

Links to the earlier site and repository forward to their new places, so your bookmarks and clones keep working.

## Nothing Changes in Your Code

The new name stops at the name:

- The Python package is still `agentkernel`, so `pip install agentkernel` stays the same.
- The CLI is still `ak`, classes keep their `AK` prefix, as in `AKConfig`, and environment variables keep `AK_`.

You will still see the earlier name in a few places the code prints, such as the title of the REST API.

## If You Already Run OAK

There are three small updates to make the next time you touch your setup. The earlier chart and module addresses stay at version 0.10.2, and new versions are published at the new ones.

**Helm.** Use the new chart address:

```bash
helm install ak oci://ghcr.io/open-agent-kernel/charts/agent-kernel --version 0.10.2
```

**Terraform.** Change the `source` of each module block, then run `terraform init`. Version 0.10.2 is the same code at both addresses, so the switch changes nothing in your infrastructure:

```hcl
module "serverless_agents" {
  source  = "open-agent-kernel/ak-serverless/aws"
  version = "0.10.2"
  # ...
}
```

**Your clone.** Point it at the new repository. If you work from a fork, set `upstream` the same way:

```bash
git remote set-url origin https://github.com/open-agent-kernel/agent-kernel.git
```

If you follow this blog in a feed reader, the new feed is [openagentkernel.ai/blog/rss.xml](https://openagentkernel.ai/blog/rss.xml).

## Thank You

Thank you to everyone who has built agents with OAK, asked questions and reported issues along the way. Come and say hello on [Discord](https://discord.gg/snrPzb46uu), and if anything looks out of place after the move, [open an issue](https://github.com/open-agent-kernel/agent-kernel/issues).
