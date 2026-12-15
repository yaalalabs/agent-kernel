# Sourced by deploy.sh and destroy.sh, so both give Terraform the same inputs: the deployment's working dir and the
# AK_BENCH_* inputs as TF_VAR_*. The harness passes destroy.sh the same AK_BENCH_* values deploy.sh got.
W="$AK_BENCH_OUTPUT/ecs"
export TF_DATA_DIR="$W/terraform"
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

export TF_VAR_deployment_id="$AK_BENCH_DEPLOYMENT_ID"
# Resource names: akb- + 12 hex chars of SHA-256 of the deployment id (16 chars; ALB / target group names allow 32)
PREFIX="$(python3 -c 'import hashlib, sys; print("akb-" + hashlib.sha256(sys.argv[1].encode()).hexdigest()[:12])' "$AK_BENCH_DEPLOYMENT_ID")"
export TF_VAR_prefix="$PREFIX"
# The same region Terraform deploys to, for deploy.sh's and destroy.sh's AWS CLI calls
REGION="$(sed -n 's/^region *= *"\(.*\)"/\1/p' terraform.tfvars)"
# Holds deploy.sh's image folders. Relative to this folder: the module's ECR build reads it as "<path.root>/<path>".
TF_VAR_dist_dir="$(python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1]))' "$W")"
export TF_VAR_dist_dir
if [ -n "${AK_BENCH_MOCK_AGENT_MAX_DELAY_S:-}" ]; then
	export TF_VAR_mock_min_delay_s="$AK_BENCH_MOCK_AGENT_MIN_DELAY_S"
	export TF_VAR_mock_max_delay_s="$AK_BENCH_MOCK_AGENT_MAX_DELAY_S"
fi

tf_init() {
	terraform init -input=false -backend-config="key=benchmarks/ecs-websocket/$AK_BENCH_DEPLOYMENT_ID/terraform.tfstate"
}
