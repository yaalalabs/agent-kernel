# Sourced by deploy.sh and destroy.sh, so both give Terraform the same inputs: the deployment's working dir and the
# AK_BENCH_* inputs as TF_VAR_*. The harness passes destroy.sh the same AK_BENCH_* values deploy.sh got.
W="$AK_BENCH_OUTPUT/lambda"
export TF_DATA_DIR="$W/terraform"
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$HOME/.terraform.d/plugin-cache}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

export TF_VAR_deployment_id="$AK_BENCH_DEPLOYMENT_ID"
# Holds deploy.sh's packages. Relative to this folder: the module's ECR build reads it as "<path.root>/<path>".
TF_VAR_dist_dir="$(python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1]))' "$W")"
export TF_VAR_dist_dir
export TF_VAR_host_settings="$AK_BENCH_HOST_SETTINGS"
if [ -n "${AK_BENCH_MOCK_AGENT_MAX_DELAY_S:-}" ]; then
	export TF_VAR_mock_min_delay_s="$AK_BENCH_MOCK_AGENT_MIN_DELAY_S"
	export TF_VAR_mock_max_delay_s="$AK_BENCH_MOCK_AGENT_MAX_DELAY_S"
else
	# a stale value from the caller's shell must not deploy the MockAgent
	unset TF_VAR_mock_min_delay_s TF_VAR_mock_max_delay_s
fi

tf_init() {
	terraform init -input=false -backend-config="key=benchmarks/lambda-websocket/$AK_BENCH_DEPLOYMENT_ID/terraform.tfstate"
}
