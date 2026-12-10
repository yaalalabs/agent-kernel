# Open Agent Kernel — Multimodal with Redis Attachment Storage on AWS Lambda

This example demonstrates how to use Open Agent Kernel's `RedisStorageDriver` to store and retrieve multimodal attachments (images, PDFs, etc.) in Redis — preventing session cache bloat.

## Deployed Resources

This demo deploys the following AWS resources:

- API Gateway endpoint for the request handler.
- Three AWS Lambda functions:
  - the request handler (`lambda_request_handler.py`), which puts each chat request on the SQS input queue,
  - the agent runner (`lambda_agent_runner.py`), which runs the agents and sends each reply to the output queue,
  - the response handler (`lambda_response_handler.py`), which stores each reply where the request handler waits for it.
- The SQS input and output queues.
- Redis (ElastiCache) cluster for multimodal attachment storage (set `create_redis_cluster = true` in `main.tf`, or configure an existing Redis URL in `config.yaml`). The same cluster holds the replies the
  request handler waits for (`create_redis_response_store = true`).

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

## Config options (`config.yaml`)

```yaml
multimodal:
  enabled: true
  storage_type: redis
  redis:
    url: "redis://your-redis-host:6379"
    prefix: "ak:mm:redis:"       # all Redis keys are prefixed with this
```

The `url` can be overridden at runtime via the environment variable:
```bash
export AK_MULTIMODAL__REDIS__URL="redis://your-redis-host:6379"
```

## Running the Integration Test

After deployment, run the test against the deployed endpoint:

```bash
export AK_TEST_ENDPOINT=<API_GATEWAY_URL>
export OPENAI_API_KEY=<OPENAI_API_KEY>
uv run pytest redis_test.py -v -s
```

The test sends an image, verifies the agent describes it, then sends a follow-up without the image to verify Redis retrieval works.
