const API = "https://backboard.railway.com/graphql/v2";

const REQUIRED = {
  projectId: "0f05f0c4-d65b-4241-ae61-9df34932f86c",
  environmentId: "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed",
  serviceId: "b7c54fa2-7baa-41af-a1f4-384f5b4a6355",
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Keep production mutation disabled until the Railway GraphQL mutation and
// resulting deployment/instance state contract is validated independently.
const RAILWAY_DEPLOYMENT_MUTATIONS_ENABLED = false;

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function releaseSha(meta) {
  let value = meta;
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { return null; }
  }
  if (!value || typeof value !== "object") return null;
  return value.commitHash ?? value.commitSha ?? value.commit_hash ?? null;
}

async function graphql(query, variables, fetchImpl = fetch) {
  const token = process.env.RAILWAY_TOKEN;
  assert(token, "RAILWAY_TOKEN is unavailable.");
  const response = await fetchImpl(API, {
    method: "POST",
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
    },
    body: JSON.stringify({ query, variables }),
    signal: AbortSignal.timeout(20_000),
  });
  assert(response.ok, `Railway GraphQL HTTP request failed: ${response.status}.`);
  const payload = await response.json();
  assert(!payload.errors?.length, "Railway GraphQL returned an error.");
  assert(payload.data, "Railway GraphQL response omitted data.");
  return payload.data;
}

export async function stopAndVerify({
  deploymentId,
  expectedCommit,
  fetchImpl = fetch,
  wait = sleep,
  timeoutMs = 180_000,
}) {
  assert(/^[0-9a-f-]{36}$/.test(deploymentId ?? ""), "A canonical deployment UUID is required.");
  assert(/^[0-9a-f]{40}$/.test(expectedCommit ?? ""), "A full release commit SHA is required.");

  const activeQuery = `query ActiveDeployment($input: DeploymentListInput!) {
    deployments(input: $input, first: 1) {
      edges { node { id status meta } }
    }
  }`;
  const activeData = await graphql(activeQuery, {
    input: {
      projectId: REQUIRED.projectId,
      environmentId: REQUIRED.environmentId,
      serviceId: REQUIRED.serviceId,
      status: { successfulOnly: true },
    },
  }, fetchImpl);
  const active = activeData.deployments?.edges?.[0]?.node;
  assert(active, "No active successful deployment was returned for the target service.");
  assert(active.id === deploymentId, "The supplied deployment ID is not the current active deployment.");
  assert(active.status === "SUCCESS", "The target deployment is not in SUCCESS state.");
  assert(releaseSha(active.meta) === expectedCommit, "The active deployment commit does not match the explicitly supplied release SHA.");

  const detailQuery = `query DeploymentBeforeStop($id: String!) {
    deployment(id: $id) { id status canRollback meta }
  }`;
  const detailData = await graphql(detailQuery, { id: deploymentId }, fetchImpl);
  const detail = detailData.deployment;
  assert(detail?.id === deploymentId, "Railway did not return the exact target deployment.");
  assert(detail.status === "SUCCESS", "Target deployment changed state before stop authorization.");
  assert(releaseSha(detail.meta) === expectedCommit, "Target deployment metadata changed before stop authorization.");

  assert(
    RAILWAY_DEPLOYMENT_MUTATIONS_ENABLED,
    "Production deployment removal is disabled pending independent validation of the Railway GraphQL mutation contract and safe drain procedure.",
  );

  const removeMutation = `mutation RemoveExactDeployment($id: String!) {
    deploymentRemove(id: $id)
  }`;
  const removeData = await graphql(removeMutation, { id: deploymentId }, fetchImpl);
  assert(removeData.deploymentRemove === true, "Railway did not confirm deployment removal.");

  const verifyQuery = `query VerifyStoppedDeployment($id: String!) {
    deployment(id: $id) {
      id
      status
      deploymentStopped
      instances { id status }
    }
  }`;

  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    const data = await graphql(verifyQuery, { id: deploymentId }, fetchImpl);
    last = data.deployment;
    assert(last?.id === deploymentId, "Stopped-deployment verification returned a different deployment.");
    const instances = last.instances;
    const allInstancesStopped =
      Array.isArray(instances) &&
      instances.length > 0 &&
      instances.every((instance) => instance.status === "STOPPED");
    if (
      last.status === "REMOVED" &&
      last.deploymentStopped === true &&
      allInstancesStopped
    ) {
      const latestData = await graphql(activeQuery, {
        input: {
          projectId: REQUIRED.projectId,
          environmentId: REQUIRED.environmentId,
          serviceId: REQUIRED.serviceId,
          status: { successfulOnly: true },
        },
      }, fetchImpl);
      const latest = latestData.deployments?.edges?.[0]?.node ?? null;
      assert(!latest || latest.id !== deploymentId, "The removed deployment is still reported as active.");
      assert(!latest || latest.status !== "SUCCESS", "A successful deployment is still active after quiescence.");
      return {
        deployment_id: deploymentId,
        release_commit: expectedCommit,
        status: last.status,
        deployment_stopped: last.deploymentStopped,
        instances: instances.map(({ id, status }) => ({ id, status })),
        active_successful_deployment: latest?.id ?? null,
      };
    }
    await wait(5_000);
  }
  throw new Error(
    `Timed out waiting for authoritative stop verification (status=${last?.status ?? "unknown"}).`,
  );
}

if (import.meta.url === `file://${process.argv[1]}`) {
  try {
    const report = await stopAndVerify({
      deploymentId: process.env.PRODUCTION_DEPLOYMENT_ID,
      expectedCommit: process.env.RELEASE_COMMIT,
    });
    console.log(JSON.stringify(report, null, 2));
    console.log("PRODUCTION_QUIESCENCE=PASS");
  } catch (error) {
    console.error(`PRODUCTION_QUIESCENCE=FAIL error_type=${error?.constructor?.name ?? "Error"}`);
    process.exitCode = 1;
  }
}
