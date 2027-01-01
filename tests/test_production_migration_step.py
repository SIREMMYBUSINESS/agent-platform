from pathlib import Path

import pytest

from scripts.production_migration_chain import EXPECTED_PARENTS
from scripts.production_migration_step import (
    ROOT,
    execute_single_upgrade,
    validate_revision_pair,
)


def test_every_reviewed_edge_is_accepted_as_one_revision():
    for target, parent in EXPECTED_PARENTS.items():
        assert validate_revision_pair(parent, target) is None


@pytest.mark.parametrize(
    ("parent", "target"),
    [
        ("0029_single_worker_heartbeat", "0046_redundant_index_cleanup"),
        ("0029_single_worker_heartbeat", "head"),
        ("0045_public_demo_chat", "0046_redundant_index_cleanup+1"),
        ("not-a-revision", "0030_tenant_db_route"),
        ("0030_tenant_db_route", "0030_tenant_db_route"),
        ("0045_public_demo_chat", "0030_tenant_db_route"),
        ("0029_single_worker_heartbeat", "0030_tenant_db_route:0046_redundant_index_cleanup"),
    ],
)
def test_rejects_head_arbitrary_skipped_and_multi_revision_targets(parent, target):
    with pytest.raises(ValueError):
        validate_revision_pair(parent, target)


def test_upgrade_helper_invokes_alembic_once_for_one_literal_target():
    class FakeAlembic:
        def __init__(self):
            self.calls = []

        def upgrade(self, config, target):
            self.calls.append((config, target))

    fake = FakeAlembic()
    config = object()
    execute_single_upgrade(fake, config, "0030_tenant_db_route")
    assert fake.calls == [(config, "0030_tenant_db_route")]


def test_upgrade_failure_is_propagated_without_retry():
    class FakeAlembic:
        def __init__(self):
            self.calls = 0

        def upgrade(self, config, target):
            self.calls += 1
            raise TimeoutError("simulated timeout")

    fake = FakeAlembic()
    with pytest.raises(TimeoutError):
        execute_single_upgrade(fake, object(), "0030_tenant_db_route")
    assert fake.calls == 1


def test_runner_has_lock_bounded_timeouts_and_new_connection_verification():
    source = (ROOT / "scripts" / "production_migration_step.py").read_text()
    assert "pg_try_advisory_lock" in source
    assert "SET lock_timeout" in source
    assert "SET statement_timeout" in source
    assert "SET idle_in_transaction_session_timeout" in source
    assert "_verify_new_connection(engine, target)" in source
    assert "verify_revision_invariants(verification, expected_revision)" in source
    assert "SET TRANSACTION READ ONLY" in source
    assert "pg_advisory_unlock" in source
    assert "alembic_command.upgrade(config, target)" in source
    assert source.count(".upgrade(config, target)") == 1


def test_runner_rejects_non_private_database_host_and_requires_verify_full_tls():
    source = (ROOT / "scripts" / "production_migration_step.py").read_text()
    assert 'endswith(".railway.internal")' in source
    assert 'query["sslmode"] = "verify-full"' in source
    assert 'query["sslrootcert"] = str(ca_path)' in source


def test_manual_workflow_is_single_step_and_production_approval_gated():
    workflow = (
        ROOT / ".github" / "workflows" / "railway-production-migration-step.yml"
    ).read_text()
    sandbox = (
        ROOT / ".railway" / "production-migration-step-sandbox.mjs"
    ).read_text()
    assert "workflow_dispatch:" in workflow
    assert "environment: production" in workflow
    assert 'networkIsolation: "PRIVATE"' in sandbox
    assert "matrix:" not in workflow
    assert "authorize_production_migration" in workflow
    assert "timeout-minutes:" in workflow
    assert "command.upgrade" not in workflow


def test_workflow_does_not_automate_other_production_operations():
    workflow = (
        ROOT / ".github" / "workflows" / "railway-production-migration-step.yml"
    ).read_text().lower()
    for forbidden in ("backup-create", "restore-from-backup", "stop-service", "restart-service",
                      "queue retry", "provider send", "outreach resumption"):
        assert forbidden not in workflow
