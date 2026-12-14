import React from "react";
import { FaAws, FaMicrosoft } from "react-icons/fa";
import { VscAzure } from "react-icons/vsc";
import { TbBrandSlack, TbBrandTeams, TbComponents, TbMarkdown, TbPlugConnected, TbRoute, TbTerminal2, TbVariable } from "react-icons/tb";
import {
  SiApachekafka,
  SiAuth0,
  SiClaude,
  SiCrewai,
  SiCursor,
  SiDocker,
  SiFastapi,
  SiFirebase,
  SiGithubcopilot,
  SiGmail,
  SiGooglecloud,
  SiGooglepubsub,
  SiHelm,
  SiInstagram,
  SiKeycloak,
  SiKubernetes,
  SiLanggraph,
  SiMessenger,
  SiModelcontextprotocol,
  SiNatsdotio,
  SiNeo4J,
  SiOkta,
  SiOpenid,
  SiOpentelemetry,
  SiPydantic,
  SiRedis,
  SiTelegram,
  SiTerraform,
  SiTrino,
  SiWhatsapp,
  SiWindsurf,
} from "react-icons/si";

export interface IntegrationItem {
  /** Display name on the tile. */
  name: string;
  /** Short role label under the name, e.g. "Framework", "Channel", "Queue". */
  role: string;
  /** Docs page (site-relative) or external URL the tile links to. */
  href: string;
  /** Image under /img/integrations. Either `logo` or `icon` is required. */
  logo?: string;
  /** A react-icons glyph, used when no image asset exists. */
  icon?: React.ReactNode;
  /** Invert a black-on-transparent mark so it reads on the dark page. */
  mono?: boolean;
  /** A wordmark rather than a square mark; gets a wider logo slot. */
  wide?: boolean;
  /** Announced but not yet shipped. */
  soon?: boolean;
  /** Hover text; defaults to "name: role". Use it when the full role list is longer than the label. */
  title?: string;
}

export interface IntegrationRow {
  title: string;
  items: IntegrationItem[];
}

const KB = "/docs/advanced/knowledge-bases";
const SESSION = "/docs/core-concepts/session";
const QUEUE = "/docs/advanced/queue-mode-guide";
const SANDBOX = "/docs/advanced/sandbox";
const SECRETS = "/docs/advanced/secrets";
const TRACE = "/docs/advanced/traceability";
const TESTING = "/docs/testing/automated-testing";
const SKILLS = "/docs/agent-skills";
const K8S = "/docs/deployment/onprem-kubernetes";
const IDENTITY = "/docs/advanced/identity-and-access";
// Drop `next` from the path once a release carries the Policy engines section.
const POLICY_ENGINES = "/docs/next/advanced/identity-and-access#policy-engines";

