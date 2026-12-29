import test from "node:test";
import assert from "node:assert/strict";
import { stopAndVerify } from "./production-quiescence.mjs";

const deploymentId = "853adefc-72e1-405d-aa27-9e362faca6b5";
const commit = "2145f921b240ef52bf80e5df1aba3a03003b5c57";

function mockFetch({
  activeId = deploymentId,
  activeSha = commit,
  canRollback = true,
  deploymentStates = [{
    status: "REMOVED",
    deploymentStopped: true,
    instances: [{ id: "instance-1", status: "STOPPED" }],
  }],
} = {}) {
  const calls = [];
  const requests = [];
  let removed = false;
  let verifyIndex = 0;
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    calls.push(body.query);
    requests.push(body);
    if (body.query.includes("query ActiveDeployment")) {
      const node = { id: activeId, status: "SUCCESS", meta: { commitHash: activeSha } };
      return Response.json({ data: { deployments: { edges: [{ node }] } } });
    }
    if (body.query.includes("query DeploymentBeforeStop")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit }, canRollback,
      } } });
    }
    if (body.query.includes("mutation RemoveExactDeployment")) {
      removed = true;
      return Response.json({ data: { deploymentRemove: true } });
    }
    if (body.query.includes("query VerifyStoppedDeployment")) {
      assert.equal(removed, true, "stop state must only be queried after removal");
      const state = deploymentStates[Math.min(verifyIndex++, deploymentStates.length - 1)];
      return Response.json({ data: { deployment: { id: deploymentId, ...state } } });
    }
    throw new Error("Unexpected GraphQL query");
  };
  return { fetchImpl, calls, requests };
}

const approved = {
  confirmUpstreamWorkDrained: true,
  authorizeStop: true,
};
const waived = {
  waiveUpstreamWorkDrain: true,
  authorizeStop: true,
};

test("requires explicit drain and stop authorization before any Railway query", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch();
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl }),
    /exactly one of upstream\/provider drain confirmation or explicit operator waiver/,
  );
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, confirmUpstreamWorkDrained: true }),
    /Explicit authorization/,
  );
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl,
      confirmUpstreamWorkDrained: true, waiveUpstreamWorkDrain: true, authorizeStop: true,
    }),
    /exactly one of upstream\/provider drain confirmation or explicit operator waiver/,
  );
  assert.equal(calls.length, 0);
});

test("explicitly records an operator drain waiver without claiming work was drained", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch();
  const result = await stopAndVerify({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, ...waived,
  });
  assert.equal(result.upstream_work_drain, "WAIVED_BY_OPERATOR_NOT_VERIFIED");
  assert.equal(result.api_downtime_expected, true);
  assert.equal(calls.filter((query) => query.includes("mutation RemoveExactDeployment")).length, 1);
});

test("removes only the exact active deployment and waits for terminal stopped state", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls, requests } = mockFetch({
    deploymentStates: [
      { status: "REMOVING", deploymentStopped: false, instances: [{ id: "instance-1", status: "REMOVING" }] },
      { status: "REMOVED", deploymentStopped: true, instances: [{ id: "instance-1", status: "STOPPED" }] },
    ],
  });
  const result = await stopAndVerify({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, ...approved,
  });
  assert.equal(requests[0].variables.input.projectId, "0f05f0c4-d65b-4241-ae61-9df34932f86c");
  assert.equal(requests[0].variables.input.environmentId, "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed");
  assert.equal(requests[0].variables.input.serviceId, "b7c54fa2-7baa-41af-a1f4-384f5b4a6355");
  assert.equal("status" in requests[0].variables.input, false);
  assert.equal(result.status, "REMOVED");
  assert.equal(result.deployment_stopped, true);
  assert.equal(result.api_downtime_expected, true);
  assert.equal(calls.filter((query) => query.includes("mutation RemoveExactDeployment")).length, 1);
  assert.equal(calls.filter((query) => query.includes("query VerifyStoppedDeployment")).length, 2);
});

