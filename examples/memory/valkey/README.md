# Open Agent Kernel running OpenAI Agents SDK-based agents in AWS Lambda with Valkey as agent memory

This package contains a demo of Open Agent Kernel running agents built with the OpenAI Agents SDK,
running them in a serverless configuration using AWS Lambda with [Valkey](https://valkey.io/) as
agent memory (session storage).

Valkey is the open-source, Linux Foundation-governed fork of Redis. It is wire-compatible with
Redis and available on AWS ElastiCache as a native engine. OAK selects it with
`session.type: valkey` (see `config.yaml`).

## Prerequisites

- [uv](https://docs.astral.sh/uv/) installed.
- An OpenAI API key.
- For AWS deployment: AWS CLI configured with appropriate credentials and Terraform (`1.9.5` or higher).

## Run locally

1. Start a local Valkey server (the default `config.yaml` points at `valkey://localhost:6379`):
    ```bash
    docker run --rm -p 6379:6379 valkey/valkey
    ```

2. Install dependencies and set your API key:
    ```bash
    ./build.sh
    export OPENAI_API_KEY=<OPENAI_API_KEY>
    export AK_SECRET__PROVIDER__TYPE=env  # config.yaml reads secrets from SSM on AWS; use the environment locally
    ```

3. Run the agent locally:
    ```bash
    uv run ak run
    ```

The session state (agent memory) is persisted in the local Valkey server between requests. Use
`valkeys://` in the URL for an SSL/TLS-enabled endpoint.

## Deployed Resources

The AWS deployment provisions the following resources:

- API Gateway endpoint for the request handler.
- Three AWS Lambda functions:
  - the request handler (`lambda_request_handler.py`), which puts each chat request on the SQS input queue,
  - the agent runner (`lambda_agent_runner.py`), which runs the agents and sends each reply to the output queue,
  - the response handler (`lambda_response_handler.py`), which stores each reply where the request handler waits for it.
- The SQS input and output queues.
- An ElastiCache for Valkey cluster (`create_valkey_cluster = true` in `deploy/main.tf`). The
  deployment injects the cluster endpoint as `AK_SESSION__VALKEY__URL`, overriding the URL in
  `config.yaml`. Set `create_valkey_cluster = false` to reuse an existing Valkey host configured
  in `config.yaml` instead. The same cluster holds the replies the request handler waits for
  (`create_valkey_response_store = true`).

## AWS Deployment Steps

1. Store the OpenAI API key in SSM Parameter Store, where `<prefix>` is `prefix` in `deploy/terraform.tfvars`:
    ```bash
    aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
        --type SecureString --value "$OPENAI_API_KEY" --overwrite
    ```
    The deployment sets `ssm_enabled = true` and `config.yaml` selects the `aws_ssm` secret provider, so the app reads the key from SSM at startup; no secret passes through Terraform.

2. Set the VPC and subnets to deploy into in `deploy/terraform.tfvars` (`vpc_id`,
   `private_subnet_ids`), and optionally `request_handler_security_group_id` to reuse an existing
   request handler Lambda security group, then run the deployment script:
    ```bash
    cd deploy && ./deploy.sh # ./deploy.sh local if dependencies are built locally
    ```

3. Tear down when finished:
    ```bash
    cd deploy && terraform destroy
    ```
