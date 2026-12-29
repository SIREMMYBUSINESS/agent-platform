const API = "https://backboard.railway.com/graphql/v2";

const REQUIRED = {
  projectId: "0f05f0c4-d65b-4241-ae61-9df34932f86c",
  environmentId: "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed",
  serviceId: "b7c54fa2-7baa-41af-a1f4-384f5b4a6355",
};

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

function safeDiagnostic(value) {
  let text = String(value ?? "");
  const token = process.env.RAILWAY_TOKEN;
  if (token) text = text.split(token).join("[REDACTED]");
  return text
    .replace(/Bearer\s+[^\s"'<>]+/gi, "Bearer [REDACTED]")
    .replace(/(token|secret|password|authorization)(\s*[:=]\s*)[^\s,;]+/gi, "$1$2[REDACTED]")
    .slice(0, 1_200);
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
  const requestId =
    response.headers?.get?.("x-railway-request-id") ??
    response.headers?.get?.("x-request-id") ??
    response.headers?.get?.("traceparent") ??
    null;
  const trace = requestId ? ` request_id=${safeDiagnostic(requestId)}` : "";
  if (!response.ok) {
    let body = "";
    try { body = await response.text(); } catch {}
    throw new Error(
      `Railway GraphQL HTTP failure status=${response.status}${trace} body=${safeDiagnostic(body) || "[empty]"}`,
    );
  }
  let payload;
  try {
    payload = await response.json();
  } catch (error) {
    throw new Error(`Railway GraphQL returned invalid JSON${trace}: ${safeDiagnostic(error?.message)}`);
  }
  if (payload.errors?.length) {
    const details = payload.errors.map((item) => {
      const code = item.extensions?.code ?? item.extensions?.errorCode ?? "unspecified";
      return `code=${safeDiagnostic(code)} message=${safeDiagnostic(item.message)}`;
    }).join(" | ");
    throw new Error(`Railway GraphQL error(s)${trace}: ${details}`);
  }
  if (!payload.data) {
    throw new Error(`Railway GraphQL response omitted data${trace}.`);
  }
  return payload.data;
}

/**
 * Removes exactly the active, SHA-pinned combined API/worker deployment.
 * This intentionally causes API downtime. The operator must either attest
 * upstream/provider drain or explicitly waive that evidence; a waiver is
 * recorded and is never represented as proof that work was drained.
 * Completion is accepted only after Railway reports REMOVED,
 * deploymentStopped=true, and every returned instance STOPPED.
 */
export async function stopAndVerify({
  deploymentId,
  expectedCommit,
  confirmUpstreamWorkDrained = process.env.CONFIRM_UPSTREAM_WORK_DRAINED === "true",
  waiveUpstreamWorkDrain = process.env.WAIVE_UPSTREAM_WORK_DRAIN === "true",
  authorizeStop = process.env.AUTHORIZE_APP_WORKER_STOP === "true",
  fetchImpl = fetch,
  wait = sleep,
  timeoutMs = 180_000,
}) {
  assert(/^[0-9a-f-]{36}$/.test(deploymentId ?? ""), "A canonical deployment UUID is required.");
  assert(/^[0-9a-f]{40}$/.test(expectedCommit ?? ""), "A full release commit SHA is required.");
  assert(
    confirmUpstreamWorkDrained !== waiveUpstreamWorkDrain,
    "Provide exactly one of upstream/provider drain confirmation or explicit operator waiver.",
  );
  assert(authorizeStop === true, "Explicit authorization to stop the combined API/worker deployment is required.");

  const activeQuery = `query ActiveDeployment($input: DeploymentListInput!) {
    deployments(input: $input, first: 1) {
      edges { node { id status meta } }
    }
  }`;
  const input = {
    projectId: REQUIRED.projectId,
    environmentId: REQUIRED.environmentId,
    serviceId: REQUIRED.serviceId,
    // DeploymentStatusInput does not expose successfulOnly. Fetch the newest
    // deployment for this exact service and enforce SUCCESS + SHA below.
  };
  const activeData = await graphql(activeQuery, { input }, fetchImpl);
  const active = activeData.deployments?.edges?.[0]?.node;
  assert(active, "No active successful deployment was returned for the target service.");
  assert(active.id === deploymentId, "The supplied deployment ID is not the current active deployment.");
  assert(active.status === "SUCCESS", "The target deployment is not in SUCCESS state.");
  assert(releaseSha(active.meta) === expectedCommit, "The active deployment commit does not match the explicitly supplied release SHA.");

  const detailQuery = `query DeploymentBeforeStop($id: String!) {
    deployment(id: $id) { id status meta canRollback }
  }`;
  const detailData = await graphql(detailQuery, { id: deploymentId }, fetchImpl);
  const detail = detailData.deployment;
  assert(detail?.id === deploymentId, "Railway did not return the exact target deployment.");
  assert(detail.status === "SUCCESS", "Target deployment changed state before stop authorization.");
  assert(detail.canRollback === true, "The exact deployment is not rollback-eligible; refusing to stop the only API deployment.");
  assert(releaseSha(detail.meta) === expectedCommit, "Target deployment metadata changed before stop authorization.");

  // Railway documents deploymentRemove as the action that stops a running
  // deployment and transitions it through REMOVING to terminal REMOVED.
  const removeMutation = `mutation RemoveExactDeployment($id: String!) {
    deploymentRemove(id: $id)
  }`;
  const removeData = await graphql(removeMutation, { id: deploymentId }, fetchImpl);
  assert(removeData.deploymentRemove === true, "Railway did not confirm removal of the exact deployment.");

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
      return {
        deployment_id: deploymentId,
        release_commit: expectedCommit,
        status: last.status,
        deployment_stopped: last.deploymentStopped,
        instances: instances.map(({ id, status }) => ({ id, status })),
        api_downtime_expected: true,
        upstream_work_drain:
          waiveUpstreamWorkDrain ? "WAIVED_BY_OPERATOR_NOT_VERIFIED" : "OPERATOR_ATTESTED_DRAINED",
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
    // Preserve actionable Railway diagnostics while redacting credentials.
    console.error(
      `PRODUCTION_QUIESCENCE=FAIL error_type=${error?.constructor?.name ?? "Error"} message=${safeDiagnostic(error?.message ?? "unknown failure")}`,
    );
    process.exitCode = 1;
  }
}
