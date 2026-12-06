#!/usr/bin/env bash
# Runs every pytest file under plugins/reporails/tests. Extra arguments go to pytest.
# Set PYTEST_WRAPPER to a command to run pytest under (for example a memory cap).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# shellcheck disable=SC2086
exec ${PYTEST_WRAPPER:-} uv run --with pytest pytest plugins/reporails/tests -q "$@"
