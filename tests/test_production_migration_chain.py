from pathlib import Path
import shutil

import pytest

from scripts.production_migration_chain import (
    EXPECTED_PARENTS,
    START_REVISION,
    TARGET_REVISION,
    verify_migration_chain,
)


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations" / "versions"


def test_repository_has_exact_linear_0029_to_0046_chain():
    chain = verify_migration_chain(MIGRATIONS)

    assert chain[0] == START_REVISION
    assert chain[-1] == TARGET_REVISION
    assert len(chain) == len(EXPECTED_PARENTS) + 1
    assert chain[1:] == list(EXPECTED_PARENTS)


def _copy_migrations(destination: Path) -> Path:
    target = destination / "versions"
    shutil.copytree(MIGRATIONS, target)
    return target


def test_chain_verifier_fails_closed_on_wrong_intermediate_parent(tmp_path):
    directory = _copy_migrations(tmp_path)
    migration = directory / "0037_booking_slot_overlap_protection.py"
    source = migration.read_text(encoding="utf-8")
    source = source.replace(
        'down_revision = "0036_nullable_event_log_conversation"',
        'down_revision = "0035_message_sent_by_staff"',
    )
    migration.write_text(source, encoding="utf-8")

    with pytest.raises(ValueError, match="0037_booking_slot_overlap_protection must descend"):
        verify_migration_chain(directory)


def test_chain_verifier_rejects_duplicate_revision_ids(tmp_path):
    directory = _copy_migrations(tmp_path)
    duplicate = directory / "duplicate_0037.py"
    shutil.copyfile(directory / "0037_booking_slot_overlap_protection.py", duplicate)

    with pytest.raises(ValueError, match="duplicate Alembic revision"):
        verify_migration_chain(directory)


def test_chain_verifier_rejects_additional_head_or_branch(tmp_path):
    directory = _copy_migrations(tmp_path)
    (directory / "0046_unreviewed_branch.py").write_text(
        'revision = "0046_unreviewed_branch"\n'
        'down_revision = "0045_public_demo_chat"\n'
        'branch_labels = None\n'
        'depends_on = None\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="expected exactly one Alembic head"):
        verify_migration_chain(directory)


def test_preflight_calls_chain_verifier_before_opening_database():
    source = (
        ROOT / "scripts" / "production_migration_preflight.py"
    ).read_text(encoding="utf-8")

    verify_position = source.index("migration_chain = verify_migration_chain")
    connect_position = source.index("psycopg.connect(settings.database_url")
    assert verify_position < connect_position
    assert '"verified_migration_chain": migration_chain' in source
