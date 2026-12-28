"""Read-only repeated snapshot of the durable production queue.

This diagnostic is evidence about database queue state only. It does not pause
producers, cancel work, inspect provider APIs, or prove provider calls drained.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from typing import Any

from app.runtime_entry import (
    materialize_database_ssl_root_cert,
    materialize_database_url,
    require_verified_database_tls,
)

EXPECTED_DATABASE = "railway"
EXPECTED_ROLE = "postgres"
EXPECTED_SCHEMA = "public"
EXPECTED_REVISION = "0029_single_worker_heartbeat"
ACTIVE_STATUSES = ("pending", "queued", "running", "retrying")
ALL_STATUSES = ("pending", "queued", "running", "retrying", "succeeded", "dead_letter")
ALL_DOMAINS = ("inbound", "outreach", "scheduling", "escalation", "analytics")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=4)
    parser.add_argument("--interval-seconds", type=int, default=15)
    parser.add_argument("--stale-running-seconds", type=int, default=300)
    args = parser.parse_args(argv)
    if not 3 <= args.samples <= 6:
        parser.error("--samples must be between 3 and 6")
    if not 5 <= args.interval_seconds <= 30:
        parser.error("--interval-seconds must be between 5 and 30")
    if not 60 <= args.stale_running_seconds <= 3600:
        parser.error("--stale-running-seconds must be between 60 and 3600")
    return args


def _age_seconds(now: datetime, value: datetime | None) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0, int((now - value).total_seconds()))


def _snapshot(connection_factory: Any, first_sample_at: datetime | None,
              stale_running_seconds: int) -> dict[str, Any]:
    """Take one independent read-only transaction and return aggregates only."""
    with connection_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute(
                "SELECT current_database(), current_user, current_schema(), "
                "clock_timestamp()"
            )
            database, role, schema, sampled_at = cursor.fetchone()
            if (database, role, schema) != (
                EXPECTED_DATABASE, EXPECTED_ROLE, EXPECTED_SCHEMA
            ):
                raise RuntimeError("production database identity did not match the diagnostic contract")

            cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
            revisions = [row[0] for row in cursor.fetchall()]
            if revisions != [EXPECTED_REVISION]:
                raise RuntimeError("production Alembic revision did not match the expected pre-migration revision")

            cursor.execute(
                """
                SELECT domain, status, COUNT(*), MIN(created_at),
                       MIN(started_at) FILTER (WHERE status = 'running'),
                       COUNT(*) FILTER (
                           WHERE status = 'running'
                             AND started_at < %s - (%s * INTERVAL '1 second')
                       )
                FROM queue_task_records
                GROUP BY domain, status
                ORDER BY domain, status
                """,
                (sampled_at, stale_running_seconds),
            )
            groups = []
            for domain, status, count, oldest_created, oldest_started, stale_count in cursor.fetchall():
                if domain not in ALL_DOMAINS or status not in ALL_STATUSES:
                    raise RuntimeError("queue contained a domain or status outside the declared schema")
                groups.append({
                    "domain": domain,
                    "status": status,
                    "count": int(count),
                    "oldest_task_age_seconds": _age_seconds(sampled_at, oldest_created),
                    "oldest_running_age_seconds": _age_seconds(sampled_at, oldest_started),
                    "stale_running_count": int(stale_count),
                })

            new_enqueues: dict[str, int] = {domain: 0 for domain in ALL_DOMAINS}
            if first_sample_at is not None:
                cursor.execute(
                    """
                    SELECT domain, COUNT(*)
                    FROM queue_task_records
                    WHERE created_at > %s
                    GROUP BY domain
                    """,
                    (first_sample_at,),
                )
                for domain, count in cursor.fetchall():
                    if domain not in ALL_DOMAINS:
                        raise RuntimeError("queue contained a domain outside the declared schema")
                    new_enqueues[domain] = int(count)

            return {
                "sampled_at_utc": sampled_at.astimezone(timezone.utc).isoformat(),
                "groups": groups,
                "new_enqueues_since_first_sample_by_domain": new_enqueues,
            }


def build_report(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize snapshots without exposing identifiers or task content."""
    if len(samples) < 3:
        raise ValueError("at least three samples are required")
    active_counts = []
    group_counts_by_sample = []
    for sample in samples:
        active_counts.append(sum(
            row["count"] for row in sample["groups"]
            if row["status"] in ACTIVE_STATUSES
        ))
        group_counts_by_sample.append({
            f'{row["domain"]}:{row["status"]}': row["count"]
            for row in sample["groups"]
        })
    queue_counts_changed = any(
        group_counts_by_sample[index] != group_counts_by_sample[index - 1]
        for index in range(1, len(group_counts_by_sample))
    )
    last_new = samples[-1]["new_enqueues_since_first_sample_by_domain"]
    new_enqueues = sum(last_new.values())
    stale_running = sum(
        row["stale_running_count"]
        for row in samples[-1]["groups"]
    )
    return {
        "sample_count": len(samples),
        "samples": samples,
        "active_queue_counts_by_sample": active_counts,
        "queue_group_counts_by_sample": group_counts_by_sample,
        "queue_counts_changed_between_samples": queue_counts_changed,
        "new_enqueues_since_first_sample": new_enqueues,
        "latest_stale_running_count": stale_running,
        "queue_empty_in_all_samples": all(count == 0 for count in active_counts),
        "no_new_enqueues_observed": new_enqueues == 0,
        "queue_only_quiescence_observed": (
            all(count == 0 for count in active_counts) and new_enqueues == 0
        ),
        "provider_call_drain_verified": False,
        "upstream_producers_paused_verified": False,
        "interpretation": (
            "Queue database evidence only. This report does not verify provider-side "
            "in-flight requests or prove upstream producers are paused."
        ),
    }


def run_diagnostic(connection_factory: Any, *, sample_count: int,
                   interval_seconds: int, stale_running_seconds: int,
                   sleep: Any = time.sleep) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    first_sample_at = None
    for index in range(sample_count):
        sample = _snapshot(connection_factory, first_sample_at, stale_running_seconds)
        samples.append(sample)
        if index == 0:
            first_sample_at = datetime.fromisoformat(
                sample["sampled_at_utc"].replace("Z", "+00:00")
            )
        if index + 1 < sample_count:
            sleep(interval_seconds)
    return build_report(samples)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        # Match the existing production preflight's hostname-verified TLS path.
        require_verified_database_tls()
        materialize_database_url()
        materialize_database_ssl_root_cert()
        from app.config import settings
        import psycopg

        report = run_diagnostic(
            lambda: psycopg.connect(settings.database_url, connect_timeout=10),
            sample_count=args.samples,
            interval_seconds=args.interval_seconds,
            stale_running_seconds=args.stale_running_seconds,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        print("PRODUCTION_QUEUE_DIAGNOSTIC=PASS (read-only aggregate snapshots only)")
        return 0
    except Exception as exc:
        # Do not echo driver errors: they can contain host or connection details.
        print(
            f"PRODUCTION_QUEUE_DIAGNOSTIC=FAIL ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
