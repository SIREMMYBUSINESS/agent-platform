from scripts.production_migration_executor import main


def test_retired_executor_returns_blocked_without_database_or_alembic_work(capsys):
    assert main() == 1
    output = capsys.readouterr()
    assert "PRODUCTION_MIGRATION=BLOCKED retired one-shot executor" in output.err
