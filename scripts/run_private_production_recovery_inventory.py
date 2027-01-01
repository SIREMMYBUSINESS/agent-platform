"""Fail-closed launcher for the read-only recovery checker on a private runner.

The runner must be externally provisioned as an ephemeral GitHub self-hosted
runner inside the Railway private network. This script does not provision it.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "production_recovery_preflight.py"


def validate_environment() -> None:
    if os.environ.get("RECOVERY_RUNNER_EPHEMERAL", "").strip().lower() != "true":
        raise RuntimeError("runner is not explicitly marked ephemeral")

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL is required")
    parsed = urlsplit(database_url.replace("postgresql+psycopg://", "postgresql://", 1))
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise RuntimeError("DATABASE_URL must identify a PostgreSQL host")
    if not parsed.hostname.lower().endswith(".railway.internal"):
        raise RuntimeError("DATABASE_URL must use a Railway private-network hostname")

    if not os.environ.get("DATABASE_SSL_ROOT_CERT_B64", "").strip():
        raise RuntimeError("DATABASE_SSL_ROOT_CERT_B64 is required")
    if not os.environ.get("EXPECTED_WORKER_ID", "").strip():
        raise RuntimeError("EXPECTED_WORKER_ID is required")

    source_sha = os.environ.get("PRODUCTION_DEPLOYMENT_SOURCE_SHA", "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", source_sha):
        raise RuntimeError("production deployment source SHA must be 40 hexadecimal characters")


def main() -> int:
    try:
        validate_environment()
    except Exception as exc:
        # Exception messages are deliberately limited to fixed validation text.
        print(f"PRIVATE_RECOVERY_RUNNER=BLOCKED: {exc}", file=sys.stderr)
        return 2

    completed = subprocess.run(
        [sys.executable, str(CHECKER)],
        cwd=ROOT,
        env=os.environ.copy(),
        check=False,
    )
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
