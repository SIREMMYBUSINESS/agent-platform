const API = "https://backboard.railway.com/graphql/v2";

const REQUIRED = {
  projectId: "0f05f0c4-d65b-4241-ae61-9df34932f86c",
  environmentId: "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed",
  serviceId: "b7c54fa2-7baa-41af-a1f4-384f5b4a6355",
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const READ_RETRY_DELAYS_MS = [250, 750, 1_500];
const REQUEST_TIMEOUT_MS = 20_000;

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

function phaseError(phase, error, retryable = false) {
  const name = error?.name ?? "Error";
  const message = safeDiagnostic(error?.message ?? error ?? "unknown failure");
  const wrapped = new Error(`phase=${phase} error_type=${name} message=${message}`);
  wrapped.cause = error;
  wrapped.phase = phase;
  wrapped.retryable = retryable;
  return wrapped;
}

async function graphql(query, variables, fetchImpl = fetch, phase = "unspecified") {
  const token = process.env.RAILWAY_TOKEN;
  assert(token, "RAILWAY_TOKEN is unavailable.");
  let response;
  try {
    response = await fetchImpl(API, {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({ query, variables }),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch (error) {
    throw phaseError(phase, error, error?.name === "TimeoutError" || error?.name === "AbortError" || error instanceof TypeError);
  }
  const requestId =
    response.headers?.get?.("x-railway-request-id") ??
    response.headers?.get?.("x-request-id") ??
    response.headers?.get?.("traceparent") ??
    null;
  const trace = requestId ? ` request_id=${safeDiagnostic(requestId)}` : "";
  if (!response.ok) {
    let body = "";
    try { body = await response.text(); } catch {}
    throw phaseError(phase, new Error(
      `Railway GraphQL HTTP failure status=${response.status}${trace} body=${safeDiagnostic(body) || "[empty]"}`,
    ), response.status === 408 || response.status === 429 || response.status >= 500);
  }
  let payload;
  try {
    payload = await response.json();
  } catch (error) {
    throw phaseError(phase, new Error(`Railway GraphQL returned invalid JSON${trace}: ${safeDiagnostic(error?.message)}`));
  }
  if (payload.errors?.length) {
    const details = payload.errors.map((item) => {
      const code = item.extensions?.code ?? item.extensions?.errorCode ?? "unspecified";
      return `code=${safeDiagnostic(code)} message=${safeDiagnostic(item.message)}`;
    }).join(" | ");
    const retryable = payload.errors.some((item) => ["INTERNAL_SERVER_ERROR", "SERVICE_UNAVAILABLE", "RATE_LIMITED", "TIMEOUT"].includes(item.extensions?.code ?? item.extensions?.errorCode));
    throw phaseError(phase, new Error(`Railway GraphQL error(s)${trace}: ${details}`), retryable);
  }
  if (!payload.data) {
    throw phaseError(phase, new Error(`Railway GraphQL response omitted data${trace}.`));
  }
  return payload.data;
}

// Retries are deliberately restricted to idempotent, read-only GraphQL queries.
// Mutations must never be passed through this helper.
async function readOnlyWithRetry(query, variables, fetchImpl, phase, wait = sleep) {
  let lastError;
  for (let attempt = 0; attempt <= READ_RETRY_DELAYS_MS.length; attempt += 1) {
    try {
      return await graphql(query, variables, fetchImpl, phase);
    } catch (error) {
      lastError = error;
      if (!error?.retryable || attempt === READ_RETRY_DELAYS_MS.length) break;
      await wait(READ_RETRY_DELAYS_MS[attempt]);
    }
  }
  throw lastError;
}

const VERIFY_QUERY = `query VerifyStoppedDeployment($id: String!) {
  deployment(id: $id) {
    id
    status
    deploymentStopped
    instances { id status }
  }
}`;

function stoppedEvidence(deployment, deploymentId) {
  if (deployment?.id !== deploymentId) {
    return { stopped: false, reason: "deployment_identity_mismatch" };
  }
  const instances = deployment.instances;
  const allInstancesStopped =
    Array.isArray(instances) &&
    instances.length > 0 &&
    instances.every((instance) => instance?.id && instance.status === "STOPPED");
  return {
    stopped:
      deployment.status === "REMOVED" &&
      deployment.deploymentStopped === true &&
      allInstancesStopped,
    reason: !Array.isArray(instances) || instances.length === 0
      ? "instance_inventory_missing_or_empty"
      : instances.some((instance) => instance.status !== "STOPPED")
        ? "one_or_more_instances_not_stopped"
        : deployment.status !== "REMOVED" || deployment.deploymentStopped !== true
          ? "deployment_not_terminally_stopped"
          : "confirmed",
  };
}

async function verifyStopped({ deploymentId, fetchImpl, wait, timeoutMs, phase }) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  let lastReason = "no_read_result";
  while (Date.now() < deadline) {
    const data = await readOnlyWithRetry(
      VERIFY_QUERY, { id: deploymentId }, fetchImpl, phase, wait,
    );
    last = data.deployment;
    const evidence = stoppedEvidence(last, deploymentId);
    lastReason = evidence.reason;
    if (evidence.stopped) return last;
    await wait(Math.min(1_000, Math.max(0, deadline - Date.now())));
  }
  throw phaseError(phase, new Error(
    `Timed out waiting for authoritative stop verification; deployment_status=${last?.status ?? "unknown"} stop_evidence=${lastReason}; no further mutation was attempted`,
  ));
}

/**
 * Requests removal once for the exact active SHA-pinned deployment. If the
 * mutation response is ambiguous (including timeout), reconcile with bounded
 * read-only deployment/instance queries. Never repeat deploymentRemove.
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
  };
  const activeData = await readOnlyWithRetry(
    activeQuery, { input }, fetchImpl, "identity_check", wait,
  );
  const active = activeData.deployments?.edges?.[0]?.node;
  assert(active, "No active successful deployment was returned for the target service.");
  assert(active.id === deploymentId, "The supplied deployment ID is not the current active deployment.");
  assert(active.status === "SUCCESS", "The target deployment is not in SUCCESS state.");
  assert(releaseSha(active.meta) === expectedCommit, "The active deployment commit does not match the explicitly supplied release SHA.");

  const detailQuery = `query DeploymentBeforeStop($id: String!) {
    deployment(id: $id) { id status meta canRollback }
  }`;
  const detailData = await readOnlyWithRetry(
    detailQuery, { id: deploymentId }, fetchImpl, "pre_stop_identity_check", wait,
  );
  const detail = detailData.deployment;
  assert(detail?.id === deploymentId, "Railway did not return the exact target deployment.");
  assert(detail.status === "SUCCESS", "Target deployment changed state before stop authorization.");
  assert(detail.canRollback === true, "The exact deployment is not rollback-eligible; refusing to stop the only API deployment.");
  assert(releaseSha(detail.meta) === expectedCommit, "Target deployment metadata changed before stop authorization.");

  // The removal request is issued exactly once. A thrown error is ambiguous:
  // Railway may have accepted it before the client timed out.
  const removeMutation = `mutation RemoveExactDeployment($id: String!) {
    deploymentRemove(id: $id)
  }`;
  let mutationError = null;
  try {
    const removeData = await graphql(
      removeMutation, { id: deploymentId }, fetchImpl, "deployment_removal_request",
    );
    assert(removeData.deploymentRemove === true, "Railway did not confirm removal of the exact deployment.");
  } catch (error) {
    mutationError = error;
  }

  // Always reconcile independently of the mutation response. This is read-only
  // and is the only permitted recovery after an ambiguous mutation outcome.
  let stopped;
  try {
    stopped = await verifyStopped({
      deploymentId, fetchImpl, wait, timeoutMs,
      phase: mutationError ? "post_ambiguous_removal_reconciliation" : "post_removal_verification",
    });
  } catch (verificationError) {
    if (mutationError) {
      throw phaseError("ambiguous_removal_not_reconciled", new Error(
        `removal request outcome is unknown (${safeDiagnostic(mutationError.message)}); read-only reconciliation did not prove every instance STOPPED (${safeDiagnostic(verificationError.message)}); refusing to repeat deploymentRemove`,
      ));
    }
    throw verificationError;
  }

  return {
    deployment_id: deploymentId,
    release_commit: expectedCommit,
    status: stopped.status,
    deployment_stopped: stopped.deploymentStopped,
    instances: stopped.instances.map(({ id, status }) => ({ id, status })),
    api_downtime_expected: true,
    removal_request_outcome: mutationError ? "AMBIGUOUS_BUT_STOP_CONFIRMED_READ_ONLY" : "ACKNOWLEDGED",
    upstream_work_drain:
      waiveUpstreamWorkDrain ? "WAIVED_BY_OPERATOR_NOT_VERIFIED" : "OPERATOR_ATTESTED_DRAINED",
  };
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
    console.error(
      `PRODUCTION_QUIESCENCE=FAIL ${safeDiagnostic(error?.message ?? "unknown failure")}`,
    );
    process.exitCode = 1;
  }
}
