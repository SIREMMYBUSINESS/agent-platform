import test from "node:test";
import assert from "node:assert/strict";
import { restoreExactDeployment } from "./production-restoration.mjs";

const deploymentId = "853adefc-72e1-405d-aa27-9e362faca6b5";
const commit = "2145f921b240ef52bf80e5df1aba3a03003b5c57";

function mockFetch({ canRollback = true } = {}) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    if (url.endsWith("/graphql/v2")) {
      const body = JSON.parse(options.body);
      calls.push(body.query);
      if (body.query.includes("query FindRecordedDeployment")) {
        return Response.json({ data: { deployments: { edges: [{ node: {
          id: deploymentId, status: "REMOVED", meta: { commitHash: commit },
        } }] } } });
      }
      if (body.query.includes("query InspectRollbackTarget")) {
        return Response.json({ data: { deployment: {
          id: deploymentId, status: "REMOVED", canRollback,
        } } });
      }
      if (body.query.includes("mutation RollbackExactDeployment")) {
        return Response.json({ data: { deploymentRollback: {
          id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", status: "DEPLOYING",
        } } });
      }
      if (body.query.includes("query RestoredDeployment")) {
        return Response.json({ data: { deployment: {
          id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", status: "SUCCESS",
        } } });
      }
    }
    if (url === "https://agent-platform-deployment.up.railway.app/health") {
      return Response.json({ status: "ok" });
    }
    if (url === "https://agent-platform-deployment.up.railway.app/ready") {
      return Response.json({ status: "ready" });
    }
    if (url === "https://agent-platform-deployment.up.railway.app/health/components") {
      return Response.json({ status: "healthy", components: {
        database: "healthy", worker: "healthy", providers: "not_probed",
      } });
    }
    throw new Error("Unexpected mocked request");
  };
  return { fetchImpl, calls };
}

test("restores only the exact rollback-eligible deployment and checks health", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  process.env.PRODUCTION_HEALTH_ORIGIN = "https://agent-platform-deployment.up.railway.app";
  const { fetchImpl, calls } = mockFetch();
  const report = await restoreExactDeployment({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {},
  });
  assert.equal(report.rollback_target_deployment_id, deploymentId);
  assert.equal(report.deployment_status, "SUCCESS");
  assert.equal(report.health_checks.length, 3);
  assert.deepEqual(report.health_checks.map((check) => check.path), ["/health", "/ready", "/health/components"]);
  assert.ok(calls.some((query) => query.includes("deploymentRollback")));
});

test("does not invoke rollback when Railway says target is ineligible", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ canRollback: false });
  await assert.rejects(
    restoreExactDeployment({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {} }),
    /does not currently permit rollback/,
  );
  assert.equal(calls.some((query) => query.includes("deploymentRollback")), false);
});
