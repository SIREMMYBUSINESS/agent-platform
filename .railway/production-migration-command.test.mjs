import test from "node:test";
import assert from "node:assert/strict";
import { buildQuiescenceCommand, shellQuote } from "./production-migration-command.mjs";

test("shellQuote preserves spaces and embedded single quotes as one argument", () => {
  assert.equal(shellQuote("worker id 'blue'"), "'worker id '\\''blue'\\'''");
});

test("quiescence command quotes both dynamic arguments", () => {
  const command = buildQuiescenceCommand({
    workerId: "worker service 'one'",
    apiHealthUrl: "https://api.example.com/health?probe=a b",
  });
  assert.match(command, /--worker-id 'worker service '\\''one'\\'''/);
  assert.match(command, /--api-health-url 'https:\/\/api\.example\.com\/health\?probe=a b'/);
});

test("quiescence command rejects missing arguments", () => {
  assert.throws(() => buildQuiescenceCommand({ workerId: "", apiHealthUrl: "https://api.example.com/health" }));
});
