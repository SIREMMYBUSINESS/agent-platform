import test from "node:test";
import assert from "node:assert/strict";
import { runDiagnostic, TARGET } from "./railway-token-diagnostic.mjs";

function response({ ok = true, status = 200, payload }) {
  return {
    ok,
    status,
    async json() { return payload; },
  };
}

test("queries only the configured production deployment list", async () => {
  let request;
  const report = await runDiagnostic({
    token: "test-token-value",
    fetchImpl: async (url, options) => {
      request = { url, options, body: JSON.parse(options.body) };
      return response({
        payload: {
          data: {
            deployments: {
              edges: [{
                node: {
                  id: "c4529052-653c-440e-a2d9-4280fce964b6",
                  status: "SUCCESS",
                  createdAt: "2026-12-27T16:09:59.534Z",
                  meta: { commitHash: "6cb1623792f5d4263f6b77aa4840bd023521c9f1" },
                },
              }],
            },
          },
        },
      });
    },
  });

  assert.equal(request.url, "https://backboard.railway.com/graphql/v2");
  assert.equal(request.options.method, "POST");
  assert.equal(request.options.headers.authorization, "Bearer test-token-value");
  assert.match(request.body.query, /^query /);
  assert.doesNotMatch(request.body.query, /mutation|deploymentRemove/i);
  assert.deepEqual(request.body.variables.input, {
    projectId: TARGET.projectId,
    environmentId: TARGET.environmentId,
    serviceId: TARGET.serviceId,
  });
  assert.equal(report.result, "PASS");
  assert.equal(report.latestDeployment.status, "SUCCESS");
  assert.equal(report.latestDeployment.commit, "6cb1623792f5d4263f6b77aa4840bd023521c9f1");
  assert.equal(report.mutationsAttempted, false);
  assert.equal(report.migrationAttempted, false);
});

test("fails closed when the secret is missing", async () => {
  await assert.rejects(
    runDiagnostic({ token: "", fetchImpl: async () => { throw new Error("must not call network"); } }),
    /RAILWAY_TOKEN is unavailable/,
  );
});

test("reports HTTP authorization failures without exposing credentials or response bodies", async () => {
  await assert.rejects(
    runDiagnostic({
      token: "do-not-print-this",
      fetchImpl: async () => response({ ok: false, status: 403 }),
    }),
    (error) => {
      assert.match(error.message, /HTTP 403/);
      assert.doesNotMatch(error.message, /do-not-print-this/);
      return true;
    },
  );
});

test("reports GraphQL Not Authorized errors with bounded safe detail", async () => {
  await assert.rejects(
    runDiagnostic({
      token: "do-not-print-this",
      fetchImpl: async () => response({
        payload: {
          errors: [{
            message: "Not Authorized",
            extensions: { code: "INTERNAL_SERVER_ERROR" },
          }],
        },
      }),
    }),
    /code=INTERNAL_SERVER_ERROR message=Not Authorized/,
  );
});

test("fails when the token can query but cannot see target deployments", async () => {
  await assert.rejects(
    runDiagnostic({
      token: "test-token",
      fetchImpl: async () => response({ payload: { data: { deployments: { edges: [] } } } }),
    }),
    /no deployments were visible/,
  );
});
