import { Sandbox } from "railway";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { assertWorkspaceTokenEnvironment, PRODUCTION_ENVIRONMENT_ID } from "./railway-auth-contract.mjs";

export async function runSandboxCredentialSmoke({ SandboxClass = Sandbox, env = process.env } = {}) {
  const selectedEnvironment = env.RAILWAY_ENVIRONMENT_ID;
  if (!selectedEnvironment || selectedEnvironment === PRODUCTION_ENVIRONMENT_ID) {
    throw new Error("A non-production Railway environment ID is required.");
  }
  assertWorkspaceTokenEnvironment(env, { expectedEnvironmentId: selectedEnvironment });

  let sandbox;
  let operationError;
  try {
    sandbox = await SandboxClass.create({
      image: "alpine:3.20",
      networkIsolation: "PRIVATE",
      idleTimeoutMinutes: 5,
    });
    const result = await sandbox.exec("sh -lc 'printf "RAILWAY_SANDBOX_SMOKE=PASS\\n"'", {
      timeoutSec: 30,
      maxOutputBytes: 1024,
    });
    if (result.exitCode !== 0 || result.timedOut || !result.stdout?.includes("RAILWAY_SANDBOX_SMOKE=PASS")) {
      throw new Error("Sandbox harmless command did not return its exact PASS marker.");
    }
  } catch (error) {
    operationError = error;
  } finally {
    if (sandbox) {
      try {
        await sandbox.destroy();
      } catch {
        throw new Error("Sandbox cleanup failed; inspect Railway Sandboxes before retrying.");
      }
    }
  }

  if (operationError) throw operationError;
  return "RAILWAY_SANDBOX_CREDENTIAL_SMOKE=PASS";
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(await runSandboxCredentialSmoke());
  } catch (error) {
    console.error(`RAILWAY_SANDBOX_CREDENTIAL_SMOKE=FAIL: ${error instanceof Error ? error.message : "unknown error"}`);
    process.exitCode = 1;
  }
}
