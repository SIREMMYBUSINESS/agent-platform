"""Read-only, revision-specific post-migration invariants.

This module is called only after Alembic returns successfully, over a fresh
read-only PostgreSQL connection. A missing object or failed data invariant
blocks the next manual revision checkpoint.
"""
from __future__ import annotations

from sqlalchemy import text


# Exact table names created by each migration.
TABLES = {
    "0030_tenant_db_route": ("tenant_database_assignments",),
    "0031_voice_number_routes": ("voice_number_routes",),
    "0032_workspace_identity_magic_links": (
        "workspace_users", "tenant_memberships", "magic_link_challenges",
        "auth_login_tickets", "workspace_sessions",
    ),
    "0034_workspace_staff_mappings": (
        "workspace_staff_mappings", "workspace_staff_mapping_events",
    ),
    "0038_staff_availability_and_holidays": (
        "staff_weekly_schedules", "staff_time_off", "business_holidays",
    ),
    "0039_voice_transcription_consent_and_call_capture": (
        "voice_transcription_consents", "voice_call_captures",
    ),
    "0040_voice_call_booking_turns": ("voice_call_turns",),
    "0041_tenant_directory_audit": ("tenant_database_assignment_audits",),
    "0043_outreach_provider_outcomes": ("outreach_delivery_attempts",),
    "0045_public_demo_chat": (
        "public_demo_sessions", "public_demo_messages", "public_demo_rate_limits",
    ),
}

# (table, column, expected information_schema.is_nullable)
COLUMNS = {
    "0033_business_voice_rate_limits": (("businesses", "voice_calls_per_minute", "NO"),),
    "0035_message_sent_by_staff": (("messages", "sent_by_staff_id", "YES"),),
    "0036_nullable_event_log_conversation": (("event_logs", "conversation_id", "YES"),),
    "0037_booking_slot_overlap_protection": (
        ("appointment_slots", "buffer_before_minutes", "NO"),
        ("appointment_slots", "buffer_after_minutes", "NO"),
    ),
    "0038_staff_availability_and_holidays": (("staff", "schedule_mode", "NO"),),
    "0042_tenant_default_business": (("tenants", "default_business_id", "YES"),),
    "0043_outreach_provider_outcomes": (
        ("outreach_messages", "provider_call_started_at", "YES"),
    ),
    "0044_outreach_delivery_leases": (
        ("outreach_messages", "delivery_lease_expires_at", "YES"),
    ),
}

# Constraint names and PostgreSQL constraint types.
CONSTRAINTS = {
    "0030_tenant_db_route": {
        "pk_tenant_database_assignments": "p",
        "ck_tenant_database_assignments_status": "c",
    },
    "0031_voice_number_routes": {
        "pk_voice_number_routes": "p",
        "ck_voice_number_routes_status": "c",
    },
    "0032_workspace_identity_magic_links": {
        "pk_workspace_users": "p",
        "uq_workspace_users_email": "u",
        "ck_tenant_memberships_role": "c",
        "ck_tenant_memberships_status": "c",
        "uq_tenant_memberships_tenant_user": "u",
        "uq_magic_link_challenges_token_hash": "u",
        "uq_auth_login_tickets_token_hash": "u",
        "uq_workspace_sessions_token_hash": "u",
        "ck_workspace_sessions_expiry": "c",
    },
    "0033_business_voice_rate_limits": {
        "ck_businesses_voice_calls_per_minute": "c",
    },
    "0034_workspace_staff_mappings": {
        "uq_workspace_staff_mappings_user": "u",
        "uq_workspace_staff_mappings_staff": "u",
        "ck_workspace_staff_mapping_events_type": "c",
    },
    "0035_message_sent_by_staff": {
        "fk_messages_sent_by_staff": "f",
        "ck_messages_sent_by_outbound_only": "c",
    },
    "0037_booking_slot_overlap_protection": {
        "ck_appointment_slots_status": "c",
        "ck_appointment_slots_nonnegative_buffers": "c",
        "ex_appointment_slots_no_staff_overlap": "x",
    },
    "0038_staff_availability_and_holidays": {
        "ck_staff_schedule_mode": "c",
        "uq_staff_weekly_schedules_staff_day": "u",
        "ck_staff_weekly_schedules_weekday": "c",
        "ck_staff_weekly_schedules_hours": "c",
        "ck_staff_time_off_end_after_start": "c",
        "uq_business_holidays_business_date": "u",
    },
    "0039_voice_transcription_consent_and_call_capture": {
        "uq_voice_transcription_consent_call": "u",
        "ck_voice_transcription_consents_outcome": "c",
        "ck_voice_transcription_consents_permission": "c",
        "uq_voice_call_capture_call": "u",
    },
    "0040_voice_call_booking_turns": {
        "uq_voice_call_turn_index": "u",
        "ck_voice_call_turns_index": "c",
        "ck_voice_call_turns_digest": "c",
    },
    "0041_tenant_directory_audit": {
        "ck_tenant_database_assignment_audits_action": "c",
        "ck_tenant_database_assignment_audits_reason": "c",
    },
    "0042_tenant_default_business": {
        "fk_tenants_default_business": "f",
    },
    "0043_outreach_provider_outcomes": {
        "ck_outreach_messages_status": "c",
        "pk_outreach_delivery_attempts": "p",
        "uq_outreach_delivery_attempts_number": "u",
        "fk_outreach_delivery_attempts_message": "f",
        "ck_outreach_delivery_attempts_number": "c",
        "ck_outreach_delivery_attempts_outcome": "c",
    },
    "0045_public_demo_chat": {
        "ck_public_demo_sessions_turn_count": "c",
        "uq_public_demo_messages_turn_role": "u",
        "ck_public_demo_messages_role": "c",
        "ck_public_demo_messages_source": "c",
        "ck_public_demo_rate_count": "c",
    },
    "0046_redundant_index_cleanup": {
        "uq_businesses_tenant_id": "u",
        "uq_contact_channel_consent_scope": "u",
    },
}

