#!/usr/bin/env python3
"""Read-only platform Twilio credential probe for the protected staging environment."""

from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

CONFIG_PATH = Path(__file__).resolve().parents[1] / "voice-worker" / "wrangler.jsonc"
ACCOUNT_SID_PATTERN = re.compile(r'^\s*"TWILIO_ACCOUNT_SID"\s*:\s*"([^"]+)"\s*,?\s*$', re.MULTILINE)
TIMEOUT_SECONDS = 5


def expected_account_sid() -> str | None:
    try:
        content = CONFIG_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    match = ACCOUNT_SID_PATTERN.search(content)
    return match.group(1) if match else None


def probe(account_sid: str, auth_token: str) -> tuple[str, str]:
    """Return a public status and an internal fixed reason code; never expose details."""
    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode("utf-8")).decode("ascii")
    request = Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}.json",
        headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            if 200 <= response.status < 300:
                return "ok", "none"
            return "failed", "http_error"
    except HTTPError:
        return "failed", "http_error"
    except TimeoutError:
        return "failed", "timeout"
    except URLError:
        return "failed", "network_error"
    except Exception:
        return "failed", "request_error"


def main() -> int:
    configured_sid = expected_account_sid()
    supplied_sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    if not configured_sid or not supplied_sid:
        print("not_configured")
        return 1
    if supplied_sid != configured_sid:
        print("mismatch")
        return 1
    print("ok")

    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    if not auth_token:
        print("not_configured")
        return 1

    status, _reason_code = probe(supplied_sid, auth_token)
    print(status)
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
