#!/usr/bin/env bash
# Read-only staging verification. Never prints the platform key, never enables command tracing.
# Requires PLATFORM_API_KEY in the environment. Optional: STAGING_BASE_URL, VERIFY_NUMBER.
set -euo pipefail

BASE_URL="${STAGING_BASE_URL:-https://agent-platform-staging.onrender.com}"
NUMBER="${VERIFY_NUMBER:-+16282835034}"
TIMEOUT=20

if [[ -z "${PLATFORM_API_KEY:-}" ]]; then
  echo "FAIL: PLATFORM_API_KEY is not set in the environment" >&2
  exit 2
fi

failures=0
body_file="$(mktemp)"
trap 'rm -f "$body_file"' EXIT

check() {
  # check <label> <expected-status> <curl-args...>
  local label="$1" expected="$2"; shift 2
  local status
  status="$(curl -sS --max-time "$TIMEOUT" -o "$body_file" -w '%{http_code}' "$@" || echo "000")"
  if [[ "$status" == "$expected" ]]; then
    echo "PASS  $label -> $status"
  else
    echo "FAIL  $label -> $status (expected $expected)"
    failures=$((failures + 1))
  fi
}

# 1. Readiness: the service is up and its dependencies answer.
check "GET /ready" 200 "$BASE_URL/ready"

# 2. Auth boundary: no key must be refused.
check "GET /voice/resolve-number without key" 401 \
  "$BASE_URL/voice/resolve-number?to=${NUMBER//+/%2B}"

# 3. Authenticated lookup. The key goes through a curl config read from stdin, so it never
#    appears in the process list or in this script's output.
status="$(printf 'header = "Authorization: Bearer %s"\n' "$PLATFORM_API_KEY" \
  | curl -sS --max-time "$TIMEOUT" -K - -o "$body_file" -w '%{http_code}' \
      "$BASE_URL/voice/resolve-number?to=${NUMBER//+/%2B}" || echo "000")"
if [[ "$status" == "200" ]]; then
  if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert set(d)=={"tenant_id","business_id"}' "$body_file" 2>/dev/null; then
    echo "PASS  GET /voice/resolve-number with key -> 200 (body has exactly tenant_id and business_id; values not printed)"
  else
    echo "FAIL  GET /voice/resolve-number with key -> 200 but body shape is unexpected (values not printed)"
    failures=$((failures + 1))
  fi
else
  echo "FAIL  GET /voice/resolve-number with key -> $status (expected 200)"
  failures=$((failures + 1))
fi

if (( failures > 0 )); then
  echo "RESULT: $failures check(s) failed"
  exit 1
fi
echo "RESULT: all staging checks passed"
