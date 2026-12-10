# Open Agent Kernel running Google ADK based agents in AWS Serverless (Lambda)

This package contains a demo of Open Agent Kernel running agents built with Google ADK, running them in a serverless configuration using AWS Lambda.

## Deployed Resources

This demo deploys the following AWS resources:

- API Gateway endpoint for the request handler.
- Three AWS Lambda functions:
  - the request handler (`lambda_request_handler.py`), which puts each chat request on the SQS input queue,
  - the agent runner (`lambda_agent_runner.py`), which runs the agents and sends each reply to the output queue,
  - the response handler (`lambda_response_handler.py`), which stores each reply where the request handler waits for it.
- The SQS input and output queues.

Sessions and replies are kept in the shared example Redis named in `config.yaml`.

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
