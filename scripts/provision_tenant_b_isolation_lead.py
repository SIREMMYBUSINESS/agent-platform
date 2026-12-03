#!/usr/bin/env python3
"""Idempotently provision the approved Tenant B staging isolation-test lead."""
from __future__ import annotations

import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_URL = os.environ.get(
    "STAGING_BASE_URL", "https://agent-platform-staging.onrender.com"
).rstrip("/")
API_KEY = os.environ.get("TENANT_B_API_KEY", "")
TENANT_ID = "tenant-isolation-qa-b-20261128"
BUSINESS_ID = "business-isolation-qa-b-20261128"
CONTACT_ID = "038e11ef-83e2-4853-af98-9cd29a3a7e87"

# Render staging can occasionally take longer than the original 30-second
# socket timeout while waking an instance or waiting on Neon. Retry only GET:
# retrying POST after a read timeout could create a duplicate if the server
# committed the request but the response was lost.
REQUEST_TIMEOUT_SECONDS = 90
GET_ATTEMPTS = 3
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def call(method: str, path: str, payload: dict | None = None) -> tuple[int, object | None]:
    headers = {"Authorization": f"Bearer {API_KEY}", "Accept": "application/json"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    attempts = GET_ATTEMPTS if method == "GET" else 1

    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except HTTPError as exc:
            raw = exc.read()
            try:
                body = json.loads(raw) if raw else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = None
            if method == "GET" and exc.code in RETRYABLE_STATUSES and attempt < attempts:
                delay = min(5 * (2 ** (attempt - 1)), 20)
                print(
                    f"Transient HTTP {exc.code} from staging GET; "
                    f"retrying in {delay}s (attempt {attempt + 1}/{attempts})",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            return exc.code, body
        except (TimeoutError, URLError, OSError) as exc:
            if method == "GET" and attempt < attempts:
                delay = min(5 * (2 ** (attempt - 1)), 20)
                print(
                    f"Staging GET timed out or had a network error; "
                    f"retrying in {delay}s (attempt {attempt + 1}/{attempts})",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            # Do not expose URLs with query strings, credentials, or response data.
            raise RuntimeError(
                f"network/timeout error calling {method} {path} "
                f"after {attempt} attempt(s)"
            ) from None

    raise RuntimeError(f"request attempts exhausted for {method} {path}")


def main() -> int:
    if not API_KEY.startswith("ap_"):
        raise RuntimeError("TENANT_B_API_KEY is missing or is not an ap_ key")

    status, listing = call("GET", "/leads?offset=0&limit=100")
    if status != 200 or not isinstance(listing, dict) or not isinstance(listing.get("items"), list):
        raise RuntimeError(f"Tenant B lead-list preflight failed with HTTP {status}")

    existing = [
        item for item in listing["items"]
        if isinstance(item, dict) and item.get("contact_id") == CONTACT_ID
    ]
    if existing:
        print("PASS: the designated Tenant B isolation lead already exists; no duplicate created")
        return 0

    status, created = call("POST", "/leads/import", {
        "tenant_id": TENANT_ID,
        "contact_id": CONTACT_ID,
        "source_name": "staging-tenant-isolation-verification",
        "source_type": "manual",
        "source_metadata": {"purpose": "tenant-isolation-verification", "environment": "staging"},
    })
    if status != 201 or not isinstance(created, dict):
        raise RuntimeError(f"Tenant B lead provisioning failed with HTTP {status}")
    if (
        created.get("tenant_id") != TENANT_ID
        or created.get("business_id") != BUSINESS_ID
        or created.get("contact_id") != CONTACT_ID
    ):
        raise RuntimeError("created lead did not match the approved Tenant B staging scope")
    print("PASS: created one Tenant B staging isolation lead through POST /leads/import")
    print(f"Lead ID: {created.get('id')}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