test("fails closed if deployment ID is not the active deployment", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ activeId: "11111111-1111-4111-8111-111111111111" });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, ...approved }),
    /not the current active deployment/,
  );
  assert.equal(calls.some((query) => query.includes("mutation RemoveExactDeployment")), false);
});

test("fails closed if active deployment SHA does not match", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ activeSha: "0000000000000000000000000000000000000000" });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, ...approved }),
    /commit does not match/,
  );
  assert.equal(calls.some((query) => query.includes("mutation RemoveExactDeployment")), false);
});

test("does not accept REMOVED without deploymentStopped and every instance STOPPED", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl } = mockFetch({
    deploymentStates: [{
      status: "REMOVED",
      deploymentStopped: true,
      instances: [
        { id: "instance-1", status: "STOPPED" },
        { id: "instance-2", status: "RUNNING" },
      ],
    }],
  });
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, timeoutMs: 1, ...approved,
    }),
    /Timed out waiting for authoritative stop verification/,
  );
});

test("does not accept an empty instance list as proof of stop", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl } = mockFetch({
    deploymentStates: [{ status: "REMOVED", deploymentStopped: true, instances: [] }],
  });
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, timeoutMs: 1, ...approved,
    }),
    /Timed out waiting for authoritative stop verification/,
  );
});

test("refuses downtime when exact deployment is not rollback-eligible", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const { fetchImpl, calls } = mockFetch({ canRollback: false });
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, ...approved }),
    /not rollback-eligible/,
  );
  assert.equal(calls.some((query) => query.includes("mutation RemoveExactDeployment")), false);
});


test("surfaces sanitized Railway GraphQL diagnostics and trace ID before any stop mutation", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const calls = [];
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    calls.push(body.query);
    return Response.json({
      errors: [{
        message: "Permission denied for deploymentRemove",
        extensions: { code: "FORBIDDEN", token: "must-not-be-logged" },
      }],
    }, { headers: { "x-railway-request-id": "req-test-123" } });
  };
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl, ...approved,
    }),
    (error) => {
      assert.match(error.message, /FORBIDDEN/);
      assert.match(error.message, /Permission denied for deploymentRemove/);
      assert.match(error.message, /req-test-123/);
      assert.doesNotMatch(error.message, /unit-test-token|must-not-be-logged/);
      return true;
    },
  );
  assert.equal(calls.length, 1);
  assert.equal(calls.some((query) => query.includes("mutation RemoveExactDeployment")), false);
});

test("includes bounded HTTP failure detail and request ID without exposing bearer credentials", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const fetchImpl = async () => new Response(
    "Bearer unit-test-token rejected by gateway",
    { status: 403, headers: { "x-request-id": "http-req-403" } },
  );
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl, ...approved,
    }),
    (error) => {
      assert.match(error.message, /status=403/);
      assert.match(error.message, /http-req-403/);
      assert.match(error.message, /Bearer \[REDACTED\]/);
      assert.doesNotMatch(error.message, /unit-test-token/);
      return true;
    },
  );
});


test("reconciles a timed-out removal request with read-only state and never repeats the mutation", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const queries = [];
  let mutationCalls = 0;
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    queries.push(body.query);
    if (body.query.includes("query ActiveDeployment")) {
      return Response.json({ data: { deployments: { edges: [{ node: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit },
      } }] } } });
    }
    if (body.query.includes("query DeploymentBeforeStop")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit }, canRollback: true,
      } } });
    }
    if (body.query.includes("mutation RemoveExactDeployment")) {
      mutationCalls += 1;
      const error = new Error("The operation was aborted due to timeout");
      error.name = "TimeoutError";
      throw error; // Simulate Railway accepting the mutation but response being lost.
    }
    if (body.query.includes("query VerifyStoppedDeployment")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "REMOVED", deploymentStopped: true,
        instances: [{ id: "instance-1", status: "STOPPED" }],
      } } });
    }
    throw new Error("Unexpected GraphQL query");
  };
  const result = await stopAndVerify({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, ...approved,
  });
  assert.equal(result.removal_request_outcome, "AMBIGUOUS_BUT_STOP_CONFIRMED_READ_ONLY");
  assert.equal(result.instances[0].status, "STOPPED");
  assert.equal(mutationCalls, 1);
  assert.equal(queries.filter((query) => query.includes("query VerifyStoppedDeployment")).length, 1);
});

