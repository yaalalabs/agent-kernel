#!/bin/bash

# Builds the three container images the Helm chart deploys (rest-gateway, agent-runner, and
# ws-gateway for the WebSocket modes):
#
#   ./package.sh [local] [nats|kafka]
#
#   local        install agentkernel from ../../../../ak-py/dist instead of the published release
#   nats|kafka   which config variant to bake in as config.yaml (default: nats)
#
# Mirrors examples/aws-containerized/openai-stream-queue-mode/deploy/deploy.sh: dependencies
# are staged into dist-*/data with pip's --target layout and copied into python:3.12-slim.
# The images run on Linux whatever the build host is, so uv cross-installs for the Linux
# platform matching the host architecture (Docker builds target it by default).

set -euo pipefail

MODE="${1-}"
TRANSPORT="${2-nats}"
if [[ $MODE != "local" && -n $MODE ]]; then
  TRANSPORT="$MODE"
  MODE=""
fi
if [[ $TRANSPORT != "nats" && $TRANSPORT != "kafka" ]]; then
  echo "usage: ./package.sh [local] [nats|kafka]" >&2
  exit 2
fi

# manylinux_2_28 because confluent-kafka ships no older-tagged wheels; python:3.12-slim
# (Debian bookworm, glibc 2.36) satisfies it comfortably.
case "$(uname -m)" in
  arm64 | aarch64) PLATFORM="aarch64-manylinux_2_28" ;;
  *) PLATFORM="x86_64-manylinux_2_28" ;;
esac

IMAGE_TAG="${IMAGE_TAG-dev}"

create_deployment_package() {
  local component="$1" entry="$2"
  shift 2
  local dist="dist-${component}"

  pushd ../

  rm -rf "$dist"
  mkdir -p "$dist/data"
  if [[ $MODE != "local" ]]; then
    uv pip install -r requirements.txt --target="$dist/data" \
      --python-platform "$PLATFORM" --python-version 3.12 --only-binary :all:
  else
    uv pip install -r requirements.txt --target="$dist/data" \
      --python-platform "$PLATFORM" --python-version 3.12 --only-binary :all: \
      --find-links ../../../ak-py/dist
    uv pip install --force-reinstall --no-deps --no-index --no-cache --target="$dist/data" \
      --find-links ../../../ak-py/dist agentkernel
  fi
  cp "$entry" "$@" "$dist/data/"
  cp "config.${TRANSPORT}.yaml" "$dist/data/config.yaml"

  popd

  cp "Dockerfile.${component}" "../${dist}/Dockerfile"
  docker build -t "ak-example-${component}:${IMAGE_TAG}" "../${dist}"
}

pushd ../
uv export --no-hashes --no-dev > requirements.txt
popd

create_deployment_package rest-gateway app_rest_gateway.py app_agents.py
create_deployment_package agent-runner app_agent_runner.py app_agents.py
create_deployment_package ws-gateway app_ws_gateway.py

rm -f ../requirements.txt

echo
echo "Built ak-example-rest-gateway:${IMAGE_TAG}, ak-example-agent-runner:${IMAGE_TAG}, and ak-example-ws-gateway:${IMAGE_TAG} (config: ${TRANSPORT})"