export const INTEGRATION_ROWS: IntegrationRow[] = [
  {
    title: "Agent frameworks & dev tools",
    items: [
      { name: "OpenAI Agents SDK", role: "Framework", href: "/docs/frameworks/openai", logo: "/img/integrations/openai.svg", mono: true },
      { name: "LangGraph", role: "Framework", href: "/docs/frameworks/langgraph", icon: <SiLanggraph /> },
      { name: "CrewAI", role: "Framework", href: "/docs/frameworks/crewai", icon: <SiCrewai /> },
      { name: "Google ADK", role: "Framework", href: "/docs/frameworks/google-adk", logo: "/img/integrations/adk.png" },
      { name: "Smolagents", role: "Framework", href: "/docs/frameworks/smolagents", logo: "/img/integrations/smolagents.svg" },
      { name: "Pydantic AI", role: "Framework", href: "/docs/frameworks/pydantic-ai", icon: <SiPydantic /> },
      // Drop /next after the Claude Agent SDK adapter is released.
      { name: "Claude Agent SDK", role: "Framework", href: "/docs/next/frameworks/claude-agent-sdk", icon: <SiClaude /> },
      { name: "Microsoft Agent Framework", role: "Framework", href: "/docs/next/frameworks/microsoft-agents", icon: <FaMicrosoft /> },
      { name: "Claude Code", role: "Agent skills", href: SKILLS, icon: <SiClaude /> },
      { name: "Cursor", role: "Agent skills", href: SKILLS, icon: <SiCursor /> },
      { name: "Codex", role: "Agent skills", href: SKILLS, logo: "/img/integrations/openai.svg", mono: true },
      { name: "Windsurf", role: "Agent skills", href: SKILLS, icon: <SiWindsurf /> },
      { name: "GitHub Copilot", role: "Agent skills", href: SKILLS, icon: <SiGithubcopilot /> },
    ],
  },
  {
    title: "Channels & protocols",
    items: [
      { name: "Slack", role: "Channel", href: "/docs/integrations/slack", icon: <TbBrandSlack /> },
      { name: "Microsoft Teams", role: "Channel", href: "/docs/integrations/teams", icon: <TbBrandTeams /> },
      { name: "WhatsApp", role: "Channel", href: "/docs/integrations/whatsapp", icon: <SiWhatsapp /> },
      { name: "Messenger", role: "Channel", href: "/docs/integrations/messenger", icon: <SiMessenger /> },
      { name: "Instagram", role: "Channel", href: "/docs/integrations/instagram", icon: <SiInstagram /> },
      { name: "Telegram", role: "Channel", href: "/docs/integrations/telegram", icon: <SiTelegram /> },
      { name: "Gmail", role: "Channel", href: "/docs/integrations/gmail", icon: <SiGmail /> },
      // Drop /next after the LiveKit integration is released.
      { name: "LiveKit", role: "Voice integration", href: "/docs/next/integrations/livekit", logo: "/img/integrations/livekit-mark.svg", mono: true },
      { name: "MCP", role: "Protocol", href: "/docs/api/mcp-server", icon: <SiModelcontextprotocol /> },
      { name: "A2A", role: "Protocol", href: "/docs/api/a2a-server", logo: "/img/integrations/a2a-white.svg", mono: true },
      { name: "AG-UI", role: "Protocol", href: "/docs/api/agui-server", logo: "/img/integrations/agui.svg", mono: true },
      { name: "A2UI", role: "Protocol", href: "/docs/advanced/a2ui", icon: <TbComponents />, title: "A2UI: an agent answers with an interface, carried over REST, MCP and AG-UI" },
      { name: "REST & SSE", role: "API", href: "/docs/api/rest-api", icon: <SiFastapi /> },
      { name: "WebSocket", role: "API", href: "/docs/api/rest-api", icon: <TbPlugConnected /> },
    ],
  },
  {
    title: "Memory, knowledge & data",
    items: [
      { name: "Redis", role: "Memory", href: SESSION, icon: <SiRedis />, title: "Redis: session, thread, attachment, response, schedule, agent registry and credential stores" },
      { name: "Valkey", role: "Memory", href: SESSION, logo: "/img/integrations/valkey.svg", mono: true, title: "Valkey: session, thread, response, schedule, agent registry and credential stores" },
      { name: "Amazon DynamoDB", role: "Memory", href: SESSION, icon: <FaAws />, title: "Amazon DynamoDB: session, thread, attachment, response, schedule, agent registry and credential stores" },
      { name: "Azure Cosmos DB", role: "Memory", href: SESSION, icon: <VscAzure />, title: "Azure Cosmos DB: session and thread stores" },
      { name: "Google Firestore", role: "Memory", href: SESSION, icon: <SiFirebase />, title: "Google Firestore: session and thread stores" },
      { name: "Open Knowledge Format", role: "Knowledge store", href: KB, icon: <TbMarkdown />, title: "Open Knowledge Format: markdown bundles from a local directory or S3, with no database to run" },
      { name: "Amazon S3", role: "Knowledge store", href: KB, icon: <FaAws /> },
      { name: "ChromaDB", role: "Vector knowledge", href: KB, logo: "/img/integrations/chroma.svg" },
      { name: "Neo4j", role: "Graph knowledge", href: KB, icon: <SiNeo4J /> },
      { name: "Starburst / Trino", role: "SQL knowledge", href: KB, icon: <SiTrino /> },
    ],
  },
  {
    title: "Cloud & infrastructure",
    items: [
      { name: "AWS Lambda", role: "Serverless", href: "/docs/deployment/aws-serverless", icon: <FaAws /> },
      { name: "Amazon ECS Fargate", role: "Containers", href: "/docs/deployment/aws-containerized", icon: <FaAws /> },
      { name: "Amazon API Gateway", role: "Gateway", href: "/docs/deployment/aws-serverless", icon: <FaAws /> },
      { name: "Azure Container Apps", role: "Serverless & containers", href: "/docs/deployment/azure-containerized", icon: <VscAzure /> },
      { name: "Azure API Management", role: "Gateway", href: "/docs/deployment/azure-containerized", icon: <VscAzure /> },
      { name: "Google Cloud Run", role: "Serverless & containers", href: "/docs/deployment/gcp-serverless", icon: <SiGooglecloud /> },
      { name: "GCP API Gateway", role: "Gateway", href: "/docs/deployment/gcp-serverless", icon: <SiGooglecloud /> },
      { name: "Kubernetes", role: "On-prem", href: K8S, icon: <SiKubernetes />, title: "Kubernetes: on-prem deployment with the Helm chart" },
      { name: "Helm", role: "Chart", href: K8S, icon: <SiHelm /> },
      { name: "KEDA", role: "Autoscaling", href: K8S, logo: "/img/integrations/keda.svg" },
      { name: "Terraform", role: "Infrastructure as code", href: "/docs/deployment/overview", icon: <SiTerraform /> },
      { name: "Amazon SQS", role: "Queue", href: QUEUE, icon: <FaAws /> },
      { name: "Apache Kafka", role: "Queue", href: QUEUE, icon: <SiApachekafka /> },
      { name: "NATS JetStream", role: "Queue", href: QUEUE, icon: <SiNatsdotio /> },
      { name: "Google Cloud Pub/Sub", role: "Queue", href: QUEUE, icon: <SiGooglepubsub /> },
      { name: "Azure Service Bus", role: "Queue", href: QUEUE, icon: <VscAzure /> },
      { name: "Amazon EventBridge", role: "Scheduler", href: "/docs/advanced/scheduling", icon: <FaAws /> },
      // Secret providers: every `secret.provider.type` the runtime ships.
      { name: "Environment variables", role: "Secrets", href: SECRETS, icon: <TbVariable />, title: "Environment variables: the default secret provider" },
      { name: "AWS Systems Manager", role: "Secrets", href: SECRETS, icon: <FaAws />, title: "AWS Systems Manager: Parameter Store secrets" },
      { name: "Kubernetes Secrets", role: "Secrets", href: SECRETS, icon: <SiKubernetes />, title: "Kubernetes Secrets: mounted into the pod" },
      // Sandbox providers: every sandbox profile `type` the runtime ships. The names differ from the
      // deployment chips above (Kubernetes, AWS), because the architecture diagram picks chips by name.
      { name: "Docker", role: "Sandbox", href: SANDBOX, icon: <SiDocker />, title: "Docker: a container per sandbox" },
      { name: "Kubernetes pods", role: "Sandbox", href: SANDBOX, icon: <SiKubernetes />, title: "Kubernetes pods: a pod per sandbox" },
      { name: "E2B", role: "Sandbox", href: SANDBOX, logo: "/img/integrations/e2b.png", title: "E2B: managed micro-VMs" },
      { name: "Daytona", role: "Sandbox", href: SANDBOX, logo: "/img/integrations/daytona.png", title: "Daytona: managed container sandboxes" },
      { name: "Amazon EC2", role: "Sandbox", href: SANDBOX, icon: <FaAws />, title: "Amazon EC2: attach to an existing instance over SSM Run Command" },
      { name: "boxd", role: "Sandbox", href: SANDBOX, logo: "/img/integrations/boxd.png", mono: true, title: "boxd: isolated micro-VMs" },
      { name: "Local subprocess", role: "Sandbox", href: SANDBOX, icon: <TbTerminal2 />, title: "Local subprocess: runs on the host, for development and tests" },
    ],
  },
  {
    title: "Observability, safety & testing",
    items: [
      { name: "Langfuse", role: "Tracing", href: TRACE, logo: "/img/integrations/langfuse.png" },
      { name: "OpenLLMetry", role: "Tracing", href: TRACE, logo: "/img/integrations/traceloop.png" },
      { name: "Pydantic Logfire", role: "Tracing", href: TRACE, icon: <SiPydantic /> },
      { name: "Amazon CloudWatch", role: "Tracing", href: TRACE, icon: <FaAws /> },
      { name: "OpenTelemetry", role: "Tracing", href: TRACE, icon: <SiOpentelemetry /> },
      { name: "OpenAI Guardrails", role: "Guardrail", href: "/docs/advanced/guardrails-openai", logo: "/img/integrations/openai.svg", mono: true },
      { name: "Amazon Bedrock Guardrails", role: "Guardrail", href: "/docs/advanced/guardrails-bedrock", logo: "/img/integrations/bedrock.png" },
      { name: "Walled AI", role: "Guardrail", href: "/docs/advanced/guardrails-walledai", logo: "/img/integrations/walledai.svg" },
      { name: "OpenID Connect", role: "Identity", href: IDENTITY, icon: <SiOpenid />, title: "OpenID Connect: any OIDC issuer through the oidc identity provider" },
      { name: "Auth0", role: "Identity", href: IDENTITY, icon: <SiAuth0 />, title: "Auth0: an oidc identity provider configuration" },
      { name: "Okta", role: "Identity", href: IDENTITY, icon: <SiOkta />, title: "Okta: an oidc identity provider configuration" },
      { name: "Keycloak", role: "Identity", href: IDENTITY, icon: <SiKeycloak />, title: "Keycloak: an oidc identity provider configuration" },
      { name: "Amazon Cognito", role: "Identity", href: IDENTITY, icon: <FaAws /> },
      { name: "Microsoft Entra ID", role: "Identity", href: IDENTITY, icon: <FaMicrosoft /> },
      { name: "Firebase Authentication", role: "Identity", href: IDENTITY, icon: <SiFirebase /> },
      { name: "Casbin", role: "Authorization", href: POLICY_ENGINES, logo: "/img/integrations/casbin.svg", title: "Casbin: authorization grants read from a Casbin policy file" },
      { name: "OpenFGA", role: "Authorization", href: POLICY_ENGINES, logo: "/img/integrations/openfga.svg", title: "OpenFGA: authorization grants held as tuples in an OpenFGA store" },
      { name: "AuthZEN", role: "Authorization", href: POLICY_ENGINES, icon: <SiOpenid />, title: "AuthZEN: any policy decision point that speaks the OpenID Authorization API, such as Cerbos" },
      { name: "DeepEval", role: "Evaluator", href: TESTING, logo: "/img/integrations/deepeval.svg" },
      { name: "Opik", role: "Evaluator", href: TESTING, logo: "/img/integrations/opik.svg", mono: true, wide: true },
      { name: "TypeSafe JEV", role: "Evaluator", href: TESTING, logo: "/img/integrations/typesafe.png" },
      { name: "LiteLLM", role: "LLM gateway", href: "/docs/advanced/multimodal", logo: "/img/integrations/litellm.png", mono: true, title: "LiteLLM: multimodal and thread-naming models, and LiteLLM Proxy as the cost management gateway" },
      // Drop `next` once the page ships in a release.
      { name: "Agentgateway", role: "LLM gateway", href: "/docs/next/advanced/cost#agentgateway", icon: <TbRoute />, title: "Agentgateway: the cost management gateway, with per-user keys and budgets" },
    ],
  },
];
