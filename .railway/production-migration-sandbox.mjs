import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { Sandbox } from "railway";

const fail = (message) => {
  console.error(`PRODUCTION_MIGRATION_SANDBOX=FAIL: ${message}`);
  process.exitCode = 1;
};

const requiredTrue = [
  "AUTHORIZE_PRODUCTION_MIGRATION",
  "CONFIRM_APP_WORKER_QUIESCED",
  "ACCEPT_EXISTING_BACKUP_GAP",
];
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
      DATABASE_SSL_ROOT_CERT_B64:
        "${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      WORKSPACE_SESSION_DIGEST_KEY:
        "${{agent-platform.WORKSPACE_SESSION_DIGEST_KEY}}",
      ENVIRONMENT: "production",
      DEPLOYMENT_REGION_ID: "eu-west-1",
      DATABASE_REGION_ID: "eu-west-1",
      TENANT_REGION_ROUTING_ENABLED: "false",
      PRODUCTION_MIGRATION_AUTHORIZED: "true",
      PRODUCTION_APP_WORKER_QUIESCED: "true",
      PRODUCTION_BACKUP_GAP_ACCEPTED: "true",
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
    "python scripts/production_migration_executor.py",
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
