#!/usr/bin/env bash
set -euo pipefail # exit if any command in this script fails

# Tears down what deploy.sh created, from the deployment's Terraform state; an empty state (deploy stopped early) is a
# no-op. Never reads deployment.json.
source ./terraform_env.sh

# Destroy reads neither value; placeholders keep the variables valid (the auth secret is empty after a finished teardown)
export TF_VAR_auth_secret="${AK_BENCH_AUTH_SECRET:-destroy-placeholder}"
export TF_VAR_openai_api_key="${OPENAI_API_KEY:-destroy-placeholder}"

# The module hashes each package at plan time, so it must exist; its content doesn't matter for a destroy
mkdir -p "$W/dist_agent_runner" # the runner's image folder
for entrypoint in request_handler response_handler ws_connection_handler; do
	[ -f "$W/dist_$entrypoint.zip" ] || : >"$W/dist_$entrypoint.zip"
done

tf_init
terraform destroy -input=false -auto-approve
rm -rf "$W"/dist_* "$W/terraform"
