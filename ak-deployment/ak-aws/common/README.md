# Open Agent Kernel - AWS Common Infrastructure Modules

A collection of reusable Terraform modules for building AWS infrastructure, optimized for serverless and containerized applications.

## 📦 Available Modules

This package provides the following Terraform modules:

- **[ECR](modules/ecr/)** - Amazon Elastic Container Registry setup with lifecycle policies
- **[S3](modules/s3/)** - S3 bucket configuration with best practices
- **[VPC](modules/vpc/)** - VPC with public/private subnets and NAT gateway
- **[Redis](modules/redis/)** - ElastiCache Redis cluster configuration
- **[Lambda Package](modules/lambda-package/)** - Lambda function packaging utilities

## 🚀 Quick Start

### Prerequisites

- Terraform >= 1.9.5
- AWS Provider 6.70.0 (pinned; 6.69.0 breaks zip-packaged Lambdas, fixed in 6.69.1 — [hashicorp/terraform-provider-aws#50474](https://github.com/hashicorp/terraform-provider-aws/issues/50474))
- Valid AWS credentials configured

### Basic Usage

Each module can be used independently by referencing it as a submodule:

```hcl
# ECR Module
module "ecr" {
  source = "open-agent-kernel/ak-common/aws//modules/ecr"
  
  region        = "us-west-2"
  prefix        = "myapp-prod-api"
  source_path   = "${path.module}/src"
}

# VPC Module
module "vpc" {
  source = "open-agent-kernel/ak-common/aws//modules/vpc"
  
  vpc_cidr             = "10.0.0.0/16"
  public_subnet_cidrs  = ["10.0.1.0/24", "10.0.2.0/24"]
  private_subnet_cidrs = ["10.0.3.0/24", "10.0.4.0/24"]
  prefix               = "myapp-prod"
}

# Redis Module
module "redis" {
  source = "open-agent-kernel/ak-common/aws//modules/redis"
  
  prefix        = "myapp-prod"
  vpc_id        = module.vpc.vpc_id
  subnet_ids    = module.vpc.private_subnet_ids
}

# S3 Module
module "s3" {
  source = "open-agent-kernel/ak-common/aws//modules/s3"
  
  prefix        = "myapp-prod"
  bucket_name   = "my-application-data"
}

# Lambda Package Module
module "lambda_package" {
  source = "open-agent-kernel/ak-common/aws//modules/lambda-package"
  
  source_path   = "${path.module}/lambda"
  output_path   = "${path.module}/dist/lambda.zip"
}
```

## 📚 Module Documentation

Each module has its own comprehensive documentation:

- [ECR Module Documentation](modules/ecr/README.md)
- [S3 Module Documentation](modules/s3/README.md)
- [VPC Module Documentation](modules/vpc/README.md)
- [Redis Module Documentation](modules/redis/README.md)
- [Lambda Package Module Documentation](modules/lambda-package/README.md)


## 🔧 Requirements

| Name | Version |
|------|---------|
| Terraform | >= 1.9.5 |
| AWS Provider | 6.70.0 (pinned) |

## 💡 Common Patterns

### Serverless Application Stack

```hcl
# Create VPC for Lambda functions
module "vpc" {
  source = "open-agent-kernel/ak-common/aws//modules/vpc"
  
  prefix        = var.prefix
}

# Create Redis cache
module "redis" {
  source = "open-agent-kernel/ak-common/aws//modules/redis"
  
  prefix        = var.prefix
  vpc_id        = module.vpc.vpc_id
  subnet_ids    = module.vpc.private_subnet_ids
}

# Create ECR and build container image
module "container_image" {
  source = "open-agent-kernel/ak-common/aws//modules/ecr"
  
  prefix        = "${var.prefix}-api"
  source_path   = "${path.module}/src"
}

# Create S3 bucket for data storage
module "storage" {
  source = "open-agent-kernel/ak-common/aws//modules/s3"
  
  prefix        = var.prefix
  bucket_name   = "application-data"
}
```

## 🤝 Contributing

Contributions are welcome! Please refer to the main repository for contribution guidelines.

## 📄 License

This project is licensed under the terms specified in the LICENSE file.

## 🔗 Related Projects

- [Open Agent Kernel (OAK)](https://github.com/open-agent-kernel/agent-kernel) - The main OAK project

## 📞 Support

For issues, questions, or contributions, please refer to the main repository's issue tracker.

---

## 📝 Technical Notes

This is a registry-compatible root module that contains no resources itself. All functionality is provided through submodules located in the `modules/` directory. This structure allows for:

- **Selective consumption**: Use only the modules you need
- **Independent versioning**: Each module evolves independently
- **Registry compatibility**: Conforms to Terraform registry requirements
- **Namespace isolation**: Clean module paths via `//modules/<name>` syntax

**Important**: Always reference modules using the `//modules/<module-name>` syntax as shown in the usage examples above.

## License

Unless otherwise specified, all content, including all source code files and documentation files in this repository are:

Copyright (c) 2025-2026 Yaala Labs.

Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.
