import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const fail = (message) => {
  console.error("PRODUCTION_BACKUP_RESTORE_REHEARSAL=FAIL: " + message);
  process.exitCode = 1;
};

let sandbox;
let failed = false;

try {
  assertWorkspaceTokenEnvironment();

  sandbox = await Sandbox.create({
    image: "postgres:18.7-bookworm",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 10,
    env: {
      // Railway's read-only credential action publishes READONLY_DATABASE_URL.
      // Map that exact generated variable to the script's explicit contract.
      // Never substitute Postgres.DATABASE_URL or an application writer URL.
      PRODUCTION_READONLY_DATABASE_URL:
        "${{Postgres.READONLY_DATABASE_URL}}",
      DATABASE_SSL_ROOT_CERT_B64:
        "${{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      EXPECTED_ALEMBIC_REVISION:
        process.env.EXPECTED_ALEMBIC_REVISION ?? "",
      PGCONNECT_TIMEOUT: "10",
      PGAPPNAME: "agent-platform-backup-restore-rehearsal",
    },
  });

  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }
  console.log("SANDBOX_PRIVATE_ISOLATION=PASS");
  console.log("SANDBOX_ID=" + sandbox.id);

  const archive = execFileSync(
    "git",
    ["archive", "--format=tar", "HEAD", ".railway/production-backup-restore-rehearsal.sh"],
    { maxBuffer: 8 * 1024 * 1024 },
  );

  const transfer = sandbox.exec(
    "mkdir -p /work && tar -xf - -C /work",
    { cwd: "/tmp", stdin: true, timeoutSec: 30, maxOutputBytes: 8192 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer the reviewed rehearsal script into the private Sandbox.");
  }

  const result = await sandbox.exec(
    "bash /work/.railway/production-backup-restore-rehearsal.sh",
    { cwd: "/work", timeoutSec: 6600, maxOutputBytes: 32768 },
  );
  if (result.stdout) process.stdout.write(result.stdout);
  if (result.stderr) process.stderr.write(result.stderr);

  if (
    result.exitCode !== 0 ||
    result.timedOut ||
    !result.stdout.includes("PRODUCTION_BACKUP_RESTORE_REHEARSAL=PASS")
  ) {
    throw new Error("The dump/restore script did not return its exact verified PASS marker.");
  }
  console.log("PRODUCTION_BACKUP_RESTORE_REHEARSAL=PASS");
} catch (error) {
  failed = true;
  fail(error instanceof Error ? error.name : "UnknownError");
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("RAILWAY_SANDBOX_DESTROYED=PASS");
    } catch {
      failed = true;
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before another run.");
    }
  }
}

if (failed) process.exitCode = 1;
