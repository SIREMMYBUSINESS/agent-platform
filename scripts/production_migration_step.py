"""Manual, one-revision-only production migration step."""
from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from scripts.production_migration_chain import (
    EXPECTED_PARENTS, START_REVISION, TARGET_REVISION, verify_migration_chain,
)

ROOT = Path(__file__).resolve().parents[1]
LOCK_KEY = 7_418_239_821_004_601
LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "1800000ms"
IDLE_TRANSACTION_TIMEOUT = "60000ms"


def validate_revision_pair(expected_parent: str, target: str) -> None:
    if target not in EXPECTED_PARENTS:
        raise ValueError("target must be one literal next revision from the reviewed chain")
    if EXPECTED_PARENTS[target] != expected_parent:
        raise ValueError("target is not the exact next revision after expected_parent")
    if target == START_REVISION or target == "head" or target == TARGET_REVISION + "+1":
        raise ValueError("target is not an executable next revision")


def execute_single_upgrade(alembic_command, config, target: str) -> None:
    """One Alembic call only. No loop, retry, downgrade, or automatic recovery."""
    alembic_command.upgrade(config, target)


def _production_settings_and_tempdir():
    raw_url = os.environ.get("DATABASE_URL", "").strip()
    encoded_ca = os.environ.get("DATABASE_SSL_ROOT_CERT_B64", "").strip()
    if not raw_url or not encoded_ca:
        raise RuntimeError("required production database configuration is missing")
    try:
        ca_bytes = base64.b64decode(encoded_ca, validate=True)
    except Exception:
        raise RuntimeError("production database CA material is invalid") from None
    if b"-----BEGIN CERTIFICATE-----" not in ca_bytes:
        raise RuntimeError("production database CA material is not a PEM certificate")

    parsed = urlsplit(raw_url.replace("postgresql+psycopg://", "postgresql://", 1))
    if parsed.scheme != "postgresql" or not parsed.hostname:
        raise RuntimeError("production database URL is not a PostgreSQL URL")
    if not parsed.hostname.endswith(".railway.internal"):
        raise RuntimeError("database host is not a Railway private-network hostname")

    tempdir = tempfile.TemporaryDirectory(prefix="production-migration-step-")
    root = Path(tempdir.name)
    os.chmod(root, 0o700)
    ca_path = root / "root.crt"
    ca_path.write_bytes(ca_bytes)
    os.chmod(ca_path, 0o400)

    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["sslmode"] = "verify-full"
    query["sslrootcert"] = str(ca_path)
    secure_url = urlunsplit(
        ("postgresql+psycopg", parsed.netloc, parsed.path, urlencode(query), "")
    )
    dsn_path = root / "database-url"
    dsn_path.write_text(secure_url, encoding="utf-8")
    os.chmod(dsn_path, 0o400)

    os.environ["ENVIRONMENT"] = "production"
    os.environ["DATABASE_URL_FILE"] = str(dsn_path)
    os.environ.setdefault("DEPLOYMENT_REGION_ID", "eu-west-1")
    os.environ.setdefault("DATABASE_REGION_ID", "eu-west-1")
    os.environ["TENANT_REGION_ROUTING_ENABLED"] = "false"

    # Import after the secure file-backed DSN exists; app.config enforces TLS
    # and production file-secret requirements during module initialization.
    from app.config import settings
    return settings, tempdir


def _read_revision(connection) -> list[str]:
    from sqlalchemy import text
    rows = connection.execute(
        text("SELECT version_num FROM public.alembic_version ORDER BY version_num")
    ).all()
    return [str(row[0]) for row in rows]


def _verify_new_connection(engine, expected_revision: str) -> None:
    from sqlalchemy import text
    with engine.connect() as verification:
        verification.exec_driver_sql("SET TRANSACTION READ ONLY")
        identity = verification.execute(
            text("SELECT current_database(), current_user, current_schema()")
        ).one()
        if tuple(identity) != ("railway", "postgres", "public"):
            raise RuntimeError("new-connection database identity verification failed")
        if _read_revision(verification) != [expected_revision]:
            raise RuntimeError("new-connection verification did not find exactly the target revision")
        from scripts.production_migration_step_checks import verify_revision_invariants
        verify_revision_invariants(verification, expected_revision)


