import base64
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.runtime_entry import (
    materialize_database_ssl_root_cert,
    require_verified_database_tls,
)


def test_materialize_database_ca_for_libpq(monkeypatch, tmp_path):
    certificate = b"-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----\n"
    monkeypatch.setenv(
        "DATABASE_SSL_ROOT_CERT_B64",
        base64.b64encode(certificate).decode("ascii") + "\n",
    )
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    materialize_database_ssl_root_cert()

    certificate_path = Path(os.environ["PGSSLROOTCERT"])
    assert certificate_path.read_bytes() == certificate
    assert "DATABASE_SSL_ROOT_CERT_B64" not in os.environ


def test_rejects_invalid_database_ca(monkeypatch):
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT_B64", "not-a-certificate")

    with pytest.raises(RuntimeError, match="DATABASE_SSL_ROOT_CERT_B64 is invalid"):
        materialize_database_ssl_root_cert()


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:secret@postgres.railway.internal/railway",
        "postgresql://user:secret@postgres.railway.internal/railway?application_name=preflight",
        "postgresql://user:secret@postgres.railway.internal/railway?sslmode=require&connect_timeout=10",
        "postgresql://user:secret@postgres.railway.internal/railway?sslmode=disable&sslmode=require",
    ],
)
def test_preflight_enforces_verify_full_without_changing_host(monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", url)

    require_verified_database_tls()

    result = urlsplit(os.environ["DATABASE_URL"])
    original = urlsplit(url)
    query = parse_qs(result.query)
    assert result.hostname == original.hostname
    assert result.username == original.username
    assert result.password == original.password
    assert result.path == original.path
    assert query["sslmode"] == ["verify-full"]
    assert query.get("connect_timeout") == parse_qs(original.query).get("connect_timeout")


def test_preflight_tls_enforcement_leaves_missing_url_for_config_validation(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    require_verified_database_tls()

    assert "DATABASE_URL" not in os.environ
