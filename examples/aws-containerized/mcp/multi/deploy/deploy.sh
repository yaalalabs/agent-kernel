#!/bin/bash
set -eo pipefail # exit if any command in this script fails

# Two ECS services, each a container image that Terraform builds from its dist-* directory:
#   rest service   serves the API, puts each chat request on the SQS input queue and returns the reply
#   agent runner   runs the agent for each queued request
#
# Pass `local` as the first argument to install agentkernel from ../../../../ak-py/dist instead of PyPI.

LOCAL_BUILD=${1-}

# $1 = service (rest-service or agent-runner); the rest = files copied beside config.yaml
create_deployment_package() {
	local service="$1"
	shift
	echo "Creating ${service} deployment package..."
	pushd ../
	rm -rf "dist-${service}"
	mkdir -p "dist-${service}/data"
	if [[ ${LOCAL_BUILD} != "local" ]]; then
		uv pip install -r requirements.txt --target="dist-${service}/data"
	else
		uv pip install -r requirements.txt --target="dist-${service}/data" --find-links ../../../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel
	fi
	cp -r "$@" config.yaml "dist-${service}/data"
	popd || exit 1
	cp "Dockerfile.${service}" "../dist-${service}/Dockerfile"
}

function read_tfvar() {
	awk -F'=' -v k="$1" '$1 ~ "^[[:space:]]*"k"[[:space:]]*$" {gsub(/[" ]/, "", $2); print $2; exit}' terraform.tfvars
}

function wait_for_ecs_stable() {
	local region prefix cluster services
	region=$(read_tfvar region)
	prefix=$(read_tfvar prefix)
	cluster="${prefix}"

	echo "Resolving ECS services in cluster '${cluster}' (region ${region})..."
	services=$(aws ecs list-services --cluster "$cluster" --region "$region" \
		--query 'serviceArns' --output text)
	if [[ -z "$services" || "$services" == "None" ]]; then
		echo "Could not find any ECS service in cluster '${cluster}'"
		return 1
	fi

	echo "Waiting for ECS services to become stable: ${services}"
	# Word-splitting on $services is intentional: one --services arg per ARN.
	if ! aws ecs wait services-stable --cluster "$cluster" --services $services --region "$region"; then
		echo "ECS services did not reach a stable state"
		return 1
	fi
	echo "ECS services are stable and serving traffic."
}

pushd ../
uv export --no-dev --no-hashes >requirements.txt
popd || exit 1

create_deployment_package rest-service server.py app_agents.py
create_deployment_package agent-runner app_agent_runner.py app_agents.py

rm -f ../requirements.txt

terraform init
terraform apply

wait_for_ecs_stable
