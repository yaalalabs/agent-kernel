# Open Agent Kernel running OpenAI Agents SDK based agents in AWS ECS with AWS DynamoDB as agent memory

This package contains a demo of Open Agent Kernel running agents built with OpenAI Agents SDK, running them in a containerized configuration on AWS ECS using AWS DynamoDB as agent memory.

## Deployed Resources

This demo deploys the following AWS resources:

- Two ECS Fargate services:
  - the rest service (`app_rest_service.py`), which puts each chat request on the SQS input queue and returns the
    reply from the response store,
  - the agent runner (`app_agent_runner.py`), which runs the agents for each queued request.
- The SQS input and output queues, and a DynamoDB table for the replies.
- API Gateway endpoint for the rest service
- DynamoDB table for agent memory
- Configuration changes to enable DynamoDB as agent memory (refer to `config.yaml` for details)

## Deployment Package Type

This example uses **external ECR images** for deployment:

- **Package Type**: Pre-built container images in ECR
- **ECR Image URI**: Specified in `terraform.tfvars` as `ecr_image_uri`, the rest service's image. The agent runner's
  image goes to the same repository, tagged `agent-runner`.
- No local Docker image build happens during `terraform apply`

The `deploy/deploy.sh` script builds both Docker images, pushes them to ECR, and then runs `terraform apply` with
both image URIs.

## Prerequisites

- AWS CLI configured with appropriate credentials
- Terraform (`1.9.5` or higher) installed
- Docker installed (for building the container image)
- UV package manager installed
- An ECR repository for the application image

## Deployment Steps

1. Store the OpenAI API key in SSM Parameter Store, where `<prefix>` is `prefix` in `deploy/terraform.tfvars`:
    ```bash
    aws ssm put-parameter --name "/ak/<prefix>/openai_api_key" \
        --type SecureString --value "$OPENAI_API_KEY" --overwrite
    ```
    The deployment sets `ssm_enabled = true` and `config.yaml` selects the `aws_ssm` secret provider, so the app reads the key from SSM at startup; no secret passes through Terraform.

2. Update `deploy/terraform.tfvars` with your ECR repository details:
    ```hcl
    ecr_image_uri = "<account-id>.dkr.ecr.<region>.amazonaws.com/<repo-name>:latest"
    ```

3. Run the deployment script from the `deploy/` directory:
    ```bash
    cd deploy && ./deploy.sh  # ./deploy.sh local for local agentkernel build
    ```

    The script will:
    - Build the rest service and agent runner deployment packages with dependencies
    - Build a Docker image from each package
    - Push both images to the ECR repository `ecr_image_uri` names
    - Run `terraform apply` using the two image URIs

## Alternative: Local Image Build

If you prefer to have Terraform build the image locally instead of using a pre-built ECR image, you can:

1. Remove the `image_uri` line from the `rest_service` block in `deploy/main.tf` (keep
   `package_path = "../dist-rest-service"`)
2. In the `agent_runner` block, replace `image_uri` with `package_path = "../dist-agent-runner"`
3. Remove the ECR push steps from `deploy/deploy.sh`. The module builds and pushes both images from the local
   source during `terraform apply`

However, the default approach (using an external ECR image) is recommended for production deployments as it provides better control over the build and versioning process.
