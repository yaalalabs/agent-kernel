/**
 * Creating a sidebar enables you to:
 - create an ordered group of docs
 - render a sidebar for each doc of that group
 - provide next/previous navigation

 The sidebars can be generated from the filesystem, or explicitly defined here.

 Create as many sidebars as you want.
 */

// @ts-check

/** @type {import('@docusaurus/plugin-content-docs').SidebarsConfig} */
const sidebars = {
  // By default, Docusaurus generates a sidebar from the docs folder structure
  tutorialSidebar: [
    'intro',
    'whats-new',
    'installation',
    'quick-start',
    'agent-skills',
    {
      type: 'category',
      label: 'Core Concepts',
      items: [
        'core-concepts/overview',
        'core-concepts/agent',
        'core-concepts/tools',
        'core-concepts/runner',
        'core-concepts/session',
        'core-concepts/memory-backends',
        'core-concepts/module',
        'core-concepts/runtime',
        'core-concepts/configuration',
        'core-concepts/fault-tolerance',
      ],
    },
    {
      type: 'category',
      label: 'Architecture',
      items: [
        'architecture/overview',
        'architecture/execution-flow',
        'architecture/memory-management',
        'architecture/sandbox-internals',
        'architecture/realtime-internals',
      ],
    },
    {
      type: 'category',
      label: 'Agent Frameworks',
      items: [
        'frameworks/overview',
        'frameworks/openai',
        'frameworks/crewai',
        'frameworks/langgraph',
        'frameworks/google-adk',
        'frameworks/smolagents',
        'frameworks/pydantic-ai',
        'frameworks/claude-agent-sdk',
        'frameworks/microsoft-agents',
        'frameworks/multi-framework',
      ],
    },
    {
      type: 'category',
      label: 'Deployment',
      items: [
        'deployment/overview',
        'deployment/local',
        'deployment/migrate-to-queue-mode',
        {
          type: 'category',
          label: 'AWS',
          items: [
            'deployment/aws-serverless',
            'deployment/aws-containerized',
            'deployment/aws-queue-mode-scalability',
          ],
        },
        {
          type: 'category',
          label: 'Azure',
          items: [
            'deployment/azure-serverless',
            'deployment/azure-containerized',
          ],
        },
        {
          type: 'category',
          label: 'GCP',
          items: [
            'deployment/gcp-serverless',
            'deployment/gcp-containerized',
          ],
        },
        {
          type: 'category',
          label: 'On-Prem / Kubernetes',
          items: [
            'deployment/onprem-kubernetes',
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'Integrations',
      items: [
        'integrations/overview',
        'integrations/slack',
        'integrations/whatsapp',
        'integrations/messenger',
        'integrations/instagram',
        'integrations/telegram',
        'integrations/gmail',
        'integrations/teams',
        'integrations/hooks',
        'integrations/agui',
        'integrations/livekit',
      ],
    },
    {
      type: 'category',
      label: 'API',
      items: [
        'api/rest-api',
        'api/mcp-server',
        'api/a2a-server',
        'api/agui-server',
      ],
    },
    {
      type: 'category',
      label: 'Testing',
      items: [
        'testing/overview',
        'testing/cli-testing',
        'testing/automated-testing',
      ],
    },
    {
      type: 'category',
      label: 'Advanced Features',
      items: [
        'advanced/traceability',
        'advanced/multi-agent',
        'advanced/multimodal',
        'advanced/threads',
        'advanced/scheduling',
        'advanced/human-in-the-loop',
        'advanced/sandbox',
        'advanced/secrets',
        'advanced/identity-and-access',
        'advanced/a2ui',
        'advanced/knowledge-bases',
        'advanced/queue-mode-guide',
        {
          type: 'category',
          label: 'Guardrails',
          items: [
            'advanced/guardrails',
            'advanced/guardrails-openai',
            'advanced/guardrails-bedrock',
            'advanced/guardrails-walledai',
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'Examples',
      items: [
        'examples/overview',
        'examples/basic-agent',
        'examples/multi-agent',
      ],
    },
  ],
};

export default sidebars;
