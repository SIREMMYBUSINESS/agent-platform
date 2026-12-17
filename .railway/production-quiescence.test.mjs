import test from "node:test";
import assert from "node:assert/strict";
import { stopAndVerify } from "./production-quiescence.mjs";

const deploymentId = "853adefc-72e1-405d-aa27-9e362faca6b5";
const commit = "2145f921b240ef52bf80e5df1aba3a03003b5c57";

function mockFetch({ activeId = deploymentId, activeSha = commit, stopped = true, running = false } = {}) {
  const calls = [];
  let removed = false;
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    calls.push(body.query);
    if (body.query.includes("query ActiveDeployment")) {
      const node = removed ? null : { id: activeId, status: "SUCCESS", meta: { commitHash: activeSha } };
      return Response.json({ data: { deployments: { edges: node ? [{ node }] : [] } } });
    }
    if (body.query.includes("query DeploymentBeforeStop")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", canRollback: true, meta: { commitHash: commit },
      } } });
    }
    if (body.query.includes("mutation RemoveExactDeployment")) {
      removed = true;
      return Response.json({ data: { deploymentRemove: true } });
    }
    if (body.query.includes("query VerifyStoppedDeployment")) {
      return Response.json({ data: { deployment: {
        id: deploymentId,
        status: stopped && !running ? "REMOVED" : "REMOVING",
        deploymentStopped: stopped && !running,
        instances: [{ id: "instance-1", status: stopped && !running ? "STOPPED" : "RUNNING" }],
      } } });
    }
    throw new Error("Unexpected GraphQL query");
  };
  return { fetchImpl, calls };
}

test("fails closed before deployment removal while Railway mutation contract is unverified", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch();
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {} }),
    /disabled pending independent validation/,
  );
  assert.equal(calls.some((query) => query.includes("deploymentRemove")), false);
});

test("fails closed if deployment ID is not the active deployment", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ activeId: "11111111-1111-4111-8111-111111111111" });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {} }),
    /not the current active deployment/,
  );
  assert.equal(calls.some((query) => query.includes("deploymentRemove")), false);
});

test("fails closed if active deployment SHA does not match", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ activeSha: "0000000000000000000000000000000000000000" });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {} }),
    /commit does not match/,
  );
  assert.equal(calls.some((query) => query.includes("deploymentRemove")), false);
});

test("does not attempt removal while mocked instances are running and mutation is disabled", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ stopped: false, running: true });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, timeoutMs: 1 }),
    /disabled pending independent validation/,
  );
  assert.equal(calls.some((query) => query.includes("deploymentRemove")), false);
});
