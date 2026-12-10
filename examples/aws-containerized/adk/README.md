# Open Agent Kernel running Google ADK based agents in AWS Containered (ECS)

This package contains a demo of Open Agent Kernel running agents built with Google ADK, running them in a containered configuration using AWS ECS.

## Deployed Resources

This demo deploys the following AWS resources:

- Two ECS services:
  - the rest service (`app_rest_service.py`), which puts each chat request on the SQS input queue and returns the
    reply from the response store,
  - the agent runner (`app_agent_runner.py`), which runs the agents for each queued request.
- The SQS input and output queues, and a DynamoDB table for the replies.
- API Gateway endpoint for the rest service.

## Prerequisites

- AWS CLI configured with appropriate credentials.
- Terraform (`1.9.5` or higher) installed.

## Deployment Steps

1. Store the OpenAI API key in SSM Parameter Store, where `<prefix>` is `prefix` in `deploy/terraform.tfvars`:
    ```bash
    aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
        --type SecureString --value "$OPENAI_API_KEY" --overwrite
    ```
    The deployment sets `ssm_enabled = true` and `config.yaml` selects the `aws_ssm` secret provider, so the app reads the key from SSM at startup; no secret passes through Terraform.

2. Navigate to the deployment directory and run the deployment script:
    ```bash
    cd deploy && ./deploy.sh #./deploy.sh local if dependencies are built locally
    ```
