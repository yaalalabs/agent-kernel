#!/bin/bash
set -eo pipefail # exit if any command in this script fails

# Two ECS services, each a container image built from its dist-* directory and pushed to ECR here:
#   rest service   serves the API, puts each chat request on the SQS input queue and returns the reply
#   agent runner   runs the agent for each queued request
#
# Pass `local` as the first argument to install agentkernel from ../../../ak-py/dist instead of PyPI.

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
		uv pip install -r requirements.txt --target="dist-${service}/data" --find-links ../../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel
	fi
	cp -r "$@" config.yaml "dist-${service}/data"
	popd || exit 1
	cp "Dockerfile.${service}" "../dist-${service}/Dockerfile"
}

push_to_ecr() {
	# $1 = image URI to push, $2 = directory holding its Dockerfile
	AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
	aws ecr get-login-password --region "$AWS_REGION" |
		docker login --username AWS --password-stdin \
			"${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

	docker buildx build \
		--platform linux/amd64 \
		--provenance=false \
		--tag "$1" \
		--push \
		-f "$2/Dockerfile" \
		"$2"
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
	if ! aws ecs wait services-stable --cluster "$cluster" --services $services --region "$region"; then
		echo "ECS services did not reach a stable state"
		return 1
	fi
	echo "ECS services are stable and serving traffic."
}

pushd ../
uv export --no-dev --no-hashes >requirements.txt
popd || exit 1

create_deployment_package rest-service app_rest_service.py
create_deployment_package agent-runner app_agent_runner.py

rm -f ../requirements.txt

# Both images go to the repository ecr_image_uri names: the rest service's under that tag, the agent runner's
# under the tag agent-runner.
AWS_REGION=$(read_tfvar region)
REST_SERVICE_IMAGE=$(read_tfvar ecr_image_uri)
AGENT_RUNNER_IMAGE="${REST_SERVICE_IMAGE%:*}:agent-runner"
push_to_ecr "$REST_SERVICE_IMAGE" ../dist-rest-service
push_to_ecr "$AGENT_RUNNER_IMAGE" ../dist-agent-runner

terraform init
terraform apply -var "agent_runner_ecr_image_uri=${AGENT_RUNNER_IMAGE}"

wait_for_ecs_stable
