#!/bin/bash
set -eo pipefail # exit if any command in this script fails

# Two ECS services, each a container image that Terraform builds from its dist-* directory:
#   rest service   serves the API, puts each chat request on the SQS input queue and returns the reply
#   agent runner   runs the agent for each queued request
#
# Pass `local` as the first argument to install agentkernel from ../ak-py/dist instead of PyPI.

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
		uv pip install -r requirements.txt --target="dist-${service}/data" --find-links ../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel
	fi
	cp -r "$@" config.yaml "dist-${service}/data"
	popd || exit 1
	cp "Dockerfile.${service}" "../dist-${service}/Dockerfile"
}

# The agent runner ships the RAG index; build it first.
pushd ../
./build_index.sh --rebuild
uv export --no-dev --no-hashes >requirements.txt
popd || exit 1

create_deployment_package rest-service app_rest_service.py
create_deployment_package agent-runner app_agent_runner.py app.py rag_loader.py rag_system.py tool.py rag_storage

rm -f ../requirements.txt

terraform init
terraform apply
