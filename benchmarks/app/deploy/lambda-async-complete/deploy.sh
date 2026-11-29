#!/usr/bin/env bash
set -euo pipefail # exit if any command in this script fails

# Builds one zip per Lambda, the way the examples build their dist_* packages, then deploys them with Terraform and
# writes $AK_BENCH_OUTPUT/deployment.json. Zips, not images: the Lambda Insights layer only applies to zip functions.
# LAMBDA_TARGET picks wheels for the Lambda runtime (x86_64, Python 3.12), not for the machine running this script.
# The dists go under $AK_BENCH_OUTPUT/lambda ($W), so two deployments of this folder never share them.
source ./terraform_env.sh

LAMBDA_TARGET=(--python-platform x86_64-manylinux_2_34 --python-version 3.12)

# $1 = the entry file. Every function imports agent.py, so all four get the app's dependencies, plus agentkernel[aws]
# for the Lambda handlers. The app takes agentkernel from this branch's ak-py: --no-editable copies it into the zip
# instead of linking to the source.
create_deployment_package() {
	local entrypoint="$1" dist="$W/dist_$1"
	echo "Creating $entrypoint deployment package..."
	pushd ../.. # benchmarks/app
	rm -rf "$dist" "$dist.zip"
	mkdir -p "$dist"
	uv export --no-hashes --no-dev --no-editable >"$W/requirements.txt"
	uv pip install -r "$W/requirements.txt" "../../ak-py[aws]" --target="$dist" "${LAMBDA_TARGET[@]}"
	cp agent.py mock_agent.py identity.py config.yaml "deploy/lambda-async-complete/$entrypoint.py" "$dist/"
	cd "$dist" && zip -rq "$dist.zip" .
	popd || exit 1
	echo "  dist_$entrypoint.zip: $(du -h "$dist.zip" | cut -f1) zipped, $(du -sm "$dist" | cut -f1) MB unzipped"
}

mkdir -p "$W"
create_deployment_package request_handler
create_deployment_package agent_runner
create_deployment_package response_handler
create_deployment_package ws_connection_handler
rm -f "$W/requirements.txt"

export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"
export TF_VAR_openai_api_key="${OPENAI_API_KEY:-}" # stored only for the real agent
tf_init
terraform apply -input=false -auto-approve
terraform output -json deployment >"$AK_BENCH_OUTPUT/deployment.json"
