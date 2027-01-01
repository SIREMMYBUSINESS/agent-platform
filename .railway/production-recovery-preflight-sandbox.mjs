import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const fail = (message) => {
  console.error("PRODUCTION_RECOVERY_SANDBOX=FAIL: " + message);
  process.exitCode = 1;
};

let sandbox;
let failure;

try {
  assertWorkspaceTokenEnvironment();

  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 5,
    env: {
      DATABASE_URL: "$" + "{{Postgres.DATABASE_URL}}",
      DATABASE_SSL_ROOT_CERT_B64: "$" + "{{agent-platform.DATABASE_SSL_ROOT_CERT_B64}}",
      EXPECTED_WORKER_ID: "$" + "{{agent-platform-worker.RAILWAY_SERVICE_ID}}",
      EXPECTED_DATABASE_REGION_ID: "$" + "{{agent-platform-worker.DATABASE_REGION_ID}}",
      WORKER_HEARTBEAT_MAX_AGE_SECONDS: "45",
      QUEUE_STALE_RUNNING_SECONDS: "120",
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUNBUFFERED: "1",
    },
  });

  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }

  console.log("Private Railway Sandbox created for read-only recovery inventory.");

  const archive = execFileSync(
    "git",
    ["archive", "--format=tar", "HEAD", "scripts/production_recovery_preflight.py"],
    { maxBuffer: 8 * 1024 * 1024 },
  );

  const transfer = sandbox.exec(
    "mkdir -p /app && python -c 'import sys,tarfile; tarfile.open(fileobj=sys.stdin.buffer, mode=\"r|\").extractall(path=\"/app\", filter=\"data\")'",
    { cwd: "/tmp", stdin: true, timeoutSec: 60, maxOutputBytes: 16384 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer the reviewed read-only checker into the Sandbox.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir 'psycopg[binary]==3.3.9'",
    { cwd: "/app", timeoutSec: 180, maxOutputBytes: 32768 },
  );
  if (install.stdout) process.stdout.write(install.stdout);
  if (install.stderr) process.stderr.write(install.stderr);
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing the pinned PostgreSQL driver failed in the Sandbox.");
  }

  const check = await sandbox.exec(
    "python /app/scripts/production_recovery_preflight.py",
    { cwd: "/app", timeoutSec: 90, maxOutputBytes: 65536 },
  );
  if (check.stdout) process.stdout.write(check.stdout);
  if (check.stderr) process.stderr.write(check.stderr);

  const validReport =
    check.exitCode === 0 &&
    !check.timedOut &&
    check.stdout.includes('"read_only": true') &&
    /^PRODUCTION_RECOVERY_PREFLIGHT=(BLOCKED_SCHEMA|WORKER_UNHEALTHY|REVIEW_REQUIRED|WORK_PENDING|HEALTHY_NO_AMBIGUOUS_WORK)$/m.test(check.stdout);

  if (!validReport) {
    throw new Error("The Sandbox did not return a valid, verified READ ONLY recovery report.");
  }

  console.log("PRODUCTION_RECOVERY_SANDBOX=PASS");
} catch (error) {
  failure = error instanceof Error ? error.message : "Unknown Sandbox preflight failure.";
  fail(failure);
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("Ephemeral Railway Sandbox destroyed.");
    } catch {
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before retrying.");
    }
  }
}

if (failure) process.exitCode = 1;