# Non-constraint indexes that must be valid and ready after their revision.
INDEXES = {
    "0030_tenant_db_route": ("ix_tenant_database_assignments_region_status",),
    "0031_voice_number_routes": ("ix_voice_number_routes_scope",),
    "0032_workspace_identity_magic_links": (
        "ix_tenant_memberships_user_status", "ix_tenant_memberships_tenant_status",
        "ix_magic_link_challenges_user_created", "ix_workspace_sessions_user_tenant",
    ),
    "0034_workspace_staff_mappings": (
        "ix_workspace_staff_mappings_scope",
        "ix_workspace_staff_mapping_events_scope_created",
    ),
    "0038_staff_availability_and_holidays": (
        "ix_staff_weekly_schedules_scope", "ix_staff_time_off_scope_interval",
        "ix_business_holidays_scope_date_active",
    ),
    "0039_voice_transcription_consent_and_call_capture": (
        "ix_voice_transcription_consents_scope", "ix_voice_call_captures_scope_created",
    ),
    "0040_voice_call_booking_turns": ("ix_voice_call_turns_scope",),
    "0041_tenant_directory_audit": (
        "ix_tenant_database_assignment_audits_tenant_created",
    ),
    "0043_outreach_provider_outcomes": (
        "ix_outreach_messages_status",
        "ix_outreach_delivery_attempts_scope_created",
    ),
    "0044_outreach_delivery_leases": ("ix_outreach_messages_delivery_lease",),
    "0045_public_demo_chat": (
        "ix_public_demo_sessions_expiry", "ix_public_demo_messages_session_turn",
    ),
}

EXTENSIONS = {
    "0037_booking_slot_overlap_protection": ("btree_gist",),
}

TRIGGERS = {
    "0041_tenant_directory_audit": (
        ("tenant_database_assignment_audits", "trg_tenant_database_assignment_audit_append_only"),
    ),
}

FUNCTIONS = {
    "0041_tenant_directory_audit": ("reject_tenant_database_assignment_audit_mutation",),
}

# The 0046 cleanup must remove only these ordinary indexes and preserve both
# validated unique constraints and their valid/ready backing indexes.
REMOVED_INDEXES = {
    "0046_redundant_index_cleanup": (
        "ix_businesses_tenant_id",
        "ix_contact_channel_consents_lookup",
    ),
}

CONSTRAINT_DEFINITIONS = {
    "0043_outreach_provider_outcomes": {
        "ck_outreach_messages_status": "outcome_unknown",
    },
}

DATA_CHECKS = {
    "0030_tenant_db_route": """
        SELECT
          (SELECT COUNT(*) FROM tenant_database_assignments) =
          (SELECT COUNT(*) FROM tenants)
          AND NOT EXISTS (
            SELECT 1 FROM tenants t
            LEFT JOIN tenant_database_assignments a ON a.tenant_id = t.id
            WHERE a.tenant_id IS NULL
          )
    """,
    "0042_tenant_default_business": """
        SELECT NOT EXISTS (
          SELECT 1
          FROM tenants t
          WHERE (
            SELECT COUNT(*) FROM businesses b WHERE b.tenant_id = t.id
          ) = 1
          AND t.default_business_id IS DISTINCT FROM (
            SELECT MIN(b.id) FROM businesses b WHERE b.tenant_id = t.id
          )
        )
    """,
    "0043_outreach_provider_outcomes": """
        SELECT NOT EXISTS (
          SELECT 1 FROM outreach_messages WHERE status = 'sending'
        )
        AND NOT EXISTS (
          SELECT 1 FROM outreach_messages m
          WHERE m.status = 'outcome_unknown'
            AND NOT EXISTS (
              SELECT 1 FROM outreach_delivery_attempts a
              WHERE a.message_id = m.id AND a.outcome = 'outcome_unknown'
            )
        )
    """,
}


