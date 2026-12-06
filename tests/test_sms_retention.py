"""Scoped unmatched-SMS retention tests: dry-run, cutoff, isolation and idempotency."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select
from sqlalchemy.pool import StaticPool

from app.persistence.models import (
    Business, EventLog, ProviderWebhookEvent, Tenant,
)
from app.workers.sms_retention import redact_unmatched_sender_events


def _database():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(engine, "connect", lambda conn, record: conn.execute("PRAGMA foreign_keys=ON"))
    SQLModel.metadata.create_all(engine)
    return engine


def _seed(engine, *, now):
    old = now - timedelta(days=31)
    recent = now - timedelta(days=29)
    with Session(engine) as session:
        session.add_all([
            Tenant(id="retention-tenant-a", name="Retention tenant A", region="US"),
            Tenant(id="retention-tenant-b", name="Retention tenant B", region="US"),
        ])
        session.flush()
        session.add_all([
            Business(
                id="retention-business-a", tenant_id="retention-tenant-a",
                name="Retention business A", vertical="general", region="US",
            ),
            Business(
                id="retention-business-b", tenant_id="retention-tenant-b",
                name="Retention business B", vertical="general", region="US",
            ),
        ])
        session.flush()
        session.add_all([
            ProviderWebhookEvent(
                tenant_id="retention-tenant-a", business_id="retention-business-a",
                provider="twilio", event_key="old-a", event_type="sms.unmatched_sender",
                payload={"MessageSid": "SM-OLD-A", "From": "+15550000001", "body_length": 4},
                status="ignored", created_at=old,
            ),
            ProviderWebhookEvent(
                tenant_id="retention-tenant-a", business_id="retention-business-a",
                provider="twilio", event_key="recent-a", event_type="sms.unmatched_sender",
                payload={"MessageSid": "SM-RECENT-A", "From": "+15550000002", "body_length": 5},
                status="ignored", created_at=recent,
            ),
            ProviderWebhookEvent(
                tenant_id="retention-tenant-b", business_id="retention-business-b",
                provider="twilio", event_key="old-b", event_type="sms.unmatched_sender",
                payload={"MessageSid": "SM-OLD-B", "From": "+15550000003", "body_length": 6},
                status="ignored", created_at=old,
            ),
            ProviderWebhookEvent(
                tenant_id="retention-tenant-a", business_id="retention-business-a",
                provider="twilio", event_key="old-hmac", event_type="sms.unmatched_sender",
                payload={"MessageSid": "SM-HMAC", "from_hmac_sha256": "a" * 64, "body_length": 7},
                status="ignored", created_at=old,
            ),
        ])
        session.commit()


def test_sms_retention_dry_run_changes_nothing():
    engine = _database()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    _seed(engine, now=now)
    try:
        result = redact_unmatched_sender_events(
            tenant_id="retention-tenant-a",
            business_id="retention-business-a",
            dry_run=True,
            now=now,
            session_factory_override=lambda: Session(engine),
        )
        assert result == {
            "mode": "dry-run", "retention_days": 30,
            "eligible_events": 2, "redacted_events": 0,
        }
        with Session(engine) as session:
            old = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.id == old_id
            )).one()
            old_hmac = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.id == old_hmac_id
            )).one()
            assert old.payload["From"] == "+15550000001"
            assert old_hmac.payload["from_hmac_sha256"] == "a" * 64
            assert session.exec(select(EventLog)).all() == []
    finally:
        engine.dispose()


def test_sms_retention_redacts_only_old_rows_in_exact_tenant_business_scope():
    engine = _database()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    _seed(engine, now=now)
    try:
        with Session(engine) as session:
            old_id = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "old-a"
            )).one().id
            old_hmac_id = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "old-hmac"
            )).one().id
        result = redact_unmatched_sender_events(
            tenant_id="retention-tenant-a",
            business_id="retention-business-a",
            dry_run=False,
            now=now,
            session_factory_override=lambda: Session(engine),
        )
        assert result == {
            "mode": "execute", "retention_days": 30,
            "eligible_events": 2, "redacted_events": 2,
        }
        with Session(engine) as session:
            old = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "old-a"
            )).one()
            old_hmac = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "old-hmac"
            )).one()
            recent = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "recent-a"
            )).one()
            other_tenant = session.exec(select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.event_key == "old-b"
            )).one()
            assert old.payload == {"body_length": 4}
            assert old_hmac.payload == {"body_length": 7}
            assert old.event_key == f"redacted:{old.id}"
            assert old_hmac.event_key == f"redacted:{old_hmac.id}"
            assert recent.payload["From"] == "+15550000002"
            assert other_tenant.payload["From"] == "+15550000003"

            audit = session.exec(select(EventLog).where(
                EventLog.event_type == "sms.unmatched_sender.redaction"
            )).one()
            assert audit.payload == {"redacted_event_count": 2}
            assert "+15550000001" not in repr(audit.payload)
            assert "SM-OLD-A" not in repr(audit.payload)
            assert old.event_key != "old-a"
    finally:
        engine.dispose()


def test_sms_retention_second_execution_is_noop():
    engine = _database()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    _seed(engine, now=now)
    try:
        first = redact_unmatched_sender_events(
            tenant_id="retention-tenant-a",
            business_id="retention-business-a",
            dry_run=False, now=now,
            session_factory_override=lambda: Session(engine),
        )
        second = redact_unmatched_sender_events(
            tenant_id="retention-tenant-a",
            business_id="retention-business-a",
            dry_run=False, now=now,
            session_factory_override=lambda: Session(engine),
        )
        assert first["redacted_events"] == 2
        assert second["eligible_events"] == 0
        assert second["redacted_events"] == 0
        with Session(engine) as session:
            audits = session.exec(select(EventLog).where(
                EventLog.event_type == "sms.unmatched_sender.redaction"
            )).all()
            assert len(audits) == 1
    finally:
        engine.dispose()