test("does not repeat a timed-out removal mutation when read-only reconciliation cannot prove stop", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const queries = [];
  let mutationCalls = 0;
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    queries.push(body.query);
    if (body.query.includes("query ActiveDeployment")) {
      return Response.json({ data: { deployments: { edges: [{ node: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit },
      } }] } } });
    }
    if (body.query.includes("query DeploymentBeforeStop")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit }, canRollback: true,
      } } });
    }
    if (body.query.includes("mutation RemoveExactDeployment")) {
      mutationCalls += 1;
      throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
    }
    if (body.query.includes("query VerifyStoppedDeployment")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "REMOVING", deploymentStopped: false,
        instances: [{ id: "instance-1", status: "STOPPING" }],
      } } });
    }
    throw new Error("Unexpected GraphQL query");
  };
  await assert.rejects(
    stopAndVerify({
      deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, timeoutMs: 2, ...approved,
    }),
    (error) => {
      assert.match(error.message, /phase=ambiguous_removal_not_reconciled/);
      assert.match(error.message, /refusing to repeat deploymentRemove/);
      return true;
    },
  );
  assert.equal(mutationCalls, 1);
  assert.equal(queries.some((query) => query.includes("mutation RemoveExactDeployment") && mutationCalls > 1), false);
});

test("retries transient read-only identity queries with bounded backoff", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  let identityCalls = 0;
  let mutationCalls = 0;
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    if (body.query.includes("query ActiveDeployment")) {
      identityCalls += 1;
      if (identityCalls === 1) throw new DOMException("temporary timeout", "TimeoutError");
      return Response.json({ data: { deployments: { edges: [{ node: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit },
      } }] } } });
    }
    if (body.query.includes("query DeploymentBeforeStop")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit }, canRollback: true,
      } } });
    }
    if (body.query.includes("mutation RemoveExactDeployment")) {
      mutationCalls += 1;
      return Response.json({ data: { deploymentRemove: true } });
    }
    if (body.query.includes("query VerifyStoppedDeployment")) {
      return Response.json({ data: { deployment: {
        id: deploymentId, status: "REMOVED", deploymentStopped: true,
        instances: [{ id: "instance-1", status: "STOPPED" }],
      } } });
    }
    throw new Error("Unexpected GraphQL query");
  };
  const delays = [];
  const result = await stopAndVerify({
    deploymentId, expectedCommit: commit, fetchImpl, wait: async (ms) => delays.push(ms), ...approved,
  });
  assert.equal(result.status, "REMOVED");
  assert.equal(identityCalls, 2);
  assert.deepEqual(delays.slice(0, 1), [250]);
  assert.equal(mutationCalls, 1);
});

test("phase-specific diagnostics identify a pre-stop read timeout without leaking credentials", async () => {
  process.env.RAILWAY_TOKEN = "unit-test-token";
  const fetchImpl = async (_url, options) => {
    const body = JSON.parse(options.body);
    if (body.query.includes("query ActiveDeployment")) {
      return Response.json({ data: { deployments: { edges: [{ node: {
        id: deploymentId, status: "SUCCESS", meta: { commitHash: commit },
      } }] } } });
    }
    throw new DOMException("timeout while checking deployment", "TimeoutError");
  };
  await assert.rejects(
    stopAndVerify({ deploymentId, expectedCommit: commit, fetchImpl, wait: async () => {}, ...approved }),
    (error) => {
      assert.match(error.message, /phase=pre_stop_identity_check/);
      assert.match(error.message, /TimeoutError/);
      assert.doesNotMatch(error.message, /unit-test-token/);
      return true;
    },
  );
});
