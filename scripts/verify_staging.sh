#!/usr/bin/env bash
# Read-only staging verification. Never prints platform key or hash, never enables command tracing.
# Requires PLATFORM_API_KEY and VOICE_GATEWAY_KEY_SHA256 in the staging environment.
# Optional: STAGING_BASE_URL, VERIFY_NUMBER.
set -euo pipefail

BASE_URL="${STAGING_BASE_URL:-https://agent-platform-staging.onrender.com}"
NUMBER="${VERIFY_NUMBER:-+16282835034}"
REQUEST_TIMEOUT=30
READY_TIMEOUT=90
READY_INTERVAL=5

if [[ -z "${PLATFORM_API_KEY:-}" ]]; then
  echo "FAIL: PLATFORM_API_KEY is not set in the environment" >&2
  exit 2
fi
if [[ -z "${VOICE_GATEWAY_KEY_SHA256:-}" ]]; then
  echo "FAIL: VOICE_GATEWAY_KEY_SHA256 is not set in the staging environment" >&2
  exit 2
fi
if [[ ! "${VOICE_GATEWAY_KEY_SHA256}" =~ ^[[:xdigit:]]{64}$ ]]; then
  echo "FAIL: VOICE_GATEWAY_KEY_SHA256 must be a 64-character SHA-256 hex digest (value not printed)" >&2
  exit 2
fi

computed_hash="$(printf '%s' "$PLATFORM_API_KEY" | sha256sum | awk '{print $1}')"
if [[ "${computed_hash,,}" != "${VOICE_GATEWAY_KEY_SHA256,,}" ]]; then
  echo "FAIL: staging raw gateway key does not match configured SHA-256 digest (values withheld)"
  exit 1
fi
unset computed_hash
echo "PASS: staging gateway key and SHA-256 digest align (values withheld)"

failures=0
body_file="$(mktemp)"
trap 'rm -f "$body_file"' EXIT

# Retry only transport failures (HTTP code 000) and explicitly transient 5xx statuses.
request_status() {
  local output_file="$1"; shift
  local attempt status
  for attempt in 1 2 3; do
    status="$(curl -sS --max-time "$REQUEST_TIMEOUT" -o "$output_file" -w '%{http_code}' "$@" || true)"
    if [[ "$status" != "000" && "$status" != "502" && "$status" != "503" && "$status" != "504" ]]; then
      printf '%s' "$status"
      return 0
    fi
    if (( attempt < 3 )); then sleep 2; fi
  done
  printf '%s' "$status"
}

# Poll readiness for up to 90 seconds. Do not run downstream checks until HTTP 200.
ready_elapsed=0
ready_status="000"
while (( ready_elapsed <= READY_TIMEOUT )); do
  ready_status="$(curl -sS --max-time "$REQUEST_TIMEOUT" -o "$body_file" -w '%{http_code}' "$BASE_URL/ready" || true)"
  if [[ "$ready_status" == "200" ]]; then
    echo "PASS: GET /ready -> 200 (service ready)"
    break
  fi
  if (( ready_elapsed >= READY_TIMEOUT )); then
    echo "FAIL: GET /ready did not return 200 within ${READY_TIMEOUT}s (last status ${ready_status})"
    failures=$((failures + 1))
    break
  fi
  sleep "$READY_INTERVAL"
  ready_elapsed=$((ready_elapsed + READY_INTERVAL))
done

# 401 auth boundary: retries only transient transport/5xx errors; non-transient responses fail immediately.
status="$(request_status "$body_file" "$BASE_URL/voice/resolve-number?to=${NUMBER//+/%2B}")"
if [[ "$status" == "401" ]]; then
  echo "PASS  GET /voice/resolve-number without key -> 401"
else
  echo "FAIL  GET /voice/resolve-number without key -> $status (expected 401)"
  failures=$((failures + 1))
fi

# Authenticated request. Header is supplied via curl config stdin to avoid process-list exposure.
status="$(printf 'header = "Authorization: Bearer %s"\n' "$PLATFORM_API_KEY" \
  | request_status "$body_file" -K - "$BASE_URL/voice/resolve-number?to=${NUMBER//+/%2B}")"
if [[ "$status" == "200" ]]; then
  if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert set(d)=={"tenant_id","business_id","voice_calls_per_minute"}; assert isinstance(d["tenant_id"],str) and bool(d["tenant_id"]); assert isinstance(d["business_id"],str) and bool(d["business_id"]); assert type(d["voice_calls_per_minute"]) is int and 1 <= d["voice_calls_per_minute"] <= 60' "$body_file" 2>/dev/null; then
    echo "PASS  GET /voice/resolve-number with key -> 200 (tenant/business IDs and rate limit schema valid; values not printed)"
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
