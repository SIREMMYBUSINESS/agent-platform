import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const workflow = readFileSync(
  new URL("../.github/workflows/railway-credential-verification.yml", import.meta.url),
  "utf8",
);

test("credential verification retains the read-only production workspace CLI check", () => {
  assert.match(workflow, /RAILWAY_API_TOKEN: \$\{\{ secrets\.RAILWAY_TOKEN \}\}/);
  assert.match(workflow, /RAILWAY_PROJECT_ID: 0f05f0c4-d65b-4241-ae61-9df34932f86c/);
  assert.match(workflow, /RAILWAY_ENVIRONMENT_ID: b5878aaf-6cf0-4c5f-8d50-4c89e485cbed/);
  assert.match(workflow, /railway config partials list --json/);
  assert.match(workflow, /RAILWAY_PRODUCTION_CLI_READ_ONLY=PASS/);
});

test("project token is reported as configured without claiming authentication", () => {
  assert.match(workflow, /RAILWAY_PROJECT_TOKEN: \$\{\{ secrets\.RAILWAY_PROJECT_TOKEN \}\}/);
  assert.match(workflow, /presence only; authentication not tested/);
});

test("credential verification cannot invoke an IaC plan or infrastructure apply", () => {
  assert.doesNotMatch(workflow, /railwayapp\/config@v1/);
  assert.doesNotMatch(workflow, /command:\s*(plan|apply)/);
  assert.doesNotMatch(workflow, /railway config apply/);
  assert.doesNotMatch(workflow, /npm install --prefix \.railway/);
  assert.match(workflow, /IaC planning\/apply actions: not run/);
});

test("workflow remains read-only and does not expose secrets", () => {
  assert.match(workflow, /permissions:\s*contents: read/);
  assert.match(workflow, /persist-credentials: false/);
  assert.match(workflow, /Secret values: not printed/);
});
