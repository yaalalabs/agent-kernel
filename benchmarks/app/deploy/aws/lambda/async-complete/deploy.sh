#!/usr/bin/env bash
set -euo pipefail # exit if any command in this script fails

# Builds one package per Lambda, the way the examples build their dist_* packages, then deploys them with Terraform
# and writes $AK_BENCH_OUTPUT/deployment.json. The agent runner is an image (dist_agent_runner + the Dockerfile, built
# and pushed by Terraform); the other three are zips with the Lambda Insights layer.
# LAMBDA_TARGET picks wheels for the Lambda runtime (x86_64, Python 3.12), not for the machine running this script.
# The dists go under $AK_BENCH_OUTPUT/lambda ($W), so two deployments of this folder never share them.
source ./terraform_env.sh

LAMBDA_TARGET=(--python-platform x86_64-manylinux_2_34 --python-version 3.12)
# The same rule as main.tf's local.lambda_insights: on unless host_settings.lambda.lambda_insights is false (Terraform
# also reads the string "false" as false)
LAMBDA_INSIGHTS="$(python3 -c 'import json, sys
try: print(str(json.loads(sys.argv[1]).get("lambda_insights", True)).lower() != "false")
except Exception: print(True)' "${AK_BENCH_HOST_SETTINGS:-}")"

# $1 = the entry file, which is also the app's pyproject extra holding that function's dependencies; $2 = "image" for
# the folder the Dockerfile builds, else a zip. Only the agent runner imports agent.py, so only it gets the agent's
# files. The app takes agentkernel from this branch's ak-py: --no-editable copies it into the package instead of
# linking to the source.
create_deployment_package() {
	local entrypoint="$1" dist="$W/dist_$1"
	echo "Creating $entrypoint deployment package..."
	pushd ../../../.. # benchmarks/app
	rm -rf "$dist" "$dist.zip"
	mkdir -p "$dist"
	uv export --extra "$entrypoint" --no-hashes --no-dev --no-editable >"$W/requirements.txt"
	uv pip install -r "$W/requirements.txt" --target="$dist" "${LAMBDA_TARGET[@]}"
	cp identity.py config.yaml "deploy/aws/lambda/async-complete/$entrypoint.py" "$dist/" # config.yaml names identity.py
	if [ "$entrypoint" = agent_runner ]; then cp agent.py mock_agent.py "$dist/"; fi
	if [ "${2:-}" = image ]; then
		cp deploy/aws/lambda/async-complete/Dockerfile "$dist/"
		if [ "$LAMBDA_INSIGHTS" = True ]; then : >"$dist/.lambda_insights"; fi # the Dockerfile installs the extension
		echo "  dist_$entrypoint: $(du -sm "$dist" | cut -f1) MB, before the base image"
	else
		(cd "$dist" && zip -rq "$dist.zip" .)
		echo "  dist_$entrypoint.zip: $(du -h "$dist.zip" | cut -f1) zipped, $(du -sm "$dist" | cut -f1) MB unzipped"
	fi
	popd || exit 1
}

mkdir -p "$W"
create_deployment_package request_handler
create_deployment_package agent_runner image
create_deployment_package response_handler
create_deployment_package ws_connection_handler
rm -f "$W/requirements.txt"

export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"
export TF_VAR_openai_api_key="${OPENAI_API_KEY:-}" # stored only for the real agent
tf_init
terraform apply -input=false -auto-approve
terraform output -json deployment >"$AK_BENCH_OUTPUT/deployment.json"
