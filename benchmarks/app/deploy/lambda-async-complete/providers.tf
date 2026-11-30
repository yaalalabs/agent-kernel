terraform {
  # use_lockfile (S3 native state locking) is generally available from 1.11
  required_version = ">= 1.11.0"
  required_providers {
    # Same pins as the module (ak-deployment/ak-aws/serverless/main.tf)
    aws = {
      source  = "hashicorp/aws"
      version = "6.70.0"
    }
    docker = {
      source  = "kreuzwerker/docker"
      version = "3.6.2"
    }
  }

  # Same bucket as the examples (examples/aws-serverless/openai/deploy/backend.tf). The key is per deployment:
  # terraform init -backend-config="key=benchmarks/lambda-async-complete/<AK_BENCH_DEPLOYMENT_ID>/terraform.tfstate"
  backend "s3" {
    bucket       = "agent-kernel-terraform-state-bucket-dev"
    region       = "ap-southeast-2"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { "ak-bench-run-id" = var.deployment_id }
  }
}

# Builds the agent runner's image and pushes it to the module's ECR repository, like e2e/app/deploy/providers.tf
data "aws_ecr_authorization_token" "token" {}

provider "docker" {
  registry_auth {
    address  = format("%v.dkr.ecr.%v.amazonaws.com", data.aws_caller_identity.current.account_id, var.region)
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}
