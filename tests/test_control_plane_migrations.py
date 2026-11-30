from pathlib import Path

from alembic import command
from alembic.config import Config


def test_control_plane_migrations_create_only_directory_auth_tables(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic-control.ini"))
    command.upgrade(config, "head", sql=True)
    sql = capsys.readouterr().out.lower()
    assert "create table tenant_database_assignments" in sql
    assert "create table tenant_database_assignment_audits" in sql
    assert "create table control_plane_api_keys" in sql
    assert "create table control_plane_api_key_grants" in sql
    assert "control_plane_alembic_version" in sql
    for customer_table in ("tenants", "businesses", "contacts", "conversations", "messages",
                          "appointments", "leads", "campaigns", "queue_task_records"):
        assert f"create table {customer_table}" not in sql
    assert "fk_control_plane_api_key_grants_key" in sql
    assert "create table control_plane_credential_copy_audits" in sql
    assert "trg_control_plane_credential_copy_audit_append_only" in sql
