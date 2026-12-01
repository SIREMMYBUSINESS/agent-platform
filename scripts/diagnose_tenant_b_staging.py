#!/usr/bin/env python3
"""Read-only staging Tenant B API diagnostic. Never prints credentials or tenant IDs."""
from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_URL = (os.environ.get("STAGING_BASE_URL") or "https://agent-platform-staging.onrender.com").rstrip("/")
EXPECTED_TENANT = "tenant-isolation-qa-b-20261128"
TOKEN = os.environ.get("TENANT_B_API_KEY", "")
TIMEOUT = 15


def get(path: str) -> tuple[int, dict | None, dict[str, str]]:
    req = Request(BASE_URL + path, headers={"Authorization": "Bearer " + TOKEN, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=TIMEOUT) as response:
            status, raw, headers = response.status, response.read(), dict(response.headers.items())
    except HTTPError as exc:
        status, raw, headers = exc.code, exc.read(), dict(exc.headers.items())
    except (URLError, TimeoutError, OSError):
        return 0, None, {}
    try:
        payload = json.loads(raw) if raw else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None
    return status, payload if isinstance(payload, dict) else None, headers


def main() -> int:
    if not TOKEN:
        print("DIAG BLOCKED: TENANT_B_API_KEY missing from staging environment")
        return 2
    if not TOKEN.startswith("ap_"):
        print("DIAG BLOCKED: Tenant B credential has unexpected key prefix (value withheld)")
        return 2

    print("Tenant B staging API diagnostic (GET-only; credential and tenant identifiers withheld)")
    status, identity, headers = get("/auth/me")
    if status == 200 and identity is not None:
        print("PASS: authentication /auth/me -> 200")
        tenant_match = identity.get("tenant_id") == EXPECTED_TENANT
        roles = identity.get("roles")
        roles_valid = isinstance(roles, list)
        has_lead_reader = roles_valid and "lead_reader" in roles
        print("CHECK: authenticated tenant matches expected Tenant B -> " + ("PASS" if tenant_match else "FAIL"))
        print("CHECK: roles payload valid -> " + ("PASS" if roles_valid else "FAIL"))
        print("CHECK: lead_reader role present -> " + ("PASS" if has_lead_reader else "FAIL"))
        if not tenant_match:
            print("DIAG: credential authenticates, but maps to an unexpected tenant (key/grant mapping issue)")
            return 1
        if not roles_valid:
            print("DIAG: roles claim is missing or malformed (grant metadata issue)")
            return 1
        if not has_lead_reader:
            print("DIAG: authenticated principal lacks lead_reader (role/grant issue)")
            return 1
    elif status == 401:
        print("DIAG: authentication failed (/auth/me -> 401); key invalid, revoked, or not recognized")
        return 1
    elif status in (421,):
        print("DIAG: region routing mismatch (/auth/me -> 421); staging is not serving the tenant home region")
        return 1
    elif status == 403:
        print("DIAG: access denied (/auth/me -> 403); tenant access/grant/region policy blocked request; API alone cannot isolate which")
        return 1
    elif status == 503:
        print("DIAG: auth dependency unavailable (/auth/me -> 503); control-plane or regional dependency/configuration issue")
        return 1
    elif status == 0:
        print("DIAG: transport failure contacting staging (/auth/me); no HTTP status received")
        return 1
    else:
        print(f"DIAG: /auth/me returned HTTP {status}; route/configuration issue possible")
        return 1

    leads_status, leads, lead_headers = get("/leads?offset=0&limit=100")
    if leads_status == 200 and leads is not None and isinstance(leads.get("items"), list):
        count = len(leads["items"])
        print("PASS: lead list endpoint -> 200")
        print(f"CHECK: Tenant B has {count} lead(s) available for read-isolation test")
        if count == 0:
            print("DIAG: tenant authentication/role checks passed; lead data is empty (provisioning prerequisite for full isolation test)")
            return 1
        print("DIAG: endpoint accessible and records present; verifier can proceed to read-only cross-tenant negative checks")
        return 0
    if leads_status == 401:
        print("DIAG: leads endpoint -> 401 despite /auth/me success; credential validation inconsistency")
    elif leads_status == 403:
        print("DIAG: leads endpoint -> 403; lead_reader role/grant or endpoint policy denial")
    elif leads_status == 421:
        print("DIAG: leads endpoint -> 421; home-region routing mismatch")
    elif leads_status == 503:
        print("DIAG: leads endpoint -> 503; regional/control-plane dependency unavailable")
    elif leads_status == 404:
        print("DIAG: leads endpoint -> 404; tenant/business provisioning, resource routing, or route behavior issue (HTTP alone cannot distinguish)")
    elif leads_status == 0:
        print("DIAG: leads endpoint transport failure; no HTTP status received")
    else:
        print(f"DIAG: leads endpoint returned HTTP {leads_status}; unexpected response")
    print("NOTE: diagnostic is read-only; it does not seed, update, or delete records.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
