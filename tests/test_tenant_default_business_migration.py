"""Migration backfill safety and audit-output tests using disposable IDs."""

import importlib.util
import logging
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations" / "versions" / "0042_tenant_default_business.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("tenant_default_business_migration", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_backfill_defaults_only_for_exactly_one_business_and_logs_each_tenant(caplog):
    engine = create_engine("sqlite://")
    tenant_single, tenant_empty, tenant_multi = (f"tenant-{uuid4()}" for _ in range(3))
    business_single = f"business-{uuid4()}"
    multi_businesses = (f"business-{uuid4()}", f"business-{uuid4()}")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE tenants (id VARCHAR PRIMARY KEY, default_business_id VARCHAR)"))
            connection.execute(text("CREATE TABLE businesses (id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL)"))
            connection.execute(text("INSERT INTO tenants (id) VALUES (:id), (:empty), (:multi)"), {
                "id": tenant_single, "empty": tenant_empty, "multi": tenant_multi,
            })
            connection.execute(text("INSERT INTO businesses (id, tenant_id) VALUES (:single, :multi_a), (:multi_b, :multi), (:multi_c, :multi)"), {
                "single": business_single, "multi_a": tenant_single,
                "multi_b": multi_businesses[0], "multi_c": multi_businesses[1],
                "multi": tenant_multi,
            })

        migration = _load_migration()
        with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"):
            with engine.begin() as connection:
                migration._backfill_defaults(connection)

        with engine.connect() as connection:
            defaults = dict(connection.execute(text(
                "SELECT id, default_business_id FROM tenants"
            )).all())
        assert defaults[tenant_single] == business_single
        assert defaults[tenant_empty] is None
        assert defaults[tenant_multi] is None

        report = [record.message for record in caplog.records if "tenant_default_business_backfill" in record.message]
        assert len(report) == 3
        assert any(tenant_single in line and "outcome=defaulted_single_business" in line for line in report)
        assert any(tenant_empty in line and "outcome=no_business_unset" in line for line in report)
        assert any(tenant_multi in line and "outcome=multiple_businesses_unset" in line for line in report)
    finally:
        engine.dispose()
