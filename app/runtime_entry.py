"""Start application processes after moving injected database secrets to files."""

from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
import re
import ssl
import stat
import sys
import tempfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _verified_database_url(value: str) -> str:
    """Return a URL with exactly one hostname-verifying libpq TLS mode."""
    parsed = urlsplit(value)
    query = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() != "sslmode"
    ]
    query.append(("sslmode", "verify-full"))
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment)
    )


def _read_database_url_file(path_value: str) -> str:
    """Read the effective secret file without following symlinks."""
    path = Path(path_value)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError
            if os.name != "nt":
                mode = stat.S_IMODE(metadata.st_mode)
                group_ids = set(os.getgroups()) | {os.getgid()}
                if (
                    mode & 0o007
                    or mode & 0o222
                    or not mode & 0o400
                    and not (mode & 0o040 and metadata.st_gid in group_ids)
                ):
                    raise OSError
            with os.fdopen(fd, "r", encoding="utf-8") as secret_file:
                fd = -1
                value = secret_file.read().strip()
        finally:
            if fd >= 0:
                os.close(fd)
    except OSError:
        raise RuntimeError("DATABASE_URL_FILE could not be read") from None
    if not value:
        raise RuntimeError("DATABASE_URL_FILE is empty")
    return value


def _write_private_database_url(value: str) -> str:
    """Write a derived database URL to a new owner-readable secret file."""
    fd, path = tempfile.mkstemp(
        prefix="agent-platform-preflight-", suffix=".secret",
        dir=os.environ.get("TMPDIR", "/tmp"),
    )
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as secret_file:
            fd = -1
            secret_file.write(value)
            secret_file.flush()
            os.fsync(secret_file.fileno())
        os.chmod(path, stat.S_IRUSR)
    except Exception:
        if fd >= 0:
            os.close(fd)
        Path(path).unlink(missing_ok=True)
        raise
    return path


def require_verified_database_tls() -> None:
    """Require hostname-verified TLS for the isolated production preflight only.

    Settings gives DATABASE_URL_FILE precedence over DATABASE_URL. Harden that
    effective source directly, writing a new private file rather than mutating
    a Railway-injected secret file in place.
    """
    file_value = os.environ.get("DATABASE_URL_FILE")
    if file_value:
        value = _read_database_url_file(file_value)
        hardened_path = _write_private_database_url(_verified_database_url(value))
        os.environ["DATABASE_URL_FILE"] = hardened_path
        os.environ.pop("DATABASE_URL", None)
        return

    value = os.environ.get("DATABASE_URL")
    if value:
        os.environ["DATABASE_URL"] = _verified_database_url(value)


def materialize_database_url() -> None:
    """Replace an injected DATABASE_URL with a private read-only file path."""
    value = os.environ.pop("DATABASE_URL", None)
    if not value or os.environ.get("DATABASE_URL_FILE"):
        return
    fd, path = tempfile.mkstemp(
        prefix="agent-platform-", suffix=".secret",
        dir=os.environ.get("TMPDIR", "/tmp"),
    )
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as secret_file:
            secret_file.write(value)
            secret_file.flush()
            os.fsync(secret_file.fileno())
        os.chmod(path, stat.S_IRUSR)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(path).unlink(missing_ok=True)
        raise
    os.environ["DATABASE_URL_FILE"] = path


def materialize_control_database_url() -> None:
    """Move an injected control-database URL into a private read-only file."""
    value = os.environ.pop("CONTROL_DATABASE_URL", None)
    if not value or os.environ.get("CONTROL_DATABASE_URL_FILE"):
        return
    fd, path = tempfile.mkstemp(
        prefix="agent-platform-control-", suffix=".secret",
        dir=os.environ.get("TMPDIR", "/tmp"),
    )
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as secret_file:
            secret_file.write(value)
            secret_file.flush()
            os.fsync(secret_file.fileno())
        os.chmod(path, stat.S_IRUSR)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(path).unlink(missing_ok=True)
        raise
    os.environ["CONTROL_DATABASE_URL_FILE"] = path


