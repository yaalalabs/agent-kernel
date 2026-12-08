#!/bin/bash
set -eo pipefail # exit if any command in this script fails

# Three Lambdas, each a container image that Terraform builds and pushes itself (package_type = "Image",
# package_path pointing at its dist_* directory), so Docker must be running:
#   request handler   accepts the HTTP request and puts it on the SQS input queue
#   agent runner      runs the agent for each queued request and sends the reply to the output queue
#   response handler  stores each reply where the request handler waits for it
#
# Pass `local` as the first argument to install agentkernel from ../../../ak-py/dist instead of PyPI.

LOCAL_BUILD=${1-}

# $1 = tier (request_handler, agent_runner or response_handler); the rest = files copied beside config.yaml
create_deployment_package() {
	local tier="$1"
	shift
	echo "Creating ${tier} deployment package..."
	pushd ../
	rm -rf "dist_${tier}"
	mkdir -p "dist_${tier}/data"
	if [[ ${LOCAL_BUILD} != "local" ]]; then
		uv pip install -r requirements.txt --target="dist_${tier}/data"
	else
		uv pip install -r requirements.txt --target="dist_${tier}/data" --find-links ../../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel
	fi
	cp -r "$@" config.yaml "dist_${tier}/data"
	popd || exit 1
	cp "Dockerfile.${tier}" "../dist_${tier}/Dockerfile"
}

pushd ../
uv export --no-dev --no-hashes >requirements.txt
popd || exit 1

create_deployment_package request_handler lambda_request_handler.py
create_deployment_package agent_runner lambda_agent_runner.py
create_deployment_package response_handler lambda_response_handler.py

# Create auth deployment package
echo "Creating auth deployment package..."
create_auth_deployment_package() {
    pushd ../
    rm -rf dist_auth dist_auth.zip
    mkdir -p dist_auth
    if [[ ${1-} != "local" ]]; then
        uv pip install --force-reinstall --no-deps agentkernel[api,aws,auth] --target=dist_auth
    else
        uv pip install --no-deps --target=dist_auth --find-links ../../../ak-py/dist --upgrade-package agentkernel --reinstall-package agentkernel agentkernel[api,aws,auth]
    fi
    uv pip install --group auth --target=dist_auth
    # The authorizer reads the identity block from config.yaml.
    cp -r lambda_auth.py config.yaml dist_auth/
    cd dist_auth && zip -r ../dist_auth.zip .
    popd || exit 1
}

create_auth_deployment_package "$LOCAL_BUILD"

rm -f ../requirements.txt

terraform init
terraform apply
