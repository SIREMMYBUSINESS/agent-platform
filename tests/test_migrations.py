from pathlib import Path

from alembic import command
from alembic.config import Config


def test_initial_migration_renders_postgresql_schema_offline(capsys):
    repository_root = Path(__file__).resolve().parents[1]
    config = Config(str(repository_root / "alembic.ini"))

    command.upgrade(config, "head", sql=True)

    sql = capsys.readouterr().out.lower()
    for table_name in (
        "conversation_assignments",
        "workflow_executions",
        "follow_up_tasks",
        "api_keys",
        "api_key_grants",
        "appointments",
        "appointment_slots",
        "tenants",
        "businesses",
        "contacts",
        "conversations",
        "messages",
        "workflow_state_records",
        "event_logs",
        "escalation_tickets",
        "routing_rules",
        "services",
        "staff",
        "workspace_staff_mappings",
        "workspace_staff_mapping_events",
        "lead_sources",
        "leads",
        "lead_enrichments",
        "lead_scores",
        "lead_state_transitions",
        "lead_event_logs",
        "campaigns",
        "campaign_sequences",
        "campaign_steps",
        "campaign_enrollments",
        "campaign_step_runs",
        "campaign_event_logs",
        "contact_channel_consents",
        "campaign_replies",
        "outreach_messages",
        "outreach_delivery_attempts",
        "crm_sync_records",
        "policy_profiles",
        "country_policies",
        "consent_records",
        "suppression_rules",
        "policy_decision_logs",
        "queue_task_records",
        "feedback_events",
        "optimization_metrics",
        "optimization_recommendations",
        "optimization_feature_flags",
        "optimization_audit_logs",
        "tenant_region_configs",
        "region_policy_overrides",
        "region_audit_logs",
        "region_feature_flags",
        "business_vertical_profiles",
        "vertical_intake_sessions",
        "tenant_database_assignment_audits",
    ):
        assert f"create table {table_name}" in sql

    assert "jsonb" in sql
    assert "timestamp with time zone" in sql
    assert "fk_conversations_tenant_contact_business" in sql
    assert "uq_conversations_tenant_id" in sql
    assert "fk_api_key_grants_key" in sql
    assert "uq_api_keys_hash" in sql
    assert "uq_queue_tasks_idempotency" in sql
    assert "ix_queue_tasks_due" in sql
    assert "ck_conversations_status" in sql
    assert "fk_conversation_assignments_staff" in sql
    assert "alter table conversations add column status" in sql
    assert "assigned_staff_id" in sql
    assert "fk_escalation_tickets_assigned_staff" in sql
    assert '"allowed":true' in sql
    assert '"allowed"%(true)s' not in sql
    assert "add column default_region_id" in sql
    assert "add column region_id" in sql
    assert "add column last_visit_at" in sql


def test_api_key_migration_downgrade_renders_in_dependency_order(capsys):
    repository_root = Path(__file__).resolve().parents[1]
    config = Config(str(repository_root / "alembic.ini"))
    command.downgrade(config, "0008_api_key_auth:0007_geo_policy_engine", sql=True)
    sql = capsys.readouterr().out.lower()
    assert sql.index("drop table api_key_grants") < sql.index("drop table api_keys")


