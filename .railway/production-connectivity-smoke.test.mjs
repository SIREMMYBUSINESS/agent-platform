import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("./production-connectivity-smoke.mjs", import.meta.url), "utf8");

test("uses Psycopg PGconn SSL state, not ConnectionInfo", () => {
  assert.match(source, /connection\.pgconn\.ssl_in_use/);
  assert.doesNotMatch(source, /connection\.info\.ssl_in_use/);
});

test("reports sanitized phase and exception type for Python failures", () => {
  assert.match(source, /print\("FAIL_PHASE=" \+ phase/);
  assert.match(source, /print\("ERROR_TYPE=" \+ type\(exc\).__name__/);
});

test("reports sanitized phase and exception type for Node failures", () => {
  assert.match(source, /console\.error\("FAIL_PHASE=" \+ phase\)/);
  assert.match(source, /console\.error\("ERROR_TYPE=" \+ errorType\)/);
  assert.doesNotMatch(source, /error\.message/);
});

test("confirms asynchronous destruction by polling refresh until DESTROYED or not found", () => {
  assert.match(source, /await sandbox\.destroy\(\)/);
  assert.match(source, /await sandbox\.refresh\(\)/);
  assert.match(source, /sandbox\.status === "DESTROYED"/);
  assert.match(source, /error\.name === "SandboxNotFoundError"/);
  assert.match(source, /Date\.now\(\) \+ 20_000/);
  assert.match(source, /SANDBOX_DESTROYED=PASS/);
});
