# Open Agent Kernel - GCP Common Infrastructure Modules

A collection of reusable Terraform modules for building GCP infrastructure, optimized for serverless and containerized applications.

## 📦 Available Modules

This package provides the following Terraform modules:

- **[Artifact Registry](modules/artifact-registry/)** - Artifact Registry with Docker image building and lifecycle policies
- **[VPC](modules/vpc/)** - VPC Network with public/private subnets, Cloud NAT, and Cloud Router
- **[Memorystore](modules/memorystore/)** - Memorystore for Redis with VPC integration and AUTH support
- **[Firestore](modules/firestore/)** - Firestore Native mode database for session storage with TTL and indexing
- **[GCS](modules/gcs/)** - Cloud Storage bucket with versioning and CMEK encryption support

## 🚀 Quick Start

### Prerequisites

- Terraform >= 1.9.5, <= 1.16.7
- Google Provider 8.8.1
- Docker (for Artifact Registry module)
- Valid GCP credentials configured (`gcloud auth application-default login`)

### Basic Usage

Each module can be used independently by referencing it as a submodule:

```hcl
# VPC Module
module "vpc" {
  source = "../common/modules/vpc"
  # source = "open-agent-kernel/ak-common/google//modules/vpc"  # uncomment for registry

  project_id          = "my-gcp-project"
  region              = "us-central1"
  public_subnet_cidr  = "10.0.1.0/24"
  private_subnet_cidr = "10.0.2.0/24"
  prefix              = "myapp-prod"
}

# Memorystore Redis Module
module "redis" {
  source = "../common/modules/memorystore"
  # source = "open-agent-kernel/ak-common/google//modules/memorystore"  # uncomment for registry

  project_id    = "my-gcp-project"
  region        = "us-central1"
  prefix        = "myapp-prod-cache"
  network_id    = module.vpc.network_id
}

# Firestore Module
module "firestore" {
  source = "../common/modules/firestore"
  # source = "open-agent-kernel/ak-common/google//modules/firestore"  # uncomment for registry

  project_id    = "my-gcp-project"
  region        = "us-central1"
  prefix        = "myapp-prod-data"
}

# Artifact Registry Module
module "docker_image" {
  source = "../common/modules/artifact-registry"
  # source = "open-agent-kernel/ak-common/google//modules/artifact-registry"  # uncomment for registry

  project_id    = "my-gcp-project"
  region        = "us-central1"
  prefix        = "myapp-prod-api"
  source_path   = "${path.module}/src"
}

# GCS Module
module "storage" {
  source = "../common/modules/gcs"
  # source = "open-agent-kernel/ak-common/google//modules/gcs"  # uncomment for registry

  project_id    = "my-gcp-project"
  region        = "us-central1"
  prefix        = "myapp-prod"
  is_production = true
}
```

## 📚 Module Documentation

Each module has its own comprehensive documentation:

- [Artifact Registry Module Documentation](modules/artifact-registry/README.md)
- [VPC Module Documentation](modules/vpc/README.md)
- [Memorystore Module Documentation](modules/memorystore/README.md)
- [Firestore Module Documentation](modules/firestore/README.md)
- [GCS Module Documentation](modules/gcs/README.md)

## 🔧 Requirements

| Name | Version |
|------|---------|
| Terraform | >= 1.9.5, <= 1.16.7 |
| Google Provider | 8.8.1 |
| Docker Provider | 3.6.2 (for Artifact Registry) |
| Null Provider | 3.2.4 (for Memorystore) |

Provider versions are pinned exactly. See [Version pinning](../serverless/README.md#version-pinning) for how to bump them.

## 💡 Common Patterns

### Serverless Application Stack

```hcl
# Create VPC for Cloud Functions
module "vpc" {
  source = "../common/modules/vpc"
  # source = "open-agent-kernel/ak-common/google//modules/vpc"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
}

# Create Redis cache
module "redis" {
  count  = var.create_redis_cluster ? 1 : 0
  source = "../common/modules/memorystore"
  # source = "open-agent-kernel/ak-common/google//modules/memorystore"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  network_id    = module.vpc.network_id
}

# Create Firestore for session storage
module "firestore" {
  count  = var.create_firestore_database ? 1 : 0
  source = "../common/modules/firestore"
  # source = "open-agent-kernel/ak-common/google//modules/firestore"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
}

# Build and store container images
module "docker_image" {
  source = "../common/modules/artifact-registry"
  # source = "open-agent-kernel/ak-common/google//modules/artifact-registry"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  source_path   = var.package_path
}
```

### Containerized Application Stack

```hcl
# Create VPC for Cloud Run
module "vpc" {
  source = "../common/modules/vpc"
  # source = "open-agent-kernel/ak-common/google//modules/vpc"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
}

# Build and store container images
module "docker_image" {
  source = "../common/modules/artifact-registry"
  # source = "open-agent-kernel/ak-common/google//modules/artifact-registry"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  source_path   = var.package_path
}

# Create Redis for caching
module "redis" {
  count  = var.create_redis_cluster ? 1 : 0
  source = "../common/modules/memorystore"
  # source = "open-agent-kernel/ak-common/google//modules/memorystore"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  network_id    = module.vpc.network_id
}

# Create Firestore for data storage
module "firestore" {
  count  = var.create_firestore_database ? 1 : 0
  source = "../common/modules/firestore"
  # source = "open-agent-kernel/ak-common/google//modules/firestore"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
}

# Create GCS for source storage
module "storage" {
  source = "../common/modules/gcs"
  # source = "open-agent-kernel/ak-common/google//modules/gcs"  # uncomment for registry

  project_id    = var.project_id
  region        = var.region
  prefix        = var.prefix
  is_production = var.is_production
}
```

## 🏗️ Architecture Patterns

### Network Architecture

The modules follow a consistent networking pattern:

- **VPC Network**: Custom mode VPC with manually managed subnets
  - **Public Subnet**: For resources that need direct external access
  - **Private Subnet**: For Cloud Functions, Cloud Run, Redis, and Firestore connectors with Private Google Access enabled
- **Cloud NAT**: Provides secure outbound internet access for private resources via Cloud Router
- **Firewall Rules**: Internal traffic allowed between subnets, all external traffic blocked by default

### Security Best Practices

- **Private by Default**: Resources deployed in private subnets with no public IPs
- **Private Google Access**: Enables access to Google APIs without public internet
- **AUTH Enabled**: Memorystore Redis requires password-based authentication
- **Transit Encryption**: Redis connections use TLS (SERVER_AUTHENTICATION mode)
- **Uniform Bucket Access**: GCS uses IAM-only access control, no per-object ACLs
- **CMEK Support**: Cloud Storage supports customer-managed encryption keys

## 🔍 Module Dependencies

```mermaid
graph TD
    A[VPC Module] --> B[Memorystore Module]
    A --> C[Cloud Functions / Cloud Run]
    D[Artifact Registry Module] --> C
    E[Firestore Module] --> C
    F[GCS Module] --> C
    B --> C
```

**Typical deployment order:**
1. VPC (provides networking foundation)
2. Memorystore, Firestore, Artifact Registry, GCS (can be deployed in parallel)
3. Application resources (Cloud Functions, Cloud Run)

## 🔄 Cross-Cloud Comparison

| GCP Module | AWS Equivalent | Azure Equivalent |
|------------|---------------|------------------|
| VPC Network | VPC | VNet |
| Artifact Registry | ECR | ACR |
| Cloud Storage (GCS) | S3 | Blob Storage |
| Firestore | DynamoDB | Cosmos DB |
| Memorystore Redis | ElastiCache Redis | Azure Cache for Redis |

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