def test_conversation_migration_downgrade_preserves_existing_conversations(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.downgrade(config, "0009_conversation_management:0008_api_key_auth", sql=True)
    sql = capsys.readouterr().out.lower()
    assert "drop table conversation_assignments" in sql
    assert "alter table conversations drop column status" in sql
    assert "drop table conversations" not in sql


def test_provider_receipt_migration_adds_and_drops_receipt_columns(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0013_provider_delivery_receipts", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "add column provider_message_id" in upgrade_sql
    assert "add column provider_status" in upgrade_sql
    assert "uq_outreach_messages_provider_id" in upgrade_sql

    command.downgrade(config, "0013_provider_delivery_receipts:0012_crm_sync", sql=True)
    downgrade_sql = capsys.readouterr().out.lower()
    assert "drop column provider_message_id" in downgrade_sql
    assert "drop column provider_status" in downgrade_sql


def test_long_revision_migration_widens_alembic_version_column(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0020_appointment_proposal_options", sql=True)
    sql = capsys.readouterr().out.lower()
    assert "alter table alembic_version alter column version_num type varchar(128)" in sql



def test_workspace_staff_mapping_migration_downgrade_removes_audit_before_mapping(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.downgrade(
        config,
        "0034_workspace_staff_mappings:0033_business_voice_rate_limits",
        sql=True,
    )
    sql = capsys.readouterr().out.lower()
    assert sql.index("drop table workspace_staff_mapping_events") < sql.index(
        "drop table workspace_staff_mappings"
    )



def test_message_staff_sender_migration_adds_and_drops_attribution_constraints(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0035_message_sent_by_staff", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "add column sent_by_staff_id" in upgrade_sql
    assert "fk_messages_sent_by_staff" in upgrade_sql
    assert "ck_messages_sent_by_outbound_only" in upgrade_sql

    command.downgrade(config, "0035_message_sent_by_staff:0034_workspace_staff_mappings", sql=True)
    downgrade_sql = capsys.readouterr().out.lower()
    assert "drop constraint fk_messages_sent_by_staff" in downgrade_sql
    assert "drop constraint ck_messages_sent_by_outbound_only" in downgrade_sql
    assert "drop column sent_by_staff_id" in downgrade_sql


def test_booking_overlap_migration_renders_immutable_utc_ranges_offline(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0037_booking_slot_overlap_protection", sql=True)
    sql = capsys.readouterr().out.lower()

    assert "tsrange(" in sql
    assert "starts_at at time zone 'utc'" in sql
    assert "ends_at at time zone 'utc'" in sql
    assert "ex_appointment_slots_no_staff_overlap" in sql
    assert "tstzrange(" not in sql



def test_staff_availability_migration_renders_all_availability_tables(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0038_staff_availability_and_holidays", sql=True)
    sql = capsys.readouterr().out.lower()
    assert "add column schedule_mode" in sql
    assert "inherit_business_hours" in sql
    assert "create table staff_weekly_schedules" in sql
    assert "create table staff_time_off" in sql
    assert "create table business_holidays" in sql
    assert "fk_staff_weekly_schedules_staff" in sql
    assert "fk_staff_time_off_staff" in sql
    assert "uq_business_holidays_business_date" in sql


def test_voice_call_consent_and_capture_migration_adds_and_drops_call_scoped_tables(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0039_voice_transcription_consent_and_call_capture", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "create table voice_transcription_consents" in upgrade_sql
    assert "uq_voice_transcription_consent_call" in upgrade_sql
    assert "transcription_permitted = (outcome = 'accepted')" in upgrade_sql
    assert "create table voice_call_captures" in upgrade_sql
    assert "uq_voice_call_capture_call" in upgrade_sql
    assert "fk_voice_call_captures_contact" in upgrade_sql
    assert "fk_voice_call_captures_lead" in upgrade_sql

    command.downgrade(
        config,
        "0039_voice_transcription_consent_and_call_capture:0038_staff_availability_and_holidays",
        sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert downgrade_sql.index("drop table voice_call_captures") < downgrade_sql.index(
        "drop table voice_transcription_consents"
    )


def test_voice_booking_turn_migration_creates_and_drops_idempotency_table(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0040_voice_call_booking_turns", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "create table voice_call_turns" in upgrade_sql
    assert "uq_voice_call_turn_index" in upgrade_sql
    assert "fk_voice_call_turns_capture" in upgrade_sql
    assert "fk_voice_call_turns_conversation" in upgrade_sql
    assert "fk_voice_call_turns_appointment" in upgrade_sql
    assert "ck_voice_call_turns_digest" in upgrade_sql

    command.downgrade(
        config,
        "0040_voice_call_booking_turns:0039_voice_transcription_consent_and_call_capture",
        sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "drop table voice_call_turns" in downgrade_sql


def test_tenant_directory_audit_migration_is_append_only_and_reversible(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0041_tenant_directory_audit", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "create table tenant_database_assignment_audits" in upgrade_sql
    assert "ix_tenant_database_assignment_audits_tenant_created" in upgrade_sql
    assert "trg_tenant_database_assignment_audit_append_only" in upgrade_sql
    assert "reject_tenant_database_assignment_audit_mutation" in upgrade_sql

    command.downgrade(
        config, "0041_tenant_directory_audit:0040_voice_call_booking_turns", sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "drop trigger if exists trg_tenant_database_assignment_audit_append_only" in downgrade_sql
    assert "drop function if exists reject_tenant_database_assignment_audit_mutation" in downgrade_sql
    assert "drop table tenant_database_assignment_audits" in downgrade_sql



def test_tenant_default_business_migration_adds_composite_fk_and_safe_backfill(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0042_tenant_default_business", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "add column default_business_id" in upgrade_sql
    assert "fk_tenants_default_business" in upgrade_sql
    assert "references businesses (tenant_id, id)" in upgrade_sql
    assert "count(*)" in upgrade_sql
    assert "1 = (" in upgrade_sql
    assert "min(business.id)" in upgrade_sql

    command.downgrade(
        config, "0042_tenant_default_business:0041_tenant_directory_audit", sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "drop constraint fk_tenants_default_business" in downgrade_sql
    assert "drop column default_business_id" in downgrade_sql


def test_outreach_provider_outcome_migration_is_additive_and_fail_closed(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0043_outreach_provider_outcomes", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "add column provider_call_started_at" in upgrade_sql
    assert "outcome_unknown" in upgrade_sql
    assert "create table outreach_delivery_attempts" in upgrade_sql
    assert "uq_outreach_delivery_attempts_number" in upgrade_sql
    assert "ix_outreach_messages_status" in upgrade_sql
    assert "gen_random_uuid()" in upgrade_sql
    assert "legacy_sending_state_ambiguous" in upgrade_sql
    assert "insert into outreach_delivery_attempts" in upgrade_sql
    assert "select gen_random_uuid()" in upgrade_sql
    assert "from outreach_messages" in upgrade_sql
    assert upgrade_sql.index("update outreach_messages") < upgrade_sql.index(
        "create index ix_outreach_messages_status"
    )
    assert upgrade_sql.index("insert into outreach_delivery_attempts") < upgrade_sql.index(
        "create index ix_outreach_delivery_attempts_scope_created"
    )

    command.downgrade(
        config, "0043_outreach_provider_outcomes:0042_tenant_default_business", sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "outcome_unknown_downgraded_fail_closed" in downgrade_sql
    assert "drop table outreach_delivery_attempts" in downgrade_sql
    assert "drop column provider_call_started_at" in downgrade_sql


def test_outreach_delivery_lease_migration_is_additive_and_reversible(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0044_outreach_delivery_leases", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "add column delivery_lease_expires_at" in upgrade_sql
    assert "ix_outreach_messages_delivery_lease" in upgrade_sql
    assert "interval '60 seconds'" in upgrade_sql

    command.downgrade(
        config, "0044_outreach_delivery_leases:0043_outreach_provider_outcomes", sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "delivery_lease_downgraded_fail_closed" in downgrade_sql
    assert "drop column delivery_lease_expires_at" in downgrade_sql



def test_postgres_duplicate_index_cleanup_uses_concurrent_drops_and_is_reversible(capsys):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "0046_redundant_index_cleanup", sql=True)
    upgrade_sql = capsys.readouterr().out.lower()
    assert "drop index concurrently if exists ix_businesses_tenant_id" in upgrade_sql
    assert "drop index concurrently if exists ix_contact_channel_consents_lookup" in upgrade_sql
    assert "drop constraint uq_businesses_tenant_id" not in upgrade_sql
    assert "drop constraint uq_contact_channel_consent_scope" not in upgrade_sql

    command.downgrade(
        config, "0046_redundant_index_cleanup:0045_public_demo_chat", sql=True,
    )
    downgrade_sql = capsys.readouterr().out.lower()
    assert "create index concurrently if not exists ix_businesses_tenant_id" in downgrade_sql
    assert "on businesses (tenant_id, id)" in downgrade_sql
    assert "create index concurrently if not exists ix_contact_channel_consents_lookup" in downgrade_sql
    assert "on contact_channel_consents (tenant_id, business_id, contact_id, channel)" in downgrade_sql


