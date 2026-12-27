import test from "node:test";
import assert from "node:assert/strict";
import {
  assertWorkspaceTokenEnvironment,
  hasRailwayProjectToken,
  PRODUCTION_ENVIRONMENT_ID,
  PRODUCTION_PROJECT_ID,
} from "./railway-auth-contract.mjs";

const valid = {
  RAILWAY_API_TOKEN: "masked-test-workspace-token",
  RAILWAY_PROJECT_ID: PRODUCTION_PROJECT_ID,
  RAILWAY_ENVIRONMENT_ID: PRODUCTION_ENVIRONMENT_ID,
};

test("accepts workspace token only through RAILWAY_API_TOKEN with exact environment", () => {
  assert.doesNotThrow(() => assertWorkspaceTokenEnvironment(valid));
});

test("rejects missing workspace token", () => {
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_API_TOKEN: "" }),
    /RAILWAY_API_TOKEN is required/,
  );
});

test("rejects RAILWAY_TOKEN ambiguity because CLI and SDK prioritize it", () => {
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_TOKEN: "project-token" }),
    /RAILWAY_TOKEN must be unset/,
  );
});

test("rejects missing or incorrect project ID", () => {
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_PROJECT_ID: "" }),
    /RAILWAY_PROJECT_ID must identify/,
  );
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_PROJECT_ID: "wrong" }),
    /RAILWAY_PROJECT_ID must identify/,
  );
});

test("rejects missing or incorrect environment ID", () => {
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_ENVIRONMENT_ID: "" }),
    /RAILWAY_ENVIRONMENT_ID must identify/,
  );
  assert.throws(
    () => assertWorkspaceTokenEnvironment({ ...valid, RAILWAY_ENVIRONMENT_ID: "wrong" }),
    /RAILWAY_ENVIRONMENT_ID must identify/,
  );
});

test("detects a separate project token for the Railway Config Action", () => {
  assert.equal(hasRailwayProjectToken({ RAILWAY_PROJECT_TOKEN: "masked-project-token" }), true);
  assert.equal(hasRailwayProjectToken({ RAILWAY_PROJECT_TOKEN: "" }), false);
});