def materialize_database_ssl_root_cert(*, required: bool = False) -> None:
    """Write the Railway PostgreSQL CA certificate for libpq verification.

    The dedicated Railway worker passes required=True so a missing CA fails
    before the worker imports its database-backed runtime. Other entry points
    retain optional behavior for local/non-Railway use.
    """
    encoded = os.environ.pop("DATABASE_SSL_ROOT_CERT_B64", None)
    if not encoded:
        if required:
            raise RuntimeError("DATABASE_SSL_ROOT_CERT_B64 is required")
        return
    encoded = encoded.strip()
    try:
        certificate = base64.b64decode(encoded, validate=True)
        text = certificate.decode("ascii")
        pem_match = re.fullmatch(
            r"\s*-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\r\n]+)"
            r"\s*-----END CERTIFICATE-----\s*",
            text,
        )
        if pem_match is None:
            raise ValueError
        # Validate the inner DER payload strictly; permissive PEM decoders can
        # otherwise ignore invalid characters and accept a corrupted secret.
        der_payload = "".join(pem_match.group(1).split())
        if not base64.b64decode(der_payload, validate=True):
            raise ValueError
        # Ask OpenSSL to parse the X.509 certificate, not just its PEM wrapper.
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=text)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise RuntimeError("DATABASE_SSL_ROOT_CERT_B64 is invalid") from None

    fd, path = tempfile.mkstemp(
        prefix="agent-platform-db-ca-", suffix=".crt",
        dir=os.environ.get("TMPDIR", "/tmp"),
    )
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "wb") as certificate_file:
            certificate_file.write(certificate)
            certificate_file.flush()
            os.fsync(certificate_file.fileno())
        os.chmod(path, stat.S_IRUSR)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(path).unlink(missing_ok=True)
        raise
    os.environ["PGSSLROOTCERT"] = path


def main() -> None:
    process_type = sys.argv[1] if len(sys.argv) > 1 else "api"
    if process_type == "preflight":
        # Railway's injected service URL may omit sslmode. Apply the strictest
        # libpq mode before moving it into DATABASE_URL_FILE; never relax TLS.
        require_verified_database_tls()
    materialize_database_url()
    materialize_control_database_url()
    materialize_database_ssl_root_cert()
    if process_type == "api":
        import uvicorn

        uvicorn.run(
            "app.main:app", host="0.0.0.0",
            port=int(os.environ.get("PORT", "8000")),
        )
        return
    if process_type == "worker":
        from app.workers.scheduler import run_worker

        run_worker()
        return
    if process_type == "migrate":
        from alembic import command
        from alembic.config import Config

        command.upgrade(Config("alembic.ini"), "head")
        return
    if process_type == "migrate-control":
        from alembic import command
        from alembic.config import Config

        command.upgrade(Config("alembic-control.ini"), "head")
        return
    if process_type == "preflight":
        from scripts.production_migration_preflight import main as run_preflight

        raise SystemExit(run_preflight())
    if process_type == "staging-queue-smoke":
        from app.staging_queue_smoke import run

        run()
        return
    if process_type == "cleanup-public-demo":
        from app.services.public_demo_chat import cleanup_expired_data

        result = cleanup_expired_data()
        print(
            "public_demo_cleanup_complete "
            f"sessions_deleted={result['sessions_deleted']} "
            f"rate_limit_buckets_deleted={result['rate_limit_buckets_deleted']}",
            flush=True,
        )
        return
    if process_type == "provision-workspace-user":
        from app.admin.provision_workspace_user import main as provision_workspace_user

        raise SystemExit(provision_workspace_user(sys.argv[2:]))
    if process_type == "provision-api-key":
        from app.admin.provision_api_key import main as provision_api_key

        raise SystemExit(provision_api_key(sys.argv[2:]))
    raise SystemExit(
        "usage: python -m app.runtime_entry [api|worker|migrate|migrate-control|preflight|staging-queue-smoke|cleanup-public-demo|provision-api-key|provision-workspace-user]"
    )


if __name__ == "__main__":
    main()
