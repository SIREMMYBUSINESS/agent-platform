"""Verify private DNS, TCP, and PostgreSQL TLS against a disposable test DB.

This probe must never be configured with production credentials.
"""
from __future__ import annotations

import base64
import ipaddress
import os
import socket
import sys
import tempfile
from urllib.parse import urlsplit

import psycopg


def main() -> int:
    dsn = os.environ.get("PRIVATE_TEST_DATABASE_URL", "").strip()
    ca_b64 = os.environ.get("PRIVATE_TEST_DATABASE_SSL_ROOT_CERT_B64", "").strip()
    if not dsn or not ca_b64:
        print("PRIVATE_NETWORK_PROBE=BLOCKED: test DSN and test CA are required", file=sys.stderr)
        return 2

    parsed = urlsplit(dsn.replace("postgresql+psycopg://", "postgresql://", 1))
    host = parsed.hostname
    port = parsed.port or 5432
    if parsed.scheme not in {"postgres", "postgresql"} or not host or not host.lower().endswith(".railway.internal"):
        print("PRIVATE_NETWORK_PROBE=BLOCKED: expected a Railway private test hostname", file=sys.stderr)
        return 2

    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = sorted({item[4][0] for item in answers})
        if not addresses:
            raise RuntimeError("DNS returned no addresses")
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if ip.is_global or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise RuntimeError("DNS returned an address outside the permitted private ranges")
        print(f"PRIVATE_NETWORK_DNS=PASS host={host} addresses={','.join(addresses)}")

        tcp_ok = False
        for address in addresses:
            with socket.create_connection((address, port), timeout=5):
                tcp_ok = True
                break
        if not tcp_ok:
            raise RuntimeError("TCP connection failed")
        print("PRIVATE_NETWORK_TCP=PASS")

        ca_bytes = base64.b64decode(ca_b64, validate=True)
        if b"-----BEGIN CERTIFICATE-----" not in ca_bytes:
            raise RuntimeError("test CA is not PEM encoded")
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".pem") as ca_file:
            ca_file.write(ca_bytes)
            ca_file.flush()
            with psycopg.connect(
                dsn,
                sslmode="verify-full",
                sslrootcert=ca_file.name,
                connect_timeout=5,
                autocommit=True,
            ) as conn:
                row = conn.execute("SELECT 1").fetchone()
                if row != (1,):
                    raise RuntimeError("test query returned an unexpected result")
        print("PRIVATE_NETWORK_POSTGRES_TLS_VERIFY_FULL=PASS")
        print("PRIVATE_NETWORK_SELECT_1=PASS")
        return 0
    except Exception as exc:
        # Do not print driver exceptions: they may include connection details.
        print(f"PRIVATE_NETWORK_PROBE=FAIL: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
