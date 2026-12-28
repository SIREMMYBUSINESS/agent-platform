import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

let sandbox;
let failed = false;

try {
  assertWorkspaceTokenEnvironment();
  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 10,
    env: {
      DATABASE_URL: "${{Postgres.DATABASE_URL}}",
      DATABASE_SSL_ROOT_CERT_B64: "${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      WORKSPACE_SESSION_DIGEST_KEY: "${{agent-platform.WORKSPACE_SESSION_DIGEST_KEY}}",
      ENVIRONMENT: "production",
      DEPLOYMENT_REGION_ID: "eu-west-1",
      DATABASE_REGION_ID: "eu-west-1",
      TENANT_REGION_ROUTING_ENABLED: "false",
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUNBUFFERED: "1",
    },
  });
  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }

  const archive = execFileSync("git", [
    "archive", "--format=tar", "HEAD",
    "pyproject.toml", "app", "migrations", "scripts", "alembic.ini",
  ], { maxBuffer: 64 * 1024 * 1024 });
  const transfer = sandbox.exec(
    "mkdir -p /app && python -c 'import pathlib,sys,tarfile; pathlib.Path(\"/app\").mkdir(exist_ok=True); tarfile.open(fileobj=sys.stdin.buffer, mode=\"r|\").extractall(\"/app\")'",
    { cwd: "/tmp", stdin: true, timeoutSec: 60, maxOutputBytes: 16384 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferred = await transfer;
  if (transferred.exitCode !== 0 || transferred.timedOut) {
    throw new Error("Could not transfer reviewed diagnostic source.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir .",
    { cwd: "/app", timeoutSec: 600, maxOutputBytes: 65536 },
  );
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing diagnostic dependencies failed.");
  }

  const result = await sandbox.exec(
    "python -m scripts.production_appointment_slot_metadata",
    { cwd: "/app", timeoutSec: 180, maxOutputBytes: 32768 },
  );
  if (result.stdout) process.stdout.write(result.stdout);
  if (result.stderr) process.stderr.write(result.stderr);
  if (
    result.exitCode !== 0 ||
    result.timedOut ||
    !result.stdout.includes("PRODUCTION_APPOINTMENT_SLOT_METADATA=PASS")
  ) {
    throw new Error("Aggregate-only appointment metadata diagnostic failed.");
  }
  console.log("PRODUCTION_APPOINTMENT_METADATA_SANDBOX=PASS");
} catch (error) {
  failed = true;
  console.error(
    "PRODUCTION_APPOINTMENT_METADATA_SANDBOX=FAIL: " +
    (error instanceof Error ? error.message : "Unknown diagnostic failure."),
  );
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("Private Railway Sandbox destroyed.");
    } catch {
      failed = true;
      console.error("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes.");
    }
  }
}
if (failed) process.exitCode = 1;
