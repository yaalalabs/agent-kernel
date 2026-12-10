#!/bin/bash
set -euo pipefail

# Three Lambdas, each a container image Terraform builds from its dist_* directory:
#   request handler   accepts the HTTP request and puts it on the SQS input queue
#   agent runner      runs the agent for each queued request and sends the reply to the output queue
#   response handler  stores each reply where the request handler waits for it

# $1 = tier (request_handler, agent_runner or response_handler); the rest = files its image needs
create_build_context() {
	local tier="$1"
	shift
	echo "Creating ${tier} image build context..."
	rm -rf "dist_${tier}"
	mkdir -p "dist_${tier}"
	cp requirements.txt "$@" "dist_${tier}/"
	cp "deploy/Dockerfile.${tier}" "dist_${tier}/Dockerfile"
}

pushd ../ >/dev/null
uv export --no-dev --no-hashes >requirements.txt
create_build_context request_handler config.yaml lambda_request_handler.py
create_build_context agent_runner agent.py config.yaml lambda_agent_runner.py tool.py
create_build_context response_handler config.yaml lambda_response_handler.py
rm -f requirements.txt
popd >/dev/null || exit 1

terraform init
terraform apply
