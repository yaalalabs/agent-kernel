#!/usr/bin/env bash
set -euo pipefail # exit if any command in this script fails

# Builds one image folder per ECS service (dist_<entry>: a Dockerfile and app/, the installed packages and the app
# files), deploys them with Terraform, which builds and pushes the images, and writes $AK_BENCH_OUTPUT/deployment.json.
# TARGET picks wheels for the images (linux/amd64, Python 3.12), not for the machine running this script.
# The dists go under $AK_BENCH_OUTPUT/ecs ($W), so two deployments of this folder never share them.
source ./terraform_env.sh

TARGET=(--python-platform x86_64-manylinux_2_34 --python-version 3.12)

# $1 = the entry file, which is also the app's pyproject extra holding that service's dependencies. Only the agent
# runner imports agent.py, so only it gets the agent's files. agentkernel is the PyPI release the app's pyproject
# pins, or with AK_BENCH_BUILD_AK_LOCAL=true the ak-py/dist wheel, installed the way the examples' `local` mode does;
# the export leaves out the app's path source for ak-py and names agentkernel instead.
create_image_folder() {
	local entrypoint="$1" dist="$W/dist_$1"
	echo "Creating $entrypoint image folder..."
	pushd ../../../.. # benchmark/app
	rm -rf "$dist"
	mkdir -p "$dist/app"
	uv export --extra "$entrypoint" --no-hashes --no-dev --no-emit-package agentkernel >"$W/requirements.txt"
	echo "$AK_REQUIREMENT" >>"$W/requirements.txt"
	if [ "$BUILD_AK_LOCAL" != true ]; then
		uv pip install -r "$W/requirements.txt" --target="$dist/app" "${TARGET[@]}"
	else
		uv pip install -r "$W/requirements.txt" --target="$dist/app" --find-links ../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel "${TARGET[@]}"
		# Never deploy code other than the working tree, whatever uv resolved or reused from its cache
		diff -rq -x __pycache__ ../../ak-py/src/agentkernel "$dist/app/agentkernel" || {
			echo "agentkernel in dist_$entrypoint is not ak-py's working tree" >&2
			exit 1
		}
	fi
	cp identity.py config.yaml "deploy/aws/ecs/websocket/$entrypoint.py" "$dist/app/" # config.yaml names identity.py
	if [ "$entrypoint" = agent_runner ]; then cp agent.py mock_agent.py "$dist/app/"; fi
	cp "deploy/aws/ecs/websocket/Dockerfile.$entrypoint" "$dist/Dockerfile"
	echo "  dist_$entrypoint: $(du -sm "$dist" | cut -f1) MB, before the base image"
	popd || exit 1
}

BUILD_AK_LOCAL="${AK_BENCH_BUILD_AK_LOCAL:-false}"
# main.tf sets execution_mode = "websocket" and config.yaml logs TRACE, which the pinned PyPI release (0.10.2) refuses
[ "$BUILD_AK_LOCAL" = true ] || { echo "the ecs websocket deployment needs --build-ak-local until an agentkernel release has execution.mode websocket and TRACE" >&2; exit 1; }
# The app's pinned release (benchmark/app/pyproject.toml); the harness records the same pin as ak_version
AK_REQUIREMENT="$(grep -o '"agentkernel==[^"]*"' ../../../../pyproject.toml | tr -d '"' || true)"
[ -n "$AK_REQUIREMENT" ] || { echo "benchmark/app/pyproject.toml pins no agentkernel==<version>" >&2; exit 1; }
if [ "$BUILD_AK_LOCAL" = true ]; then # a fresh wheel from the working tree, as ak-py/build.sh builds it; never an older one
	(cd ../../../../../../ak-py && rm -rf dist && uv build)
	# Pinned to the wheel's version, so a higher PyPI release can't win over it
	AK_REQUIREMENT="agentkernel==$(basename ../../../../../../ak-py/dist/agentkernel-*.whl | cut -d- -f2)"
fi
mkdir -p "$W"
create_image_folder rest_service
create_image_folder agent_runner
rm -f "$W/requirements.txt"

export TF_VAR_auth_secret="$AK_BENCH_AUTH_SECRET"
if [ -z "${AK_BENCH_MOCK_AGENT_MAX_DELAY_S:-}" ]; then
	export TF_VAR_openai_api_key="${OPENAI_API_KEY:-}" # stored only for the real agent
fi
tf_init
terraform apply -input=false -auto-approve
terraform output -json deployment >"$W/terraform-output.json"

# Per tier: wait for its tasks to run, then read its family and true log group from the deployed task definition (design DD7)
for tier in rest_service runner; do
	CLUSTER="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["resources"][sys.argv[2]]["cluster"])' "$W/terraform-output.json" "$tier")"
	SERVICE="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["resources"][sys.argv[2]]["service"])' "$W/terraform-output.json" "$tier")"
	# apply returns before the tasks run; a step that starts first would take 0 running as its start count
	aws ecs wait services-stable --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE"
	TD="$(aws ecs describe-services --region "$REGION" --cluster "$CLUSTER" --services "$SERVICE" --query 'services[0].taskDefinition' --output text)"
	aws ecs describe-task-definition --region "$REGION" --task-definition "$TD" --query taskDefinition --output json >"$W/td_$tier.json"
done

# Written to a temporary file first, so a failed merge never leaves a partial deployment.json
python3 - "$W" >"$W/deployment.json" <<'PY'
import json
import sys

w = sys.argv[1]
deployment = json.load(open(f"{w}/terraform-output.json"))
for tier in ("rest_service", "runner"):
    td = json.load(open(f"{w}/td_{tier}.json"))
    groups = [
        c["logConfiguration"]["options"]["awslogs-group"]
        for c in td["containerDefinitions"]
        if c.get("logConfiguration", {}).get("logDriver") == "awslogs"
    ]
    if len(groups) != 1:
        sys.exit(f"task definition {td['family']} has {len(groups)} awslogs containers, expected 1")
    deployment["resources"][tier]["task_family"] = td["family"]
    deployment["logs"][tier] = groups[0]
print(json.dumps(deployment, indent=2))
PY
mv "$W/deployment.json" "$AK_BENCH_OUTPUT/deployment.json"
rm -f "$W/terraform-output.json" "$W"/td_*.json
