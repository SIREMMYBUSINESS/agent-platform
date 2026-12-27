import test from "node:test";
import assert from "node:assert/strict";
import { runSandboxCredentialSmoke } from "./railway-credential-smoke.mjs";
import { PRODUCTION_ENVIRONMENT_ID, PRODUCTION_PROJECT_ID } from "./railway-auth-contract.mjs";

const env = {
  RAILWAY_API_TOKEN: "masked-workspace-token",
  RAILWAY_PROJECT_ID: PRODUCTION_PROJECT_ID,
  RAILWAY_ENVIRONMENT_ID: "11111111-1111-4111-8111-111111111111",
};

test("refuses to create a sandbox in production", async () => {
  await assert.rejects(
    runSandboxCredentialSmoke({
      env: { ...env, RAILWAY_ENVIRONMENT_ID: PRODUCTION_ENVIRONMENT_ID },
      SandboxClass: { create: async () => { throw new Error("must not create"); } },
    }),
    /non-production Railway environment ID is required/,
  );
});

test("creates, executes harmless command, and destroys sandbox", async () => {
  const calls = [];
  const fakeSandbox = {
    exec: async (command) => {
      calls.push({ command });
      return { exitCode: 0, timedOut: false, stdout: "RAILWAY_SANDBOX_SMOKE=PASS\\n" };
    },
    destroy: async () => calls.push({ destroyed: true }),
  };
  const FakeSandbox = { create: async (options) => { calls.push({ created: options }); return fakeSandbox; } };
  const result = await runSandboxCredentialSmoke({ env, SandboxClass: FakeSandbox });
  assert.equal(result, "RAILWAY_SANDBOX_CREDENTIAL_SMOKE=PASS");
  assert.equal(calls.length, 3);
  assert.ok(calls[0].created);
  assert.ok(calls[1].command.includes("echo RAILWAY_SANDBOX_SMOKE=PASS"));
  assert.deepEqual(calls[2], { destroyed: true });
});

test("destroys sandbox after command failure", async () => {
  let destroyed = false;
  const FakeSandbox = { create: async () => ({
    exec: async () => ({ exitCode: 1, timedOut: false, stdout: "" }),
    destroy: async () => { destroyed = true; },
  }) };
  await assert.rejects(runSandboxCredentialSmoke({ env, SandboxClass: FakeSandbox }));
  assert.equal(destroyed, true);
});
