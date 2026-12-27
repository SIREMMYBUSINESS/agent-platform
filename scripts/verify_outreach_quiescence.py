"""Read-only, repeated-snapshot gate for an outreach-worker maintenance pause.

This checker never pauses services and never writes to PostgreSQL. The operator
must first pause upstream submissions, then scale only the dedicated worker
service to zero. It fails closed unless the worker's graceful shutdown wrote a
'stopped' heartbeat and outreach rows remain unchanged throughout observation.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import stat
import sys
import time
from typing import Callable
from urllib.parse import urlsplit
from urllib.request import urlopen


@dataclass(frozen=True)
class Snapshot:
    database: str
    role: str
    total_outreach_rows: int
    sending_rows: int
    latest_created_at: str | None
    heartbeat_status: str
    heartbeat_at: str
    heartbeat_age_seconds: float
    fresh_running_heartbeats: int


def _read_database_url_file(path_value: str) -> str:
    path = Path(path_value)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError
            if os.name != "nt":
                mode = stat.S_IMODE(metadata.st_mode)
                if mode & 0o077 or mode & 0o222 or not mode & 0o400:
                    raise OSError
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                value = handle.read().strip()
        finally:
            if fd >= 0:
                os.close(fd)
    except OSError:
        raise RuntimeError("DATABASE_URL_FILE could not be read safely") from None
    if not value:
        raise RuntimeError("DATABASE_URL_FILE is empty")
    return value


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def read_snapshot(connection, worker_id: str, now: datetime, max_heartbeat_age_seconds: int) -> Snapshot:
    """Read one committed, read-only snapshot; no SQL mutation is permitted."""
    connection.execute("SET TRANSACTION READ ONLY")
    identity = connection.execute(
        "SELECT current_database(), current_user"
    ).fetchone()
    outreach = connection.execute(
        """
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE status = 'sending'),
               MAX(created_at)
        FROM outreach_messages
        """
    ).fetchone()
    heartbeat = connection.execute(
        """
        SELECT target.status, target.heartbeat_at,
               (SELECT COUNT(*)
                FROM worker_heartbeats
                WHERE status = 'running' AND heartbeat_at >= %s) AS fresh_running
        FROM worker_heartbeats AS target
        WHERE target.worker_id = %s
        """,
        (_utc(now) - timedelta(seconds=max_heartbeat_age_seconds), worker_id),
    ).fetchone()
    connection.commit()

    if identity is None or outreach is None:
        raise RuntimeError("Database identity or outreach snapshot was unavailable")
    if heartbeat is None:
        raise RuntimeError("No heartbeat row exists for the specified worker ID")

    heartbeat_at = _utc(heartbeat[1])
    age = (_utc(now) - heartbeat_at).total_seconds()
    return Snapshot(
        database=str(identity[0]),
        role=str(identity[1]),
        total_outreach_rows=int(outreach[0]),
        sending_rows=int(outreach[1]),
        latest_created_at=(
            _utc(outreach[2]).isoformat() if outreach[2] is not None else None
        ),
        heartbeat_status=str(heartbeat[0]),
        heartbeat_at=heartbeat_at.isoformat(),
        heartbeat_age_seconds=age,
        fresh_running_heartbeats=int(heartbeat[2]),
    )


def check_api_health(url: str, timeout_seconds: float = 5.0) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise RuntimeError("API health URL must be an absolute HTTPS URL")
    try:
        with urlopen(url, timeout=timeout_seconds) as response:
            if response.status != 200:
                raise RuntimeError(f"API health endpoint returned HTTP {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"API health endpoint check failed: {type(exc).__name__}") from None
    if payload.get("status") != "ok":
        raise RuntimeError("API health endpoint did not report status=ok")


def verify_quiescence(
    connection,
    *,
    worker_id: str,
    expected_database: str = "railway",
    max_heartbeat_age_seconds: int = 300,
    observation_seconds: int = 20,
    sample_interval_seconds: int = 5,
    now_provider: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    if not worker_id or len(worker_id) > 120:
        raise ValueError("A non-empty worker ID of at most 120 characters is required")
    if observation_seconds < sample_interval_seconds or sample_interval_seconds < 1:
        raise ValueError("Observation must cover at least two samples")
    if max_heartbeat_age_seconds < 1:
        raise ValueError("Maximum heartbeat age must be positive")

    sample_count = observation_seconds // sample_interval_seconds + 1
    snapshots: list[Snapshot] = []
    for index in range(sample_count):
        snapshot = read_snapshot(connection, worker_id, now_provider(), max_heartbeat_age_seconds)
        if snapshot.database != expected_database:
            raise RuntimeError(
                f"Connected to unexpected database {snapshot.database!r}; "
                f"expected {expected_database!r}"
            )
        if snapshot.heartbeat_status != "stopped":
            raise RuntimeError(
                f"Worker heartbeat status is {snapshot.heartbeat_status!r}, not 'stopped'"
            )
        if snapshot.fresh_running_heartbeats:
            raise RuntimeError(
                f"{snapshot.fresh_running_heartbeats} fresh running worker heartbeat(s) exist"
            )
        if snapshot.heartbeat_age_seconds < 0:
            raise RuntimeError("Worker heartbeat timestamp is in the future")
        if snapshot.heartbeat_age_seconds > max_heartbeat_age_seconds:
            raise RuntimeError("Worker stopped heartbeat is older than the allowed freshness window")
        if snapshot.sending_rows != 0:
            raise RuntimeError(
                f"{snapshot.sending_rows} outreach_messages rows remain in status='sending'"
            )
        if snapshots:
            previous = snapshots[-1]
            if snapshot.total_outreach_rows != previous.total_outreach_rows:
                raise RuntimeError("outreach_messages row count changed during observation")
            if snapshot.latest_created_at != previous.latest_created_at:
                raise RuntimeError("outreach_messages latest created_at changed during observation")
            if snapshot.heartbeat_at != previous.heartbeat_at:
                raise RuntimeError("Worker heartbeat advanced during the pause observation")
        snapshots.append(snapshot)
        if index + 1 < sample_count:
            sleep(sample_interval_seconds)

    return {
        "result": "OUTREACH_QUIESCENCE=PASS",
        "worker_id": worker_id,
        "database": expected_database,
        "samples": [asdict(item) for item in snapshots],
        "observation_seconds": (sample_count - 1) * sample_interval_seconds,
        "read_only": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--api-health-url", default=None)
    parser.add_argument("--expected-database", default="railway")
    parser.add_argument("--observation-seconds", type=int, default=20)
    parser.add_argument("--sample-interval-seconds", type=int, default=5)
    parser.add_argument("--max-heartbeat-age-seconds", type=int, default=300)
    args = parser.parse_args()

    try:
        database_url_file = os.environ.get("DATABASE_URL_FILE")
        if not database_url_file:
            raise RuntimeError("DATABASE_URL_FILE is required; do not pass a DSN on the command line")
        database_url = _read_database_url_file(database_url_file)

        import psycopg

        if args.api_health_url:
            check_api_health(args.api_health_url)
        with psycopg.connect(database_url, connect_timeout=10) as connection:
            report = verify_quiescence(
                connection,
                worker_id=args.worker_id,
                expected_database=args.expected_database,
                max_heartbeat_age_seconds=args.max_heartbeat_age_seconds,
                observation_seconds=args.observation_seconds,
                sample_interval_seconds=args.sample_interval_seconds,
            )
        if args.api_health_url:
            check_api_health(args.api_health_url)
            print("API_HEALTH=PASS")
        else:
            print("API_HEALTH=SKIPPED_EXPECTED_COMBINED_SERVICE_DOWNTIME")
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(
            f"OUTREACH_QUIESCENCE=FAIL error_type={type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
