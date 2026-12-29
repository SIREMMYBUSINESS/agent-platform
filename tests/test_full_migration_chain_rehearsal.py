from scripts.benchmark_full_migration_chain import START, TARGETS, _dsn


def test_rehearsal_targets_exact_linear_chain():
    assert START == "0029_single_worker_heartbeat"
    assert TARGETS[0] == "0030_tenant_db_route"
    assert TARGETS[-1] == "0046_redundant_index_cleanup"
    assert len(TARGETS) == 17


def test_rehearsal_rejects_non_local_database(monkeypatch):
    monkeypatch.setenv(
        "POSTGRES_TEST_DATABASE_URL",
        "postgresql://user:secret@production.example.com/database",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        _dsn()
    except RuntimeError as exc:
        assert "local disposable" in str(exc)
    else:
        raise AssertionError("non-local database endpoint was accepted")


def test_rehearsal_requires_database_url(monkeypatch):
    monkeypatch.delenv("POSTGRES_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        _dsn()
    except RuntimeError as exc:
        assert "POSTGRES_TEST_DATABASE_URL" in str(exc)
    else:
        raise AssertionError("missing database URL was accepted")
