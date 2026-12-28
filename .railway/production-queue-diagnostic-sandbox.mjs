import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const fail = (message) => {
  console.error(`PRODUCTION_QUEUE_SANDBOX=FAIL: ${message}`);
  process.exitCode = 1;
};

let sandbox;
let failure;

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

  const archive = execFileSync(
    "git",
    [
      "archive", "--format=tar", "HEAD",
      "pyproject.toml", "app", "migrations", "scripts", "alembic.ini",
    ],
    { maxBuffer: 64 * 1024 * 1024 },
  );

  const transfer = sandbox.exec(
    "mkdir -p /app && python -c 'import pathlib,sys,tarfile; pathlib.Path(\"/app\").mkdir(exist_ok=True); tarfile.open(fileobj=sys.stdin.buffer, mode=\"r|\").extractall(\"/app\")'",
    { cwd: "/tmp", stdin: true, timeoutSec: 60, maxOutputBytes: 16384 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer the reviewed diagnostic source into the sandbox.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir .",
    { cwd: "/app", timeoutSec: 600, maxOutputBytes: 65536 },
  );
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing the application dependency set failed in the sandbox.");
  }

  const diagnostic = await sandbox.exec(
    "python -m scripts.production_queue_drain_diagnostic --samples 4 --interval-seconds 15 --stale-running-seconds 300",
    { cwd: "/app", timeoutSec: 240, maxOutputBytes: 65536 },
  );
  if (diagnostic.stdout) process.stdout.write(diagnostic.stdout);
  if (diagnostic.stderr) process.stderr.write(diagnostic.stderr);
  if (
    diagnostic.exitCode !== 0 ||
    diagnostic.timedOut ||
    !diagnostic.stdout.includes("PRODUCTION_QUEUE_DIAGNOSTIC=PASS")
  ) {
    throw new Error("The read-only queue diagnostic did not return its exact PASS marker.");
  }

  console.log("PRODUCTION_QUEUE_SANDBOX=PASS");
} catch (error) {
  failure = error instanceof Error ? error.message : "Unknown queue diagnostic failure.";
  fail(failure);
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("Private Railway Sandbox destroyed.");
    } catch {
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before retrying.");
    }
  }
}

if (failure) process.exitCode = 1;
