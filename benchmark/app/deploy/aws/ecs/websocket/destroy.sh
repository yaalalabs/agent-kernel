#!/usr/bin/env bash
set -euo pipefail # exit if any command in this script fails

# Tears down what deploy.sh created, from the deployment's Terraform state; an empty state (deploy stopped early) is a
# no-op. Then deletes the Container Insights log group ECS made itself. Never reads deployment.json.
source ./terraform_env.sh

# Destroy reads neither value; placeholders keep the variables valid (the auth secret is empty after a finished teardown)
export TF_VAR_auth_secret="${AK_BENCH_AUTH_SECRET:-destroy-placeholder}"
export TF_VAR_openai_api_key="${OPENAI_API_KEY:-destroy-placeholder}"

# The module hashes each image folder at plan time, so it must exist; its content doesn't matter for a destroy
mkdir -p "$W/dist_rest_service" "$W/dist_agent_runner"

tf_init
# Nothing deployed (deploy stopped before apply): no cluster, so no Container Insights group to wait for
if [ -z "$(terraform state list)" ]; then
	echo "empty Terraform state: nothing to destroy"
	rm -rf "$W"/dist_* "$W/terraform"
	exit 0
fi
terraform destroy -input=false -auto-approve

# ECS creates this group itself and can recreate it from buffered metrics after the cluster is gone (design DD6)
G="/aws/ecs/containerinsights/$PREFIX/performance"
delete_insights_group() {
	local out
	out="$(aws logs delete-log-group --region "$REGION" --log-group-name "$G" 2>&1)" && return 0
	grep -q ResourceNotFoundException <<<"$out" && return 0
	echo "$out" >&2
	exit 1
}
echo "waiting 180 s before deleting $G"
sleep 180
delete_insights_group
echo "waiting 120 s for a late recreate of $G"
sleep 120
delete_insights_group

rm -rf "$W"/dist_* "$W/terraform"
