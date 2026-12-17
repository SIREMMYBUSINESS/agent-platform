from pathlib import Path


def test_required_tables_query_escapes_postgres_format_tokens_for_psycopg():
    source = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "production_migration_preflight.py"
    ).read_text(encoding="utf-8")

    assert "format('%%I.%%I', %s::text, t.name)" in source
    assert "format('%I.%I', %s, t.name)" not in source
