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
# files. agentkernel is the PyPI release the app's pyproject pins, or with AK_BENCH_BUILD_AK_LOCAL=true the ak-py/dist
# wheel, installed the way the examples' `local` mode does; the export leaves out the app's path source for ak-py and
# names agentkernel instead.
create_deployment_package() {
	local entrypoint="$1" dist="$W/dist_$1"
	echo "Creating $entrypoint deployment package..."
	pushd ../../../.. # benchmark/app
	rm -rf "$dist" "$dist.zip"
	mkdir -p "$dist"
	uv export --extra "$entrypoint" --no-hashes --no-dev --no-emit-package agentkernel >"$W/requirements.txt"
	echo "$AK_REQUIREMENT" >>"$W/requirements.txt"
	if [ "$BUILD_AK_LOCAL" != true ]; then
		uv pip install -r "$W/requirements.txt" --target="$dist" "${LAMBDA_TARGET[@]}"
	else
		uv pip install -r "$W/requirements.txt" --target="$dist" --find-links ../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel "${LAMBDA_TARGET[@]}"
		# Never deploy code other than the working tree, whatever uv resolved or reused from its cache
		diff -rq -x __pycache__ ../../ak-py/src/agentkernel "$dist/agentkernel" || {
			echo "agentkernel in dist_$entrypoint is not ak-py's working tree" >&2
			exit 1
		}
	fi
	cp identity.py config.yaml "deploy/aws/lambda/websocket/$entrypoint.py" "$dist/" # config.yaml names identity.py
	if [ "$entrypoint" = agent_runner ]; then cp agent.py mock_agent.py "$dist/"; fi
	if [ "${2:-}" = image ]; then
		cp deploy/aws/lambda/websocket/Dockerfile "$dist/"
		mkdir -p "$dist/insights_layer" # the Dockerfile copies it to /opt; left empty when Lambda Insights is off
		if [ "$LAMBDA_INSIGHTS" = True ]; then unzip -q "$W/insights_layer.zip" -d "$dist/insights_layer"; fi
		echo "  dist_$entrypoint: $(du -sm "$dist" | cut -f1) MB, before the base image"
	else
		(cd "$dist" && zip -rq "$dist.zip" .)
		echo "  dist_$entrypoint.zip: $(du -h "$dist.zip" | cut -f1) zipped, $(du -sm "$dist" | cut -f1) MB unzipped"
	fi
	popd || exit 1
}

BUILD_AK_LOCAL="${AK_BENCH_BUILD_AK_LOCAL:-false}"
# main.tf sets execution_mode = "websocket", which the pinned PyPI release (0.10.2) doesn't know
[ "$BUILD_AK_LOCAL" = true ] || { echo "the lambda websocket deployment needs --build-ak-local until an agentkernel release has execution.mode websocket" >&2; exit 1; }
# The app's pinned release (benchmark/app/pyproject.toml); the harness records the same pin as ak_version
AK_REQUIREMENT="$(grep -o '"agentkernel==[^"]*"' ../../../../pyproject.toml | tr -d '"' || true)"
[ -n "$AK_REQUIREMENT" ] || { echo "benchmark/app/pyproject.toml pins no agentkernel==<version>" >&2; exit 1; }
if [ "$BUILD_AK_LOCAL" = true ]; then # a fresh wheel from the working tree, as ak-py/build.sh builds it; never an older one
	(cd ../../../../../../ak-py && rm -rf dist && uv build)
	# Pinned to the wheel's version, so a higher PyPI release can't win over it
	AK_REQUIREMENT="agentkernel==$(basename ../../../../../../ak-py/dist/agentkernel-*.whl | cut -d- -f2)"
fi
mkdir -p "$W"
# Lambda attaches no layers to an image, so the runner's image gets the zips' layer itself: the same pinned version,
# downloaded from the region's ARN in the shared module
if [ "$LAMBDA_INSIGHTS" = True ]; then
	REGION="$(sed -n 's/^region *= *"\(.*\)"/\1/p' terraform.tfvars)"
	INSIGHTS_ARN="$(grep -o "\"$REGION\" *= *\"[^\"]*\"" ../modules/lambda_insights/main.tf | cut -d'"' -f4 || true)"
	[ -n "$INSIGHTS_ARN" ] || { echo "region $REGION has no Lambda Insights layer in benchmark/app/deploy/aws/lambda/modules/lambda_insights/main.tf; set host_settings.lambda.lambda_insights: false to deploy without it." >&2; exit 1; }
	INSIGHTS_URL="$(aws lambda get-layer-version-by-arn --region "$REGION" --arn "$INSIGHTS_ARN" --query Content.Location --output text)"
	curl -fsS -o "$W/insights_layer.zip" "$INSIGHTS_URL"
fi
create_deployment_package request_handler
create_deployment_package agent_runner image
create_deployment_package response_handler
create_deployment_package ws_connection_handler
rm -f "$W/requirements.txt" "$W/insights_layer.zip"

export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"
export TF_VAR_openai_api_key="${OPENAI_API_KEY:-}" # stored only for the real agent
tf_init
terraform apply -input=false -auto-approve
terraform output -json deployment >"$AK_BENCH_OUTPUT/deployment.json"
