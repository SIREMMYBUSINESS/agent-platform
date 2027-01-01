import { execFileSync } from "node:child_process";
import { Sandbox } from "railway";
import { assertWorkspaceTokenEnvironment } from "./railway-auth-contract.mjs";

const fail = (message) => {
  console.error("PRODUCTION_MIGRATION_STEP_SANDBOX=FAIL: " + message);
  process.exitCode = 1;
};

const expectedParent = process.env.MIGRATION_EXPECTED_PARENT ?? "";
const target = process.env.MIGRATION_TARGET ?? "";
if (!/^[0-9]{4}_[a-z0-9_]+$/.test(expectedParent) ||
    !/^[0-9]{4}_[a-z0-9_]+$/.test(target)) {
  fail("expected parent and target must be literal revision identifiers");
  process.exit(1);
}

let sandbox;
let failed = false;
try {
  assertWorkspaceTokenEnvironment();

  sandbox = await Sandbox.create({
    image: "python:3.12-slim",
    networkIsolation: "PRIVATE",
    idleTimeoutMinutes: 5,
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
  console.log("SANDBOX_PRIVATE_ISOLATION=PASS");

  // Only tracked source from this immutable workflow checkout is transferred.
  // No GitHub token, .env file, or Railway credential enters the Sandbox.
  const archive = execFileSync(
    "git",
    ["archive", "--format=tar", "HEAD", "pyproject.toml", "app", "migrations", "scripts", "alembic.ini"],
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
    throw new Error("Reviewed source transfer into the private Sandbox failed.");
  }

  const install = await sandbox.exec(
    "python -m pip install --no-cache-dir .",
    { cwd: "/app", timeoutSec: 600, maxOutputBytes: 65536 },
  );
  if (install.stdout) process.stdout.write(install.stdout);
  if (install.stderr) process.stderr.write(install.stderr);
  if (install.exitCode !== 0 || install.timedOut) {
    throw new Error("Installing migration runner dependencies failed.");
  }

  const command = [
    "python", "-m", "scripts.production_migration_step",
    "--expected-parent", expectedParent, "--target", target,
  ];
  const result = await sandbox.exec(
    command.map((part) => "'" + part.replaceAll("'", "'\\''") + "'").join(" "),
    { cwd: "/app", timeoutSec: 2100, maxOutputBytes: 65536 },
  );
  if (result.stdout) process.stdout.write(result.stdout);
  if (result.stderr) process.stderr.write(result.stderr);
  if (
    result.exitCode !== 0 ||
    result.timedOut ||
    !result.stdout.includes(
      "PRODUCTION_MIGRATION_STEP=PASS verified=" + target + " new_connection=true invariants=true"
    )
  ) {
    throw new Error("The one-revision runner did not return its exact verified PASS marker.");
  }
  console.log("PRODUCTION_MIGRATION_STEP_SANDBOX=PASS");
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
      fail("sandbox cleanup could not be confirmed; inspect Railway Sandboxes before another run");
    }
  }
}

if (failed) process.exitCode = 1;
