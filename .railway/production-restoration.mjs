const API = "https://backboard.railway.com/graphql/v2";
const PROJECT_ID = "0f05f0c4-d65b-4241-ae61-9df34932f86c";
const ENVIRONMENT_ID = "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed";
const SERVICE_ID = "b7c54fa2-7baa-41af-a1f4-384f5b4a6355";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Keep production rollback disabled until the Railway mutation contract and
// live rollback semantics are independently validated.
const RAILWAY_ROLLBACK_MUTATION_ENABLED = false;

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function graphql(query, variables, fetchImpl = fetch) {
  const token = process.env.RAILWAY_TOKEN;
  assert(token, "RAILWAY_TOKEN is unavailable.");
  const response = await fetchImpl(API, {
    method: "POST",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify({ query, variables }),
    signal: AbortSignal.timeout(20_000),
  });
  assert(response.ok, `Railway GraphQL HTTP request failed: ${response.status}.`);
  const payload = await response.json();
  assert(!payload.errors?.length && payload.data, "Railway GraphQL request failed.");
  return payload.data;
}

export async function restoreExactDeployment({ deploymentId, expectedCommit, fetchImpl = fetch, wait = sleep, timeoutMs = 300_000 }) {
  assert(/^[0-9a-f-]{36}$/.test(deploymentId ?? ""), "A canonical deployment UUID is required.");
  assert(/^[0-9a-f]{40}$/.test(expectedCommit ?? ""), "A full release commit SHA is required.");

  const membershipQuery = `query FindRecordedDeployment($input: DeploymentListInput!) {
    deployments(input: $input, first: 100) {
      edges { node { id status meta } }
    }
  }`;
  const membership = await graphql(membershipQuery, {
    input: { projectId: PROJECT_ID, environmentId: ENVIRONMENT_ID, serviceId: SERVICE_ID },
  }, fetchImpl);
  const target = membership.deployments?.edges?.map((edge) => edge.node)
    .find((deployment) => deployment.id === deploymentId);
  assert(target?.id === deploymentId, "The recorded deployment is not in the exact production service history.");
  assert(target.status === "REMOVED", "Restoration target must be the exact removed deployment.");
  let meta = target.meta;
  if (typeof meta === "string") {
    try { meta = JSON.parse(meta); } catch { meta = null; }
  }
  const sha = meta?.commitHash ?? meta?.commitSha ?? meta?.commit_hash;
  assert(sha === expectedCommit, "Restoration target commit does not match the recorded production release.");

  const inspect = `query InspectRollbackTarget($id: String!) {
    deployment(id: $id) { id status canRollback }
  }`;
  const data = await graphql(inspect, { id: deploymentId }, fetchImpl);
  const detail = data.deployment;
  assert(detail?.id === deploymentId && detail.status === "REMOVED", "Railway did not return the exact removed restoration target.");
  assert(detail.canRollback === true, "Railway does not currently permit rollback to this exact deployment.");

  assert(
    RAILWAY_ROLLBACK_MUTATION_ENABLED,
    "Production rollback is disabled pending independent validation of Railway rollback mutation semantics and recovery eligibility.",
  );

  const mutation = `mutation RollbackExactDeployment($id: String!) {
    deploymentRollback(id: $id) { id status }
  }`;
  const result = await graphql(mutation, { id: deploymentId }, fetchImpl);
  const created = result.deploymentRollback;
  assert(created?.id && created.status, "Railway did not return the restoration deployment identity.");

  const poll = `query RestoredDeployment($id: String!) {
    deployment(id: $id) { id status }
  }`;
  const deadline = Date.now() + timeoutMs;
  let status = created.status;
  while (Date.now() < deadline) {
    const state = await graphql(poll, { id: created.id }, fetchImpl);
    assert(state.deployment?.id === created.id, "Restoration verification returned a different deployment.");
    status = state.deployment.status;
    if (status === "SUCCESS") break;
    if (["FAILED", "CRASHED", "REMOVED"].includes(status)) {
      throw new Error(`Restoration entered terminal failure state: ${status}.`);
    }
    await wait(5_000);
  }
  assert(status === "SUCCESS", "Timed out waiting for the restored Railway deployment to become SUCCESS.");

  const origin = process.env.PRODUCTION_HEALTH_ORIGIN;
  assert(origin === "https://agent-platform-deployment.up.railway.app", "Production health origin must match the reviewed service.");
  const healthChecks = [
    { path: "/health", predicate: (body) => body.status === "ok" },
    { path: "/ready", predicate: (body) => body.status === "ready" },
    {
      path: "/health/components",
      predicate: (body) => body.status === "healthy" &&
        body.components?.database === "healthy" &&
        body.components?.worker === "healthy",
    },
  ];
  const healthResults = [];
  for (const check of healthChecks) {
    const response = await fetchImpl(`${origin}${check.path}`, {
      signal: AbortSignal.timeout(15_000),
    });
    assert(response.ok, `Restored service ${check.path} check failed: HTTP ${response.status}.`);
    const body = await response.json();
    assert(check.predicate(body), `Restored service ${check.path} returned an unhealthy response.`);
    healthResults.push({ path: check.path, status: response.status, healthy: true });
  }

  return {
    rollback_target_deployment_id: deploymentId,
    restored_deployment_id: created.id,
    release_commit: expectedCommit,
    deployment_status: status,
    health_checks: healthResults,
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  if (process.env.AUTHORIZE_PRODUCTION_RESTORATION !== "true") {
    console.error("PRODUCTION_RESTORATION=FAIL authorization gate is false");
    process.exit(1);
  }
  try {
    const report = await restoreExactDeployment({
      deploymentId: process.env.PRODUCTION_DEPLOYMENT_ID,
      expectedCommit: process.env.RELEASE_COMMIT,
    });
    console.log(JSON.stringify(report, null, 2));
    console.log("PRODUCTION_RESTORATION=PASS");
  } catch (error) {
    console.error(`PRODUCTION_RESTORATION=FAIL error_type=${error?.constructor?.name ?? "Error"}`);
    process.exitCode = 1;
  }
}
