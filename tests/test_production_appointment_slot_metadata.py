from scripts.production_appointment_slot_metadata import collect


class FakeCursor:
    def __init__(self):
        self.responses = [
            ("railway", "postgres", "public", "18.1"),
            [("0029_single_worker_heartbeat",)],
            [(1200, 300, 890, 10)],
            [(409600, 819200, 1228800)],
            [("ix_appointment_slots_tenant_id", 262144)],
        ]
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append(sql)

    def fetchone(self):
        return self.responses.pop(0)[0]

    def fetchall(self):
        return self.responses.pop(0)


def test_metadata_is_aggregate_only_and_reports_sizes():
    cursor = FakeCursor()
    report = collect(cursor)

    assert report["postgresql_server_version"] == "18.1"
    assert report["appointment_slots"]["row_count"] == 1200
    assert report["appointment_slots"]["occupied_reserved_or_booked_count"] == 300
    assert report["appointment_slots"]["available_count"] == 890
    assert report["appointment_slots"]["unsupported_status_count"] == 10
    assert report["appointment_slots"]["table_size_bytes"] == 409600
    assert report["appointment_slots"]["indexes_size_bytes"] == 819200
    assert report["appointment_slots"]["total_relation_size_bytes"] == 1228800
    assert report["appointment_slots"]["indexes"] == [
        {"name": "ix_appointment_slots_tenant_id", "size_bytes": 262144}
    ]
    assert cursor.statements[0] == "SET TRANSACTION READ ONLY"
    assert report["read_only"] is True
    assert report["row_level_data_exported"] is False


def test_wrong_database_identity_fails_closed():
    cursor = FakeCursor()
    cursor.responses[0] = ("not-production", "postgres", "public", "18.1")
    try:
        collect(cursor)
    except RuntimeError as exc:
        assert "database identity" in str(exc)
    else:
        raise AssertionError("unexpected database identity must fail closed")


def test_wrong_revision_fails_closed():
    cursor = FakeCursor()
    cursor.responses[1] = [("0037_booking_slot_overlap_protection",)]
    try:
        collect(cursor)
    except RuntimeError as exc:
        assert "Alembic revision" in str(exc)
    else:
        raise AssertionError("unexpected Alembic revision must fail closed")
