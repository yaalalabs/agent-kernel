# Integration Test Framework - Setup Summary

## Created Files

### 1. Configuration File
**Location:** [`.github/integration-test-config.yaml`](integration-test-config.yaml)

Defines which tests run in nightly vs weekly tiers and their execution order. This is the single source of truth for test configuration.

**Features:**
- Separate test lists for nightly and weekly tiers
- Ordered execution
- Support for multiple test types: `api`, `memory`, `aws-containerized`, `aws-serverless`
- Easy to add/remove/reorder tests

### 2. GitHub Actions Workflows

#### Nightly Tests
**Location:** [`.github/workflows/integration-test.yaml`](workflows/integration-test.yaml)

- **Schedule:** Weekly, Sundays at 5:30 PM UTC (`30 17 * * 0`)
- **Behavior:** Runs all tests, but for AWS projects only executes deploy and test (no resource destruction)
- **Manual Trigger:** Available via GitHub Actions UI

#### Weekly Tests
**Location:** [`.github/workflows/integration-test-weekly.yaml`](workflows/integration-test-weekly.yaml)

- **Schedule:** Every Sunday at 3 AM UTC (`0 3 * * 0`)
- **Behavior:** Full lifecycle testing - destroys all AWS resources first, then deploys and tests each project
- **Manual Trigger:** Available via GitHub Actions UI

### 3. Matrix Generator
**Location:** [`.github/scripts/generate_test_matrix.py`](scripts/generate_test_matrix.py)

Generates test matrices for GitHub Actions workflows from the configuration file.

**Features:**
- Generates matrices for both nightly and weekly tiers
- Nightly: Excludes `aws-serverless/openai` (runs separately)
- Weekly: Generates both full test matrix and AWS-only matrix
- Output formats: JSON or GitHub Actions format

**Usage:**
```bash
# Nightly matrix (JSON format)
python3 .github/scripts/generate_test_matrix.py --tier nightly --format json

# Weekly matrices (GitHub format)
python3 .github/scripts/generate_test_matrix.py --tier weekly --format github
```

### 4. Test Runner Script
**Location:** [`.github/scripts/run_single_test.py`](scripts/run_single_test.py)

Python script that runs a single test. Used by the parallel GitHub Actions jobs.

**Features:**
- Runs individual tests (api, memory, aws-containerized, aws-serverless)
- Supports `deploy`, `test`, `destroy` and `seed-secrets` actions
- `seed-secrets` writes `OPENAI_API_KEY` from the job env to SSM (`/ak/<prefix>/openai_api_key`, SecureString)
  for examples whose `config.yaml` uses the `aws_ssm` secret provider; a no-op for every other example.
  The CI role needs `ssm:PutParameter` on `arn:aws:ssm:<region>:<account>:parameter/ak/*`
- A GCP deploy of an example that declares `identity_platform_enabled` (`gcp-containerized/openai-firebase`)
  asks the Identity Toolkit admin API, before each attempt, whether the project already has Identity Platform,
  and sets `TF_VAR_identity_platform_enabled=true` when it does, so Terraform imports the configuration rather
  than failing to enable it again (it cannot be disabled, `terraform destroy` included). Only a 404, or a 403
  `SERVICE_DISABLED` while the API is off, counts as not enabled; any other answer leaves the variable as it was,
  with a warning, and is asked again before the next attempt
- Used by GitHub Actions matrix strategy for parallel execution
- Detailed logging and error reporting

**Usage:**
```bash
# Run a test
python .github/scripts/run_single_test.py --type api --path examples/api/openai --action test

# Seed SSM secrets for an aws_ssm example (run before deploy)
python .github/scripts/run_single_test.py --type aws-serverless --path examples/aws-serverless/openai --action seed-secrets

# Destroy AWS resources
python .github/scripts/run_single_test.py --type aws-serverless --path examples/aws-serverless/openai --action destroy
```

### 5. Configuration Validator
**Location:** [`.github/scripts/validate_integration_config.py`](scripts/validate_integration_config.py)

Validates the configuration file for:
- Valid YAML syntax
- Required tiers present
- Valid test types
- Path existence
- Duplicate detection

**Usage:**
```bash
python .github/scripts/validate_integration_config.py
```

### Weekly Tests
Same as nightly, but with full AWS resource lifecycle (destroy → deploy → test).
The workflows use OIDC to assume the IAM role for AWS access, which is more secure than storing access keys.

The identity provider examples create their identity resources with the CI login, which needs, beyond what
every other example needs:

- `aws-serverless/openai-cognito`: Cognito user pools, app clients, groups and users (`cognito-idp:*` in the
  region).
- `azure-containerized/openai-entra`: two app registrations and their service principals, owned by the CI
  principal: the Microsoft Graph application permission `Application.ReadWrite.OwnedBy`, admin-consented.
  Without it every attempt fails with `Authorization_RequestDenied` on both `azuread_application` resources.
  A Global Administrator or Privileged Role Administrator grants it to the app registration behind
  `AZURE_CLIENT_ID` (for a managed identity, assign the same app role through Graph's `appRoleAssignments`):

  ```bash
  GRAPH=00000003-0000-0000-c000-000000000000
  ROLE=$(az ad sp show --id "$GRAPH" --query "appRoles[?value=='Application.ReadWrite.OwnedBy'].id" -o tsv)
  az ad app permission add --id "<AZURE_CLIENT_ID>" --api "$GRAPH" --api-permissions "$ROLE=Role"
  az ad app permission admin-consent --id "<AZURE_CLIENT_ID>"
  ```
- `gcp-containerized/openai-firebase`: the Identity Toolkit API enabled and Identity Platform configured on the
  project (`roles/identityplatform.admin`, and `roles/serviceusage.serviceUsageAdmin` to enable the API).

Each suite reads what it needs beyond `AK_TEST_ENDPOINT` (the user pool client, a test client's secret, the web
API key) from `terraform output -json` in the example's `deploy/`.

## Maintenance

### Adding a New Test
Edit [`.github/integration-test-config.yaml`](integration-test-config.yaml):
```yaml
nightly:
  tests:
    # ... existing tests ...
    - type: api
      path: examples/api/my-new-example
```

### Changing Test Order
Simply reorder entries in the config file.

### Changing Schedule
Edit the cron expressions in:
- [`.github/workflows/integration-test.yaml`](workflows/integration-test.yaml) (nightly)
- [`.github/workflows/integration-test-weekly.yaml`](workflows/integration-test-weekly.yaml) (weekly)

## Validation

Run the validator before committing config changes:
```bash
python3 .github/scripts/validate_integration_config.py
```

