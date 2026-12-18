import os
import stat

from app.runtime_entry import materialize_database_url


def test_materialize_database_url_exports_private_0400_file(monkeypatch, tmp_path):
    secret = "postgresql://user:secret@example.invalid/database"
    monkeypatch.setenv("DATABASE_URL", secret)
    monkeypatch.delenv("DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    materialize_database_url()

    path = os.environ["DATABASE_URL_FILE"]
    metadata = os.stat(path)
    assert stat.S_IMODE(metadata.st_mode) == 0o400
    assert open(path, encoding="utf-8").read() == secret
    assert "DATABASE_URL" not in os.environ


def test_existing_database_url_file_is_not_overwritten(monkeypatch, tmp_path):
    original = tmp_path / "existing.secret"
    original.write_text("postgresql://existing", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://ignored")
    monkeypatch.setenv("DATABASE_URL_FILE", str(original))
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    materialize_database_url()

    assert os.environ["DATABASE_URL_FILE"] == str(original)
    assert original.read_text(encoding="utf-8") == "postgresql://existing"
    assert "DATABASE_URL" not in os.environ
