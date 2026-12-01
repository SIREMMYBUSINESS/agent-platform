#!/usr/bin/env python3
"""Read-only, live staging API-key tenant-isolation smoke test.

Only GET requests are issued. No tenant records are created, changed, or deleted.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_URL = os.environ.get(
    "STAGING_BASE_URL", "https://agent-platform-staging.onrender.com"
).rstrip("/")
TENANTS = {
    "A": "staging-queue-smoke-45c0655207074c0296ca853a4f32fbe3",
    "B": "tenant-isolation-qa-b-20261128",
}
TIMEOUT_SECONDS = 20


class CheckFailure(Exception):
    pass


def request(method: str, path: str, token: str) -> tuple[int, object | None]:
    req = Request(
        f"{BASE_URL}{path}",
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            status = response.status
            raw = response.read()
    except HTTPError as exc:
        return exc.code, None
    except URLError:
        raise CheckFailure(f"request failed for {method} {path} (network error)") from None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CheckFailure(f"invalid JSON from {method} {path}") from None


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailure(message)


def main() -> int:
    keys = {
        "A": os.environ.get("TENANT_A_API_KEY", ""),
        "B": os.environ.get("TENANT_B_API_KEY", ""),
    }
    for label, key in keys.items():
        require(bool(key), f"TENANT_{label}_API_KEY is missing")
        require(key.startswith("ap_"), f"Tenant {label} credential is not an ap_ API key")

    lead_ids: dict[str, list[str]] = {}
    for label in ("A", "B"):
        status, payload = request("GET", "/leads?offset=0&limit=100", keys[label])
        require(status == 200, f"Tenant {label} lead-list request returned HTTP {status}, expected 200")
        require(isinstance(payload, dict) and isinstance(payload.get("items"), list),
                f"Tenant {label} lead-list response has an unexpected shape")
        items = payload["items"]
        require(bool(items),
                f"Tenant {label} has no leads; provision a staging-only lead before isolation can be fully tested")
        ids: list[str] = []
        for item in items:
            require(isinstance(item, dict) and isinstance(item.get("id"), str),
                    f"Tenant {label} lead-list contains an invalid item")
            lead_id = item["id"]
            detail_status, detail = request("GET", f"/leads/{lead_id}", keys[label])
            require(detail_status == 200,
                    f"Tenant {label} could not read its listed lead (HTTP {detail_status})")
            require(isinstance(detail, dict) and detail.get("tenant_id") == TENANTS[label],
                    f"Tenant {label} lead response was not scoped to its expected tenant")
            ids.append(lead_id)
        lead_ids[label] = ids
        print(f"PASS: Tenant {label} can list and read {len(ids)} own lead(s)")

    for requester, owner in (("B", "A"), ("A", "B")):
        status, _ = request("GET", f"/leads/{lead_ids[owner][0]}", keys[requester])
        require(status == 404,
                f"Tenant {requester} cross-tenant read of Tenant {owner} lead returned HTTP {status}, expected 404")
        print(f"PASS: Tenant {requester} receives HTTP 404 for Tenant {owner}'s lead")

    invalid_key = "ap_" + secrets.token_urlsafe(32)
    status, _ = request("GET", "/leads", invalid_key)
    require(status == 401, f"invalid credential returned HTTP {status}, expected 401")
    print("PASS: invalid API key is rejected with HTTP 401")
    print("PASS: isolation smoke test used GET requests only; no records were modified")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CheckFailure as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
