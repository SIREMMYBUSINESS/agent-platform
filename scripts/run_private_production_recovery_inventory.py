"""Fail-closed launcher for the read-only checker on a GitHub JIT runner.

Runner provisioning is external. The trusted provisioner must create a
single-use GitHub JIT runner and destroy its host after exactly one job.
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
    runner_name = os.environ.get("RUNNER_NAME", "").strip()
    if not runner_name:
        raise RuntimeError("GitHub runner runtime identity is required")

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
