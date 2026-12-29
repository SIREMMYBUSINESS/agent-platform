import test from "node:test";
import assert from "node:assert/strict";
import { inspectProductionDeployment } from "./production-instance-readonly.mjs";

const deploymentId = "853adefc-72e1-405d-aa27-9e362faca6b5";
const commit = "2145f921b240ef52bf80e5df1aba3a03003b5c57";

function mockFetch({ activeId = deploymentId, activeSha = commit, activeStatus = "SUCCESS", detail = {} } = {}) {
  const queries = [];
  const variables = [];
  const fetchImpl = async (_url, options) => {
    const request = JSON.parse(options.body);
    queries.push(request.query);
    variables.push(request.variables);
    if (request.query.includes("query ActiveDeployment")) {
      return Response.json({ data: { deployments: { edges: [{ node: {
        id: activeId, status: activeStatus, meta: { commitHash: activeSha },
      } }] } } });
    }
    if (request.query.includes("query ReadDeploymentInstances")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", deploymentStopped: false,
        meta: { commitHash: commit },
        instances: [{ id: "instance-1", status: "RUNNING" }],
        ...detail,
      } } });
    }
    throw new Error("Unexpected GraphQL operation");
  };
  return { fetchImpl, queries, variables };
}

test("reads and reports explicit RUNNING instance state without mutation", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, queries, variables } = mockFetch();
  const report = await inspectProductionDeployment({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {},
  });
  assert.equal(report.mode, "READ_ONLY");
  assert.deepEqual(report.instances, [{ id: "instance-1", status: "RUNNING" }]);
  assert.equal(report.all_instances_explicitly_stopped, false);
  assert.equal(report.any_instance_running_or_starting, true);
  assert.equal(report.stop_gate_satisfied, false);
  assert.equal(report.mutation_requests, 0);
  assert.equal(queries.length, 2);
  assert.ok(queries.every((query) => /^\s*query\b/.test(query)));
  assert.ok(queries.every((query) => !/mutation|deploymentRemove/i.test(query)));
  assert.equal(variables[0].input.serviceId, "b7c54fa2-7baa-41af-a1f4-384f5b4a6355");
});

test("confirms stop gate only when deployment and every non-empty instance list are STOPPED", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl } = mockFetch({ detail: {
    status: "REMOVED",
    deploymentStopped: true,
    instances: [
      { id: "instance-1", status: "STOPPED" },
      { id: "instance-2", status: "STOPPED" },
    ],
  } });
  const report = await inspectProductionDeployment({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {},
  });
  assert.equal(report.stop_gate_satisfied, true);
  assert.equal(report.instance_count, 2);
});

test("can verify an already REMOVED deployment without weakening identity checks", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl } = mockFetch({ activeStatus: "REMOVED", detail: {
    status: "REMOVED",
    deploymentStopped: true,
    instances: [{ id: "instance-1", status: "STOPPED" }],
  } });
  const report = await inspectProductionDeployment({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {},
  });
  assert.equal(report.deployment_status, "REMOVED");
  assert.equal(report.stop_gate_satisfied, true);
});

test("does not treat empty or unidentified instances as stopped", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  for (const instances of [[], [{ status: "STOPPED" }]]) {
    const { fetchImpl } = mockFetch({ detail: {
      status: "REMOVED", deploymentStopped: true, instances,
    } });
    const report = await inspectProductionDeployment({
      deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {},
    });
    assert.equal(report.stop_gate_satisfied, false);
    assert.equal(report.all_instances_explicitly_stopped, false);
  }
});

test("fails closed when the current API deployment ID differs", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, queries } = mockFetch({ activeId: "11111111-1111-4111-8111-111111111111" });
  await assert.rejects(
    inspectProductionDeployment({ deploymentId, expectedCommit: commit, fetchImpl }),
    /not the current API deployment/,
  );
  assert.equal(queries.length, 1);
});

test("fails closed when the active deployment SHA differs", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl } = mockFetch({ activeSha: "0000000000000000000000000000000000000000" });
  await assert.rejects(
    inspectProductionDeployment({ deploymentId, expectedCommit: commit, fetchImpl }),
    /SHA does not match/,
  );
});

test("rejects invalid IDs and SHAs before any network request", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, queries } = mockFetch();
  await assert.rejects(
    inspectProductionDeployment({ deploymentId: "not-a-uuid", expectedCommit: commit, fetchImpl }),
    /canonical deployment UUID/,
  );
  await assert.rejects(
    inspectProductionDeployment({ deploymentId, expectedCommit: "bad-sha", fetchImpl }),
    /full release commit SHA/,
  );
  assert.equal(queries.length, 0);
});

test("sanitizes credentials from query errors", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const fetchImpl = async () => Response.json({
    errors: [{ message: "Bearer unit-test-token denied", extensions: { code: "FORBIDDEN" } }],
  });
  await assert.rejects(
    inspectProductionDeployment({ deploymentId, expectedCommit: commit, fetchImpl }),
    (error) => {
      assert.match(error.message, /FORBIDDEN/);
      assert.doesNotMatch(error.message, /unit-test-token/);
      return true;
    },
  );
});