def run_one_revision(expected_parent: str, target: str) -> int:
    tempdir = None
    engine = None
    migration_connection = None
    lock_acquired = False
    try:
        validate_revision_pair(expected_parent, target)
        chain = verify_migration_chain(ROOT / "migrations" / "versions")
        if chain[-1] != TARGET_REVISION:
            raise RuntimeError("reviewed source graph does not end at exact target 0046")

        settings, tempdir = _production_settings_and_tempdir()
        from alembic import command
        from alembic.config import Config
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import NullPool

        engine = create_engine(
            settings.database_url, poolclass=NullPool,
            connect_args={"connect_timeout": 10},
        )
        migration_connection = engine.connect()

        identity = migration_connection.execute(
            text("SELECT current_database(), current_user, current_schema()")
        ).one()
        if tuple(identity) != ("railway", "postgres", "public"):
            raise RuntimeError("production database identity did not match the approved target")

        acquired = migration_connection.execute(
            text("SELECT pg_try_advisory_lock(:lock_key)"), {"lock_key": LOCK_KEY}
        ).scalar_one()
        if not acquired:
            raise RuntimeError("another migration runner owns the production advisory lock")
        lock_acquired = True

        if _read_revision(migration_connection) != [expected_parent]:
            raise RuntimeError("database revision is not exactly expected_parent; refusing to migrate")

        # Session-level settings and advisory lock survive Alembic's per-revision
        # transaction boundaries and the 0046 autocommit block.
        migration_connection.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        migration_connection.exec_driver_sql(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")
        migration_connection.exec_driver_sql(
            f"SET idle_in_transaction_session_timeout = '{IDLE_TRANSACTION_TIMEOUT}'"
        )
        # End the read/setup transaction before Alembic starts its own migration
        # transaction. Session-level timeouts and the advisory lock remain active.
        migration_connection.commit()

        config = Config(str(ROOT / "alembic.ini"))
        config.attributes["connection"] = migration_connection
        config.attributes["version_table_schema"] = "public"

        print(
            f"PRODUCTION_MIGRATION_STEP=START parent={expected_parent} target={target}",
            flush=True,
        )
        execute_single_upgrade(command, config, target)
        if migration_connection.in_transaction():
            migration_connection.commit()

        # The version row is checked through a fresh, read-only DB connection.
        _verify_new_connection(engine, target)
        print(
            f"PRODUCTION_MIGRATION_STEP=PASS verified={target} new_connection=true invariants=true",
            flush=True,
        )
        return 0
    except Exception as exc:
        # Driver exceptions may contain host/connection details; emit type only.
        print(
            "PRODUCTION_MIGRATION_STEP=FAIL "
            f"error_type={type(exc).__name__}; stop here; no retry was attempted",
            file=sys.stderr, flush=True,
        )
        return 1
    finally:
        if migration_connection is not None:
            if lock_acquired:
                try:
                    from sqlalchemy import text
                    migration_connection.execute(
                        text("SELECT pg_advisory_unlock(:lock_key)"),
                        {"lock_key": LOCK_KEY},
                    )
                except Exception:
                    print("PRODUCTION_MIGRATION_STEP=LOCK_RELEASE_UNCONFIRMED",
                          file=sys.stderr, flush=True)
            migration_connection.close()
        if engine is not None:
            engine.dispose()
        if tempdir is not None:
            tempdir.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply exactly one reviewed next production Alembic revision."
    )
    parser.add_argument("--expected-parent", required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    try:
        validate_revision_pair(args.expected_parent, args.target)
    except ValueError as exc:
        print(f"PRODUCTION_MIGRATION_STEP=BLOCKED reason={exc}", file=sys.stderr, flush=True)
        return 2
    return run_one_revision(args.expected_parent, args.target)


if __name__ == "__main__":
    raise SystemExit(main())
