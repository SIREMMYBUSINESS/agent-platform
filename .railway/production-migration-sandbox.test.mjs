import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFile } from "node:fs/promises";

test("retired migration sandbox exits before importing SDK or creating a sandbox", async () => {
  const source = await readFile(new URL("./production-migration-sandbox.mjs", import.meta.url), "utf8");
  assert.match(source, /PRODUCTION_MIGRATION_SANDBOX=BLOCKED/);
  assert.doesNotMatch(source, /from ["']railway["']|Sandbox\.create|RAILWAY_TOKEN/);

  const result = spawnSync(process.execPath, ["./.railway/production-migration-sandbox.mjs"], {
    cwd: process.cwd(),
    encoding: "utf8",
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /PRODUCTION_MIGRATION_SANDBOX=BLOCKED/);
});
