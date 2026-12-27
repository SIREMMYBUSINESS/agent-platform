import test from "node:test";
import assert from "node:assert/strict";
import { assertWorkspaceTokenEnvironment, hasRailwayProjectToken, PRODUCTION_ENVIRONMENT_ID, PRODUCTION_PROJECT_ID } from "./railway-auth-contract.mjs";

const valid = { RAILWAY_API_TOKEN: "masked-test-workspace-token", RAILWAY_PROJECT_ID: PRODUCTION_PROJECT_ID, RAILWAY_ENVIRONMENT_ID: PRODUCTION_ENVIRONMENT_ID };

test("accepts exact production workspace-token environment", () => assert.doesNotThrow(() => assertWorkspaceTokenEnvironment(valid)));
test("accepts explicitly selected non-production environment", () => {
  const staging = { ...valid, RAILWAY_ENVIRONMENT_ID: "11111111-1111-4111-8111-111111111111" };
  assert.doesNotThrow(() => assertWorkspaceTokenEnvironment(staging, { expectedEnvironmentId: staging.RAILWAY_ENVIRONMENT_ID }));
});
test("rejects missing workspace token", () => assert.throws(() => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_API_TOKEN: "" }), /RAILWAY_API_TOKEN is required/));
test("rejects ambiguous RAILWAY_TOKEN", () => assert.throws(() => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_TOKEN: "project-token" }), /RAILWAY_TOKEN must be unset/));
test("rejects incorrect project ID", () => assert.throws(() => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_PROJECT_ID: "wrong" }), /RAILWAY_PROJECT_ID must identify/));
test("rejects incorrect environment ID", () => assert.throws(() => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_ENVIRONMENT_ID: "wrong" }), /RAILWAY_ENVIRONMENT_ID must match/));
test("detects separate IaC project token", () => {
  assert.equal(hasRailwayProjectToken({ RAILWAY_PROJECT_TOKEN: "masked-project-token" }), true);
  assert.equal(hasRailwayProjectToken({ RAILWAY_PROJECT_TOKEN: "" }), false);
});
