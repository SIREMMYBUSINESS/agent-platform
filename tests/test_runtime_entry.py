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
    certificate = b"""-----BEGIN CERTIFICATE-----
MIIDIzCCAgugAwIBAgIUDfyK91EBJz0MFOS1aiGxOO70+FswDQYJKoZIhvcNAQEL
BQAwITEfMB0GA1UEAwwWQWdlbnQgUGxhdGZvcm0gVGVzdCBDQTAeFw0yNjEyMjky
MzA2MzNaFw0zNjEyMjYyMzA2MzNaMCExHzAdBgNVBAMMFkFnZW50IFBsYXRmb3Jt
IFRlc3QgQ0EwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQDX5U88p6u7
REgOjP0UjjUmReSR2/sHFIl5T7dVbj865eQDwz9nx2HOARjZBSpk0SKjgWSGhEJC
bht0UZMGlaVmAL6UEa3kx1RG2ARoasQrQA+pI52EPgs4o8TiW6kHCz5loywd1hpn
+3QUtDiFsj8JKKY5i74aoHOEVaVNE0YEeUeXs0WQgvLatm5YSjxSeoP2Kz1GIXz1
+P5vzpH1s1mvE0IJ15Ln9f8zj62Cugu6g+tp1BqwwCj3GU2FHAs47iv7M9XU9Ucl
JgQNWgh6xmx/ZlHoSwxst58ZpdalSEi8GLSltpQn/4RNkmS8/jX1OCaU57/6aB0I
yrv/SMP4KpmfAgMBAAGjUzBRMB0GA1UdDgQWBBQ8nQGmr+hEayeBArS6DeCavvFe
TjAfBgNVHSMEGDAWgBQ8nQGmr+hEayeBArS6DeCavvFeTjAPBgNVHRMBAf8EBTAD
AQH/MA0GCSqGSIb3DQEBCwUAA4IBAQB6vajePvftYU+a44Firv7C+b8w5aBUMVBx
OLKmxnmy6QUFdJ19rdT210dUvmlnvGHHM+DqRR1w2BrQK7CRD8/7RGNU27iERD9K
HLYkCAZ/yImjacpLCl8oKU4guDtpxD/k+bdCyn8l3/RM/IFWhbLGJyEaGHNG4vRD
sBAqvgeoR9mSx7et52bpa/h6IwgT8zuwlyTAGBSurrgFLmE7XkNJTFmlRQy46CBe
/25lmRiW+dWRabNiQWYxUFbyaBJRdI0jtPkb/s1yE1Hobd1I18b+LRzm5KIgrMd2
yAL/0hIvr7Z/6g2omT0VlIrDwTFDNXssbxp/bkK9FgMn0P8S/D0u
-----END CERTIFICATE-----
"""
    monkeypatch.setenv(
        "DATABASE_SSL_ROOT_CERT_B64",
        base64.b64encode(certificate).decode("ascii") + "\n",
    )
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    materialize_database_ssl_root_cert()

    certificate_path = Path(os.environ["PGSSLROOTCERT"])
    assert certificate_path.read_bytes() == certificate
    assert certificate_path.stat().st_mode & 0o777 == 0o400
    assert "DATABASE_SSL_ROOT_CERT_B64" not in os.environ


def test_rejects_invalid_database_ca(monkeypatch):
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT_B64", "not-a-certificate")

    with pytest.raises(RuntimeError, match="DATABASE_SSL_ROOT_CERT_B64 is invalid"):
        materialize_database_ssl_root_cert()


def test_rejects_malformed_database_ca_pem(monkeypatch):
    malformed_pem = (
        b"-----BEGIN CERTIFICATE-----\nnot base64!\n"
        b"-----END CERTIFICATE-----\n"
    )
    monkeypatch.setenv(
        "DATABASE_SSL_ROOT_CERT_B64",
        base64.b64encode(malformed_pem).decode("ascii"),
    )

    with pytest.raises(RuntimeError, match="DATABASE_SSL_ROOT_CERT_B64 is invalid"):
        materialize_database_ssl_root_cert()


def test_missing_database_ca_is_rejected_when_required(monkeypatch):
    monkeypatch.delenv("DATABASE_SSL_ROOT_CERT_B64", raising=False)

    with pytest.raises(RuntimeError, match="DATABASE_SSL_ROOT_CERT_B64 is required"):
        materialize_database_ssl_root_cert(required=True)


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



def test_preflight_hardens_effective_database_url_file(monkeypatch, tmp_path):
    from app.runtime_entry import require_verified_database_tls

    original_path = tmp_path / "railway-database-url"
    original_url = (
        "postgresql://user:secret@postgres.railway.internal/railway"
        "?sslmode=require&application_name=preflight"
    )
    original_path.write_text(original_url, encoding="utf-8")
    original_path.chmod(0o400)
    monkeypatch.setenv("DATABASE_URL_FILE", str(original_path))
    # The settings loader gives DATABASE_URL_FILE precedence over DATABASE_URL.
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://ignored:ignored@wrong-host/ignored?sslmode=disable",
    )
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    require_verified_database_tls()

    hardened_path = Path(os.environ["DATABASE_URL_FILE"])
    hardened_url = hardened_path.read_text(encoding="utf-8")
    parsed = urlsplit(hardened_url)
    query = parse_qs(parsed.query)
    assert parsed.hostname == "postgres.railway.internal"
    assert parsed.username == "user"
    assert parsed.password == "secret"
    assert parsed.path == "/railway"
    assert query["sslmode"] == ["verify-full"]
    assert query["application_name"] == ["preflight"]
    assert hardened_path != original_path
    assert original_path.read_text(encoding="utf-8") == original_url
    assert hardened_path.stat().st_mode & 0o777 == 0o400
    assert "DATABASE_URL" not in os.environ


def test_preflight_rejects_symlinked_database_url_file(monkeypatch, tmp_path):
    from app.runtime_entry import require_verified_database_tls

    target = tmp_path / "target"
    target.write_text(
        "postgresql://user:secret@postgres.railway.internal/railway",
        encoding="utf-8",
    )
    target.chmod(0o400)
    link = tmp_path / "database-url-link"
    link.symlink_to(target)
    monkeypatch.setenv("DATABASE_URL_FILE", str(link))

    with pytest.raises(RuntimeError, match="DATABASE_URL_FILE could not be read"):
        require_verified_database_tls()


def test_preflight_rejects_empty_database_url_file(monkeypatch, tmp_path):
    from app.runtime_entry import require_verified_database_tls

    secret_file = tmp_path / "empty-url"
    secret_file.write_text("", encoding="utf-8")
    secret_file.chmod(0o400)
    monkeypatch.setenv("DATABASE_URL_FILE", str(secret_file))

    with pytest.raises(RuntimeError, match="DATABASE_URL_FILE is empty"):
        require_verified_database_tls()
