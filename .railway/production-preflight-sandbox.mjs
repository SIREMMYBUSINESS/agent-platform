import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const fail = (message) => {
  console.error(`PRODUCTION_SANDBOX_PREFLIGHT=FAIL: ${message}`);
  process.exitCode = 1;
};

let sandbox;
let failure;

try {
  // Workspace tokens must use RAILWAY_API_TOKEN and an explicit environment ID.
  // RAILWAY_TOKEN is deliberately not passed to this process: the SDK gives it
  // precedence and interprets it as a project token.
  assertWorkspaceTokenEnvironment();

  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 5,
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
      PYTHONDONTWRITEBYTECODE: "1",
      PYTHONUNBUFFERED: "1",
    },
  });

  if (sandbox.networkIsolation !== "PRIVATE") {
    throw new Error("Railway did not confirm PRIVATE network isolation.");
  }

  console.log("Sandbox created on the production private network.");
  console.log(`Sandbox ID: ${sandbox.id}`);

  // Transfer only tracked application source needed by the checker. No GitHub
  // token, local .env files, or Railway credentials are copied into the VM.
  const archive = execFileSync(
    "git",
    [
      "archive",
      "--format=tar",
      "HEAD",
      "pyproject.toml",
      "app",
      "migrations",
      "scripts",
      "alembic.ini",
    ],
    { maxBuffer: 64 * 1024 * 1024 },
  );

  const transfer = sandbox.exec(
    "mkdir -p /app && python -c 'import pathlib,sys,tarfile; pathlib.Path(\\"/app\\").mkdir(exist_ok=True); tarfile.open(fileobj=sys.stdin.buffer, mode=\\"r|\\").extractall(\\"/app\\")'",
    { cwd: "/tmp", stdin: true, timeoutSec: 60, maxOutputBytes: 16384 },
  );
  await transfer.stdin.write(archive);
  await transfer.stdin.end();
  const transferResult = await transfer;
  if (transferResult.exitCode !== 0 || transferResult.timedOut) {
    throw new Error("Could not transfer the reviewed checker source into the sandbox.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir .",
    { cwd: "/app", timeoutSec: 600, maxOutputBytes: 65536 },
  );
  if (install.stdout) process.stdout.write(install.stdout);
  if (install.stderr) process.stderr.write(install.stderr);
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing the pinned application dependency set failed in the sandbox.");
  }

  // This is the existing read-only checker. Never substitute runtime_entry migrate.
  const check = await sandbox.exec(
    "python -m app.runtime_entry preflight",
    { cwd: "/app", timeoutSec: 180, maxOutputBytes: 65536 },
  );
  if (check.stdout) process.stdout.write(check.stdout);
  if (check.stderr) process.stderr.write(check.stderr);

  if (
    check.exitCode !== 0 ||
    check.timedOut ||
    !check.stdout.includes("READ_ONLY_PREFLIGHT=PASS")
  ) {
    throw new Error("The read-only production database checker did not return its exact PASS marker.");
  }

  console.log("PRODUCTION_SANDBOX_PREFLIGHT=PASS");
} catch (error) {
  failure = error instanceof Error ? error.message : "Unknown sandbox preflight failure.";
  fail(failure);
} finally {
  if (sandbox) {
    try {
      await sandbox.destroy();
      console.log("Railway sandbox destroyed.");
    } catch {
      fail("Sandbox cleanup could not be confirmed; inspect Railway Sandboxes before retrying.");
    }
  }
}

if (failure) process.exitCode = 1;
