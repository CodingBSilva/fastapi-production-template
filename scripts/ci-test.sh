#!/bin/sh
# Lint and test inside a pinned Python container, so the result does not depend
# on whichever Python (if any) is installed on the CI host or your laptop.
#
# Requirements: Docker. Run from the repository root:  sh scripts/ci-test.sh
set -eu

PYTHON_IMAGE="${PYTHON_IMAGE:-python:3.12-slim}"

# --user keeps files created by the container (.pytest_cache, .coverage) owned
# by the CI user instead of root, so the runner can clean the workspace later.
docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e PIP_CACHE_DIR=/tmp/pip-cache \
  -v "$PWD":/work -w /work \
  "$PYTHON_IMAGE" \
  sh -c "pip install --user -r requirements-dev.txt \
    && python -m black --check . \
    && python -m flake8 . \
    && python -m pytest -v --cov=app --cov-report=term-missing"
