#!/bin/sh
set -eu

# Render's Docker command field handles this script path reliably; keep shell
# sequencing here instead of embedding a quoted command in render.yaml.
python -m app.runtime_entry migrate

# Control-plane API keys use a distinct database and migration history.
# Fail startup if the staging-only feature is enabled but its secret is absent
# or the control migration cannot be applied.
if [ "${CONTROL_PLANE_API_KEYS_ENABLED:-false}" = "true" ]; then
    python -m app.runtime_entry migrate-control
fi

python -m app.runtime_entry worker &
worker_pid=$!

cleanup() {
    kill "$worker_pid" 2>/dev/null || true
    wait "$worker_pid" 2>/dev/null || true
}

trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

python -m app.runtime_entry api