def verify_revision_invariants(connection, revision: str) -> None:
    """Raise RuntimeError unless all required objects and data checks pass."""
    if revision not in {
        "0030_tenant_db_route", "0031_voice_number_routes",
        "0032_workspace_identity_magic_links", "0033_business_voice_rate_limits",
        "0034_workspace_staff_mappings", "0035_message_sent_by_staff",
        "0036_nullable_event_log_conversation", "0037_booking_slot_overlap_protection",
        "0038_staff_availability_and_holidays",
        "0039_voice_transcription_consent_and_call_capture",
        "0040_voice_call_booking_turns", "0041_tenant_directory_audit",
        "0042_tenant_default_business", "0043_outreach_provider_outcomes",
        "0044_outreach_delivery_leases", "0045_public_demo_chat",
        "0046_redundant_index_cleanup",
    }:
        raise RuntimeError("no post-migration invariant contract exists for target revision")

    for table in TABLES.get(revision, ()):
        exists = connection.execute(
            text("SELECT to_regclass(:qualified_name) IS NOT NULL"),
            {"qualified_name": "public." + table},
        ).scalar_one()
        if not exists:
            raise RuntimeError("required post-migration table is missing: " + table)

    for table, column, nullable in COLUMNS.get(revision, ()):
        observed = connection.execute(
            text("""
                SELECT is_nullable FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :table
                  AND column_name = :column
            """),
            {"table": table, "column": column},
        ).scalar_one_or_none()
        if observed != nullable:
            raise RuntimeError("post-migration column contract failed: " + table + "." + column)

    for name, expected_type in CONSTRAINTS.get(revision, {}).items():
        row = connection.execute(
            text("""
                SELECT c.contype, c.convalidated,
                       COALESCE(i.indisvalid, true), COALESCE(i.indisready, true),
                       pg_get_constraintdef(c.oid)
                FROM pg_constraint c
                LEFT JOIN pg_index i ON i.indexrelid = c.conindid
                WHERE c.connamespace = 'public'::regnamespace AND c.conname = :name
            """),
            {"name": name},
        ).one_or_none()
        if row is None or row[0] != expected_type or not row[1] or not row[2] or not row[3]:
            raise RuntimeError("required post-migration constraint or backing index is missing or invalid: " + name)
        required_fragment = CONSTRAINT_DEFINITIONS.get(revision, {}).get(name)
        if required_fragment and required_fragment not in row[4]:
            raise RuntimeError("post-migration constraint definition is missing a required clause: " + name)

    for name in INDEXES.get(revision, ()):
        row = connection.execute(
            text("""
                SELECT i.indisvalid, i.indisready
                FROM pg_index i
                JOIN pg_class c ON c.oid = i.indexrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = :name
            """),
            {"name": name},
        ).one_or_none()
        if row is None or not row[0] or not row[1]:
            raise RuntimeError("required post-migration index is missing or invalid: " + name)

    for name in EXTENSIONS.get(revision, ()):
        installed = connection.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = :name)"),
            {"name": name},
        ).scalar_one()
        if not installed:
            raise RuntimeError("required PostgreSQL extension is missing: " + name)

    for table, trigger in TRIGGERS.get(revision, ()):
        installed = connection.execute(
            text("""
                SELECT EXISTS (
                  SELECT 1 FROM pg_trigger t
                  JOIN pg_class c ON c.oid = t.tgrelid
                  JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'public' AND c.relname = :table
                    AND t.tgname = :trigger AND NOT t.tgisinternal
                )
            """),
            {"table": table, "trigger": trigger},
        ).scalar_one()
        if not installed:
            raise RuntimeError("required post-migration trigger is missing: " + trigger)

    for name in FUNCTIONS.get(revision, ()):
        installed = connection.execute(
            text("SELECT to_regproc('public.' || :name) IS NOT NULL"),
            {"name": name},
        ).scalar_one()
        if not installed:
            raise RuntimeError("required post-migration function is missing: " + name)

    for sql in REMOVED_INDEXES.get(revision, ()):
        exists = connection.execute(
            text("""
                SELECT EXISTS (
                  SELECT 1 FROM pg_class c
                  JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'public' AND c.relname = :name
                    AND c.relkind = 'i'
                )
            """),
            {"name": sql},
        ).scalar_one()
        if exists:
            raise RuntimeError("redundant ordinary index remains after 0046: " + sql)

    data_check = DATA_CHECKS.get(revision)
    if data_check is not None and not connection.execute(text(data_check)).scalar_one():
        raise RuntimeError("post-migration data invariant failed for revision " + revision)
