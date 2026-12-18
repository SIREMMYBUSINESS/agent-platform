import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { Sandbox } from "railway";

const fail = (message) => {
  console.error(`PRODUCTION_MIGRATION_SANDBOX=FAIL: ${message}`);
  process.exitCode = 1;
};

const requiredTrue = ["AUTHORIZE_PRODUCTION_MIGRATION"];
for (const key of requiredTrue) {
  if (process.env[key] !== "true") {
    fail(`Required workflow gate ${key} was not true.`);
    process.exit(1);
  }
}
if (!/^[0-9a-f]{40}$/.test(process.env.RELEASE_COMMIT || "")) {
  fail("RELEASE_COMMIT must be a full lowercase 40-character SHA.");
  process.exit(1);
}
if (!process.env.PRODUCTION_WORKER_SERVICE_ID) {
  fail("PRODUCTION_WORKER_SERVICE_ID is required.");
  process.exit(1);
}
if (!/^https:\/\/[^/]+\/health$/.test(process.env.PRODUCTION_API_HEALTH_URL || "")) {
  fail("PRODUCTION_API_HEALTH_URL must be a configured HTTPS /health URL.");
  process.exit(1);
}

let sandbox;
let failed = false;

try {
  // Secrets are resolved by Railway inside the Sandbox. They are never
  // exported to the GitHub runner or printed in workflow logs.
  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 10,
    env: {
      DATABASE_URL: "${{Postgres.DATABASE_URL}}",
      DATABASE_URL_FILE: "/run/secrets/database-url",
      PRODUCTION_WORKER_SERVICE_ID: process.env.PRODUCTION_WORKER_SERVICE_ID,
      PRODUCTION_API_HEALTH_URL: process.env.PRODUCTION_API_HEALTH_URL,
      DATABASE_SSL_ROOT_CERT_B64:
        "${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      WORKSPACE_SESSION_DIGEST_KEY:
        "${{agent-platform.WORKSPACE_SESSION_DIGEST_KEY}}",
      ENVIRONMENT: "production",
      DEPLOYMENT_REGION_ID: "eu-west-1",
      DATABASE_REGION_ID: "eu-west-1",
      TENANT_REGION_ROUTING_ENABLED: "false",
      PRODUCTION_MIGRATION_AUTHORIZED: process.env.AUTHORIZE_PRODUCTION_MIGRATION,
      PRODUCTION_RELEASE_COMMIT: process.env.RELEASE_COMMIT,
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUNBUFFERED: "1",
    },
  });

  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }
  console.log("Private Railway Sandbox created for one-shot migration.");

  // Application code and migrations come from the exact deployed release SHA.
  const archive = execFileSync(
    "git",
    [
      "-C", "../release-source",
      "archive", "--format=tar", "HEAD",
      "pyproject.toml", "app", "migrations", "scripts", "alembic.ini",
    ],
    { maxBuffer: 64 * 1024 * 1024 },
  );

  const transfer = sandbox.exec(
    "mkdir -p /app && python -c 'import sys,tarfile; tarfile.open(fileobj=sys.stdin.buffer, mode=\"r|\").extractall(\"/app\", filter=\"data\")'",
    { cwd: "/tmp", stdin: true, timeoutSec: 60, maxOutputBytes: 16384 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer exact production release source.");
  }

  // The executor itself is the reviewed workflow-tooling change in this PR,
  // intentionally kept separate from the deployed application commit.
  const executor = readFileSync("scripts/production_migration_executor.py");
  const executorTransfer = sandbox.exec(
    "mkdir -p /app/scripts && cat > /app/scripts/production_migration_executor.py",
    { cwd: "/tmp", stdin: true, timeoutSec: 30, maxOutputBytes: 8192 },
  );
  await executorTransfer.stdin.write(executor);
  await executorTransfer.stdin.end();
  const executorResult = await executorTransfer;
  if (executorResult.exitCode !== 0 || executorResult.timedOut) {
    throw new Error("Could not transfer the reviewed one-shot executor.");
  }

  const checker = readFileSync("scripts/verify_outreach_quiescence.py");
  const checkerTransfer = sandbox.exec(
    "mkdir -p /app/scripts && cat > /app/scripts/verify_outreach_quiescence.py",
    { cwd: "/tmp", stdin: true, timeoutSec: 30, maxOutputBytes: 8192 },
  );
  await checkerTransfer.stdin.write(checker);
  await checkerTransfer.stdin.end();
  const checkerTransferResult = await checkerTransfer;
  if (checkerTransferResult.exitCode !== 0 || checkerTransferResult.timedOut) {
    throw new Error("Could not transfer the reviewed read-only quiescence checker.");
  }

  const secretSetup = await sandbox.exec(
    "python -c 'import os,pathlib; p=pathlib.Path(\"/run/secrets/database-url\"); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(os.environ[\"DATABASE_URL\"]); p.chmod(0o400)'",
    { cwd: "/tmp", timeoutSec: 30, maxOutputBytes: 8192 },
  );
  if (secretSetup.exitCode !== 0 || secretSetup.timedOut) {
    throw new Error("Could not prepare the private database URL file.");
  }

  const installCheckerDependency = await sandbox.exec(
    "python -m pip install --no-cache-dir 'psycopg[binary]'",
    { cwd: "/tmp", timeoutSec: 300, maxOutputBytes: 32768 },
  );
  if (installCheckerDependency.exitCode !== 0 || installCheckerDependency.timedOut) {
    throw new Error("Could not install the read-only checker database driver.");
  }

  const quiescence = await sandbox.exec(
    "python scripts/verify_outreach_quiescence.py --worker-id \"$PRODUCTION_WORKER_SERVICE_ID\" --api-health-url \"$PRODUCTION_API_HEALTH_URL\"",
    { cwd: "/app", timeoutSec: 120, maxOutputBytes: 65536 },
  );
  if (quiescence.stdout) process.stdout.write(quiescence.stdout);
  if (quiescence.stderr) process.stderr.write(quiescence.stderr);
  if (
    quiescence.exitCode !== 0 ||
    quiescence.timedOut ||
    !quiescence.stdout.includes("OUTREACH_QUIESCENCE=PASS")
  ) {
    throw new Error("Read-only outreach quiescence checker did not pass; migration is blocked.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir .",
    { cwd: "/app", timeoutSec: 900, maxOutputBytes: 65536 },
  );
  if (install.stdout) process.stdout.write(install.stdout);
  if (install.stderr) process.stderr.write(install.stderr);
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing exact release dependencies failed.");
  }

  const migration = await sandbox.exec(
    "OUTREACH_QUIESCENCE_VERIFIED=true python scripts/production_migration_executor.py",
    { cwd: "/app", timeoutSec: 1200, maxOutputBytes: 131072 },
  );
  if (migration.stdout) process.stdout.write(migration.stdout);
  if (migration.stderr) process.stderr.write(migration.stderr);
  if (
    migration.exitCode !== 0 ||
    migration.timedOut ||
    !migration.stdout.includes("PRODUCTION_MIGRATION=PASS")
  ) {
    throw new Error(
      "Executor did not return PRODUCTION_MIGRATION=PASS. Do not retry; inspect database revision and migration logs first.",
    );
  }
  console.log("PRODUCTION_MIGRATION_SANDBOX=PASS");
} catch (error) {
  failed = true;
  fail(error instanceof Error ? error.message : "Unknown Sandbox migration failure.");
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("Railway Sandbox destroyed.");
    } catch {
      failed = true;
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before any retry.");
    }
  }
}

if (failed) process.exitCode = 1;
