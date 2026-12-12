#!/bin/sh
# Build the production image and tag it.
#
# Usage:  sh scripts/ci-build.sh [tag]      (default tag: local)
# Result: <IMAGE_NAME>:<tag>
#
# `latest` is only (re)tagged when you ask for it with TAG_LATEST=1. Otherwise a
# build of a feature branch on a shared Docker host could silently replace the
# image that `latest` points to. (Passing `latest` as the tag itself is explicit
# and always allowed.)
set -eu

IMAGE_NAME="${IMAGE_NAME:-fastapi-production-template}"
TAG="${1:-local}"

docker build --target runner -t "$IMAGE_NAME:$TAG" .

if [ "${TAG_LATEST:-0}" = "1" ]; then
  docker tag "$IMAGE_NAME:$TAG" "$IMAGE_NAME:latest"
fi
