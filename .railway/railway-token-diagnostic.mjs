import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const API = "https://backboard.railway.com/graphql/v2";

export const TARGET = Object.freeze({
  projectId: "0f05f0c4-d65b-4241-ae61-9df34932f86c",
  environmentId: "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed",
  serviceId: "b7c54fa2-7baa-41af-a1f4-384f5b4a6355",
});

const QUERY = `query RailwayTokenReadOnlyDiagnostic($input: DeploymentListInput!) {
  deployments(input: $input, first: 5) {
    edges {
      node {
        id
        status
        createdAt
        meta
      }
    }
  }
}`;

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function safeText(value, token) {
  return String(value ?? "")
    .split(token || "\u0000").join("[REDACTED]")
    .replace(/Bearer\\s+[^\\s"'<>]+/gi, "Bearer [REDACTED]")
    .replace(/(token|secret|password|authorization)(\\s*[:=]\\s*)[^\\s,;]+/gi, "$1$2[REDACTED]")
    .replace(/[\\r\\n]+/g, " ")
    .slice(0, 500);
}

function commitFromMeta(meta) {
  let value = meta;
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { return null; }
  }
  if (!value || typeof value !== "object") return null;
  const candidate = value.commitHash ?? value.commitSha ?? value.commit_hash;
  return typeof candidate === "string" && /^[0-9a-f]{7,40}$/i.test(candidate)
    ? candidate
    : null;
}

export async function runDiagnostic({
  token = process.env.RAILWAY_TOKEN,
  fetchImpl = fetch,
} = {}) {
  assert(typeof token === "string" && token.length > 0, "RAILWAY_TOKEN is unavailable.");
  const response = await fetchImpl(API, {
    method: "POST",
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
    },
    body: JSON.stringify({
      query: QUERY,
      variables: {
        input: {
          projectId: TARGET.projectId,
          environmentId: TARGET.environmentId,
          serviceId: TARGET.serviceId,
        },
      },
    }),
    signal: AbortSignal.timeout(20_000),
  });

  if (!response.ok) {
    throw new Error(`Railway read-only GraphQL request failed with HTTP ${response.status}.`);
  }

  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new Error("Railway returned a non-JSON response to the read-only diagnostic.");
  }

  if (Array.isArray(payload.errors) && payload.errors.length > 0) {
    const details = payload.errors.map((item) => {
      const code = safeText(item?.extensions?.code ?? item?.extensions?.errorCode ?? "unspecified", token);
      const message = safeText(item?.message ?? "Unknown GraphQL error", token);
      return `code=${code} message=${message}`;
    }).join(" | ");
    throw new Error(`Railway GraphQL authorization/query error: ${details}`);
  }

  const edges = payload?.data?.deployments?.edges;
  assert(Array.isArray(edges), "Railway response omitted the filtered deployments connection.");
  const deployments = edges
    .map((edge) => edge?.node)
    .filter((node) => node && typeof node.id === "string" && typeof node.status === "string");
  assert(deployments.length > 0, "Token was accepted, but no deployments were visible for the configured production project/environment/service.");

  const latest = deployments[0];
  return {
    result: "PASS",
    operation: "read-only deployment listing",
    projectId: TARGET.projectId,
    environmentId: TARGET.environmentId,
    serviceId: TARGET.serviceId,
    visibleDeployments: deployments.length,
    latestDeployment: {
      id: latest.id,
      status: latest.status,
      createdAt: latest.createdAt ?? null,
      commit: commitFromMeta(latest.meta),
    },
    mutationsAttempted: false,
    migrationAttempted: false,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    const report = await runDiagnostic();
    console.log(JSON.stringify(report, null, 2));
    console.log("RAILWAY_TOKEN_READ_ONLY_DIAGNOSTIC=PASS");
  } catch (error) {
    // Deliberately print only a bounded, credential-redacted message. Never
    // print request headers, request bodies, raw response bodies, or the token.
    console.error(`RAILWAY_TOKEN_READ_ONLY_DIAGNOSTIC=FAIL message=${safeText(error?.message, process.env.RAILWAY_TOKEN)}`);
    process.exitCode = 1;
  }
}
