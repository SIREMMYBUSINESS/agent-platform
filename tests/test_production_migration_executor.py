import os

import pytest

from scripts import production_migration_executor as executor


def test_backup_attestation_fails_closed_even_with_legacy_boolean(monkeypatch):
    monkeypatch.setenv("PRODUCTION_BACKUP_RESTORE_VERIFIED", "true")
    monkeypatch.setenv("RESTORE_ATTESTATION_SHA256", "a" * 64)
    with pytest.raises(RuntimeError, match="trusted backup-restore attestation verifier is not configured"):
        executor.require_backup_restore_attestation()


def test_executor_does_not_accept_quiescence_boolean(monkeypatch):
    monkeypatch.setenv("OUTREACH_QUIESCENCE_VERIFIED", "true")
    monkeypatch.setenv("PRODUCTION_BACKUP_RESTORE_VERIFIED", "true")
    with pytest.raises(RuntimeError, match="trusted backup-restore attestation verifier"):
        executor.require_backup_restore_attestation()


def test_executor_rechecks_quiescence_and_api_health(monkeypatch):
    from scripts import verify_outreach_quiescence as checker

    calls = []
    expected = {
        "result": "OUTREACH_QUIESCENCE=PASS",
        "worker_id": "worker-service-id",
        "database": "railway",
        "samples": [],
    }
    monkeypatch.setenv("PRODUCTION_WORKER_SERVICE_ID", "worker-service-id")
    monkeypatch.setenv("PRODUCTION_API_HEALTH_URL", "https://api.example.com/health")
    monkeypatch.setattr(checker, "check_api_health", lambda url: calls.append(("health", url)))
    monkeypatch.setattr(
        checker,
        "verify_quiescence",
        lambda connection, **kwargs: calls.append(("quiescence", kwargs)) or expected,
    )

    report = executor.verify_live_quiescence(object())

    assert report is expected
    assert calls == [
        ("health", "https://api.example.com/health"),
        (
            "quiescence",
            {
                "worker_id": "worker-service-id",
                "expected_database": "railway",
                "observation_seconds": 20,
                "sample_interval_seconds": 5,
                "max_heartbeat_age_seconds": 300,
            },
        ),
        ("health", "https://api.example.com/health"),
    ]


def test_executor_rejects_failed_quiescence_report(monkeypatch):
    from scripts import verify_outreach_quiescence as checker

    monkeypatch.setenv("PRODUCTION_WORKER_SERVICE_ID", "worker-service-id")
    monkeypatch.setenv("PRODUCTION_API_HEALTH_URL", "https://api.example.com/health")
    monkeypatch.setattr(checker, "check_api_health", lambda _url: None)
    monkeypatch.setattr(checker, "verify_quiescence", lambda *_args, **_kwargs: {"result": "FAIL"})

    with pytest.raises(RuntimeError, match="executor-side outreach quiescence"):
        executor.verify_live_quiescence(object())



def test_migration_workflow_remains_hard_disabled_and_uses_no_boolean_proof_gates():
    from pathlib import Path

    workflow = Path(".github/workflows/railway-production-db-migration.yml").read_text()
    sandbox = Path(".railway/production-migration-sandbox.mjs").read_text()
    executor_source = Path("scripts/production_migration_executor.py").read_text()

    assert "if: ${{ false }}" in workflow
    assert "OUTREACH_QUIESCENCE_VERIFIED=true" not in sandbox
    assert 'os.environ.get("PRODUCTION_BACKUP_RESTORE_VERIFIED")' not in executor_source
    assert 'os.environ.get("OUTREACH_QUIESCENCE_VERIFIED")' not in executor_source
