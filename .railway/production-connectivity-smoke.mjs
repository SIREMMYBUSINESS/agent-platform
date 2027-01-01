import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const PYTHON_SMOKE = String.raw`import base64
import binascii
import os
import tempfile
from pathlib import Path

import psycopg

cert_path = None
connection = None
try:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    encoded = os.environ.get("DATABASE_SSL_ROOT_CERT_B64", "").strip()
    if not database_url or not encoded:
        raise RuntimeError("required connection configuration is missing")
    if database_url.startswith("postgresql+psycopg://"):
        database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        cert = base64.b64decode(encoded, validate=True)
        if b"-----BEGIN CERTIFICATE-----" not in cert:
            raise ValueError()
    except (ValueError, binascii.Error):
        raise RuntimeError("production CA certificate is invalid") from None

    fd, cert_path = tempfile.mkstemp(prefix="connectivity-smoke-", suffix=".crt")
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "wb") as target:
        target.write(cert)
    os.chmod(cert_path, 0o400)

    connection = psycopg.connect(
        database_url,
        sslmode="verify-full",
        sslrootcert=cert_path,
        connect_timeout=10,
        application_name="production-private-connectivity-smoke",
    )
    if not connection.info.ssl_in_use:
        raise RuntimeError("TLS is not active")
    print("TLS_VERIFY_FULL=PASS", flush=True)

    connection.execute("SET TRANSACTION READ ONLY")
    read_only = connection.execute("SHOW transaction_read_only").fetchone()[0]
    if read_only != "on":
        raise RuntimeError("PostgreSQL did not confirm a read-only transaction")
    print("READ_ONLY=PASS", flush=True)

    result = connection.execute("SELECT 1").fetchone()
    if result != (1,):
        raise RuntimeError("SELECT 1 returned an unexpected result")
    print("SELECT_1=PASS", flush=True)

    connection.rollback()
    print("ROLLBACK=PASS", flush=True)
    print("PRODUCTION_CONNECTIVITY_SMOKE=PASS", flush=True)
except Exception as exc:
    print("PRODUCTION_CONNECTIVITY_SMOKE=FAIL", flush=True)
    print("ERROR_TYPE=" + type(exc).__name__, flush=True)
    raise SystemExit(1)
finally:
    if connection is not None:
        try:
            if not connection.closed:
                connection.rollback()
                connection.close()
        except Exception:
            pass
    if cert_path:
        Path(cert_path).unlink(missing_ok=True)
`;

const fail = (message) => {
  console.error("PRODUCTION_CONNECTIVITY_SMOKE=FAIL: " + message);
  process.exitCode = 1;
};

let sandbox;
let failed = false;

try {
  assertWorkspaceTokenEnvironment();

  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 5,
    env: {
      DATABASE_URL: "$" + "{{Postgres.DATABASE_URL}}",
      DATABASE_SSL_ROOT_CERT_B64: "$" + "{{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUNBUFFERED: "1",
    },
  });

  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }
  console.log("SANDBOX_PRIVATE_ISOLATION=PASS");

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir 'psycopg[binary]==3.3.9'",
    { cwd: "/tmp", timeoutSec: 180, maxOutputBytes: 32768 },
  );
  if (install.stdout) process.stdout.write(install.stdout);
  if (install.stderr) process.stderr.write(install.stderr);
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing the pinned PostgreSQL driver failed.");
  }

  const transfer = sandbox.exec(
    "python -c 'import sys; open("/tmp/connectivity_smoke.py", "w", encoding="utf-8").write(sys.stdin.read())'",
    { cwd: "/tmp", stdin: true, timeoutSec: 30, maxOutputBytes: 8192 },
  );
  await transfer.stdin.write(PYTHON_SMOKE);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer the bounded connectivity check into the Sandbox.");
  }

  const check = await sandbox.exec(
    "python /tmp/connectivity_smoke.py",
    { cwd: "/tmp", timeoutSec: 60, maxOutputBytes: 16384 },
  );
  if (check.stdout) process.stdout.write(check.stdout);
  if (check.stderr) process.stderr.write(check.stderr);
  const valid =
    check.exitCode === 0 &&
    !check.timedOut &&
    check.stdout.includes("TLS_VERIFY_FULL=PASS") &&
    check.stdout.includes("READ_ONLY=PASS") &&
    check.stdout.includes("SELECT_1=PASS") &&
    check.stdout.includes("ROLLBACK=PASS") &&
    check.stdout.includes("PRODUCTION_CONNECTIVITY_SMOKE=PASS");
  if (!valid) throw new Error("TLS/read-only SELECT 1 smoke test did not pass.");
} catch (error) {
  failed = true;
  fail(error instanceof Error ? error.message : "Unknown connectivity smoke-test failure.");
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      await sandbox.refresh();
      if (sandbox.status !== "DESTROYED") {
        failed = true;
        fail("Sandbox destroy was requested but Railway did not report DESTROYED.");
      } else {
        console.log("SANDBOX_DESTROYED=PASS");
      }
    } catch {
      failed = true;
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before retrying.");
    }
  }
}

if (failed) process.exitCode = 1;
else console.log("PRODUCTION_CONNECTIVITY_SMOKE=PASS");
