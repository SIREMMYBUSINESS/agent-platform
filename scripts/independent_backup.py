#!/usr/bin/env python3
"""Create an encrypted, off-platform PostgreSQL logical backup.

The utility deliberately has no provider SDK and no retention/deletion behavior.
It streams pg_dump into age so plaintext database contents are never written to
the local filesystem. rclone supplies the pluggable object-storage transport.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit, parse_qs


class BackupError(RuntimeError):
    """A fail-closed backup operation error."""


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise BackupError(f"required setting is missing: {name}")
    if "\n" in value or "\r" in value:
        raise BackupError(f"invalid newline in setting: {name}")
    return value


def _database_url() -> str:
    path = Path(_required_env("BACKUP_DATABASE_URL_FILE"))
    if path.is_symlink() or not path.is_file():
        raise BackupError("database URL file must be a regular, non-symlink file")
    url = path.read_text(encoding="utf-8").strip()
    parsed = urlsplit(url)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise BackupError("database URL must be a PostgreSQL URL")
    if not parsed.username or not parsed.path.strip("/"):
        raise BackupError("database URL must include a database name and user")
    query = parse_qs(parsed.query, strict_parsing=True)
    sslmode = query.get("sslmode", [""])[0].lower()
    if sslmode not in {"verify-full", "verify-ca"}:
        raise BackupError("database URL must require certificate-verified TLS")
    return url


def _pg_environment(url: str) -> dict[str, str]:
    """Translate a PostgreSQL URI into libpq environment variables.

    PGDATABASE is a database name, not a connection URI. Keep credentials
    out of argv and expose standard libpq variables only to pg_dump.
    """
    parsed = urlsplit(url)
    query = parse_qs(parsed.query, strict_parsing=True)
    env = os.environ.copy()
    env.update({
        "PGHOST": parsed.hostname or "",
        "PGPORT": str(parsed.port or 5432),
        "PGUSER": unquote(parsed.username or ""),
        "PGPASSWORD": unquote(parsed.password or ""),
        "PGDATABASE": unquote(parsed.path.lstrip("/")),
        "PGSSLMODE": query["sslmode"][0],
    })
    if "sslrootcert" in query:
        env["PGSSLROOTCERT"] = unquote(query["sslrootcert"][0])
    return env


def _run_checked(command: list[str], *, stderr_path: Path) -> None:
    with stderr_path.open("wb") as err:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
            check=False,
            timeout=1800,
        )
    if result.returncode:
        raise BackupError(f"backup transport command failed ({Path(command[0]).name})")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup() -> dict[str, object]:
    url = _database_url()
    recipient = _required_env("BACKUP_AGE_RECIPIENT")
    remote = _required_env("BACKUP_RCLONE_REMOTE").rstrip("/")
    if not re.match(r"^[A-Za-z0-9_.-]+:.+", remote):
        raise BackupError("BACKUP_RCLONE_REMOTE must be an explicit rclone remote:path")
    pg_dump = os.environ.get("PG_DUMP_BIN", "pg_dump")
    age = os.environ.get("AGE_BIN", "age")
    rclone = os.environ.get("RCLONE_BIN", "rclone")
    for binary in (pg_dump, age, rclone):
        if shutil.which(binary) is None:
            raise BackupError(f"required executable is unavailable: {Path(binary).name}")

    backup_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="agent-platform-backup-") as temp:
        os.chmod(temp, 0o700)
        root = Path(temp)
        encrypted = root / f"{backup_id}.dump.age"
        manifest = root / f"{backup_id}.manifest.json"
        dump_err = root / "pg_dump.stderr"
        age_err = root / "age.stderr"
        encrypted.touch(mode=0o600)

        # Keep the DSN out of argv and stream plaintext directly into age.
        env = _pg_environment(url)
        with dump_err.open("wb") as dump_stderr, age_err.open("wb") as age_stderr, encrypted.open("wb") as output:
            dump = subprocess.Popen(
                [pg_dump, "--format=custom", "--no-owner", "--no-acl"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=dump_stderr,
            )
            assert dump.stdout is not None
            encrypt = subprocess.Popen(
                [age, "--recipient", recipient],
                stdin=dump.stdout,
                stdout=output,
                stderr=age_stderr,
            )
            dump.stdout.close()
            try:
                age_status = encrypt.wait(timeout=1800)
                dump_status = dump.wait(timeout=1800)
            except subprocess.TimeoutExpired as exc:
                for process in (encrypt, dump):
                    if process.poll() is None:
                        process.kill()
                for process in (encrypt, dump):
                    try:
                        process.wait(timeout=10)
                    except subprocess.SubprocessError:
                        pass
                raise BackupError("database export or encryption timed out") from exc
        if dump_status != 0 or age_status != 0:
            raise BackupError("database export or encryption failed; no object was published")

        digest = _sha256_file(encrypted)
        size = encrypted.stat().st_size
        if size <= 0:
            raise BackupError("encrypted backup is empty")
        document = {
            "manifest_version": 1,
            "backup_id": backup_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "artifact": encrypted.name,
            "format": "postgresql-custom",
            "encryption": "age",
            "ciphertext_sha256": digest,
            "ciphertext_bytes": size,
        }
        manifest.write_text(json.dumps(document, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.chmod(manifest, 0o600)

        artifact_uri = f"{remote}/{encrypted.name}"
        manifest_uri = f"{remote}/{manifest.name}"
        _run_checked([rclone, "copyto", str(encrypted), artifact_uri], stderr_path=root / "rclone-artifact.stderr")
        _run_checked([rclone, "copyto", str(manifest), manifest_uri], stderr_path=root / "rclone-manifest.stderr")

    return {"backup_id": backup_id, "ciphertext_sha256": digest, "ciphertext_bytes": size}


def main() -> int:
    try:
        result = create_backup()
    except (BackupError, OSError, subprocess.SubprocessError) as exc:
        print(f"INDEPENDENT_BACKUP=FAIL: {exc}", file=sys.stderr)
        return 1
    print("INDEPENDENT_BACKUP=PASS")
    print(f"BACKUP_ID={result['backup_id']}")
    print(f"CIPHERTEXT_SHA256={result['ciphertext_sha256']}")
    print(f"CIPHERTEXT_BYTES={result['ciphertext_bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
