const API = "https://backboard.railway.com/graphql/v2";

const REQUIRED = {
  projectId: "0f05f0c4-d65b-4241-ae61-9df34932f86c",
  environmentId: "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed",
  serviceId: "b7c54fa2-7baa-41af-a1f4-384f5b4a6355",
};

const RETRY_DELAYS_MS = [250, 750, 1_500];
const REQUEST_TIMEOUT_MS = 20_000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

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

function safe(value) {
  let output = String(value ?? "");
  const token = process.env.RAILWAY_TOKEN;
  if (token) output = output.split(token).join("[REDACTED]");
  return output
    .replace(/Bearer\s+[^\s"'<>]+/gi, "Bearer [REDACTED]")
    .replace(/(token|secret|password|authorization)(\s*[:=]\s*)[^\s,;]+/gi, "$1$2[REDACTED]")
    .slice(0, 1_200);
}

function diagnostic(phase, error) {
  const wrapped = new Error(
    `phase=${phase} error_type=${error?.name ?? "Error"} message=${safe(error?.message ?? error)}`,
  );
  wrapped.retryable = error?.name === "TimeoutError" ||
    error?.name === "AbortError" ||
    error instanceof TypeError ||
    error?.retryable === true;
  return wrapped;
}

async function graphql(query, variables, fetchImpl, phase) {
  const token = process.env.RAILWAY_TOKEN;
  assert(token, "RAILWAY_TOKEN is unavailable.");
  let response;
  try {
    response = await fetchImpl(API, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify({ query, variables }),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch (error) {
    throw diagnostic(phase, error);
  }

  if (!response.ok) {
    let body = "";
    try { body = await response.text(); } catch {}
    const error = new Error(`Railway GraphQL HTTP status=${response.status} body=${safe(body)}`);
    error.retryable = response.status === 408 || response.status === 429 || response.status >= 500;
    throw diagnostic(phase, error);
  }

  let payload;
  try {
    payload = await response.json();
  } catch (error) {
    throw diagnostic(phase, new Error(`Invalid Railway GraphQL JSON: ${safe(error?.message)}`));
  }
  if (payload.errors?.length) {
    const error = new Error(payload.errors.map((item) =>
      `code=${safe(item.extensions?.code ?? item.extensions?.errorCode ?? "unspecified")} message=${safe(item.message)}`,
    ).join(" | "));
    error.retryable = payload.errors.some((item) =>
      ["INTERNAL_SERVER_ERROR", "SERVICE_UNAVAILABLE", "RATE_LIMITED", "TIMEOUT"]
        .includes(item.extensions?.code ?? item.extensions?.errorCode),
    );
    throw diagnostic(phase, error);
  }
  if (!payload.data) throw diagnostic(phase, new Error("Railway GraphQL response omitted data."));
  return payload.data;
}

// This helper is used only with GraphQL query operations. No mutation is defined
// or called anywhere in this read-only verifier.
async function readOnlyQuery(query, variables, fetchImpl, phase, wait) {
  let lastError;
  for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt += 1) {
    try {
      return await graphql(query, variables, fetchImpl, phase);
    } catch (error) {
      lastError = error;
      if (!error.retryable || attempt === RETRY_DELAYS_MS.length) break;
      await wait(RETRY_DELAYS_MS[attempt]);
    }
  }
  throw lastError;
}

const ACTIVE_QUERY = `query ActiveDeployment($input: DeploymentListInput!) {
  deployments(input: $input, first: 1) {
    edges { node { id status meta } }
  }
}`;

const INSTANCE_QUERY = `query ReadDeploymentInstances($id: String!) {
  deployment(id: $id) {
    id
    status
    deploymentStopped
    meta
    instances { id status }
  }
}`;

export async function inspectProductionDeployment({
  deploymentId,
  expectedCommit,
  fetchImpl = fetch,
  wait = sleep,
}) {
  assert(/^[0-9a-f-]{36}$/.test(deploymentId ?? ""), "A canonical deployment UUID is required.");
  assert(/^[0-9a-f]{40}$/.test(expectedCommit ?? ""), "A full release commit SHA is required.");

  const input = {
    projectId: REQUIRED.projectId,
    environmentId: REQUIRED.environmentId,
    serviceId: REQUIRED.serviceId,
  };
  const activeData = await readOnlyQuery(
    ACTIVE_QUERY, { input }, fetchImpl, "active_deployment_identity", wait,
  );
  const active = activeData.deployments?.edges?.[0]?.node;
  assert(active, "No current deployment was returned for the production API service.");
  assert(active.id === deploymentId, "The supplied deployment ID is not the current API deployment.");
  // The inspected deployment may already be REMOVED after an earlier stop request.
  // Identity and release SHA are the binding checks; the detailed state below
  // determines whether the stop gate is actually satisfied.
  assert(releaseSha(active.meta) === expectedCommit, "Current API deployment SHA does not match the supplied release SHA.");

  const detailData = await readOnlyQuery(
    INSTANCE_QUERY, { id: deploymentId }, fetchImpl, "deployment_instance_inventory", wait,
  );
  const deployment = detailData.deployment;
  assert(deployment?.id === deploymentId, "Railway did not return the exact deployment ID.");
  assert(releaseSha(deployment.meta) === expectedCommit, "Deployment detail SHA does not match the supplied release SHA.");
  assert(Array.isArray(deployment.instances), "Railway omitted the deployment instance inventory.");

  const instances = deployment.instances.map((instance) => ({
    id: typeof instance?.id === "string" ? instance.id : null,
    status: typeof instance?.status === "string" ? instance.status : "UNKNOWN",
  }));
  const allInstancesStopped = instances.length > 0 &&
    instances.every((instance) => instance.id && instance.status === "STOPPED");
  const anyInstanceRunning = instances.some((instance) =>
    ["RUNNING", "STARTING", "DEPLOYING"].includes(instance.status),
  );

  return {
    mode: "READ_ONLY",
    deployment_id: deployment.id,
    release_commit: expectedCommit,
    deployment_status: deployment.status,
    deployment_stopped: deployment.deploymentStopped === true,
    instance_count: instances.length,
    instances,
    all_instances_explicitly_stopped: allInstancesStopped,
    any_instance_running_or_starting: anyInstanceRunning,
    stop_gate_satisfied: deployment.status === "REMOVED" &&
      deployment.deploymentStopped === true && allInstancesStopped,
    mutation_requests: 0,
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  try {
    const report = await inspectProductionDeployment({
      deploymentId: process.env.PRODUCTION_DEPLOYMENT_ID,
      expectedCommit: process.env.RELEASE_COMMIT,
    });
    console.log(JSON.stringify(report, null, 2));
    console.log("PRODUCTION_INSTANCE_INSPECTION=PASS");
  } catch (error) {
    console.error(`PRODUCTION_INSTANCE_INSPECTION=FAIL ${safe(error?.message ?? "unknown failure")}`);
    process.exitCode = 1;
  }
}
