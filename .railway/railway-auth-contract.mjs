export const PRODUCTION_PROJECT_ID = "0f05f0c4-d65b-4241-ae61-9df34932f86c";
export const PRODUCTION_ENVIRONMENT_ID = "b5878aaf-6cf0-4c5f-8d50-4c89e485cbed";

/**
 * Validate the environment contract for account/workspace-token consumers.
 * Railway CLI and the Sandbox SDK prefer RAILWAY_TOKEN when both variables
 * are present, so reject that ambiguity rather than silently using the wrong
 * credential convention.
 */
export function assertWorkspaceTokenEnvironment(env = process.env) {
  if (typeof env.RAILWAY_API_TOKEN !== "string" || env.RAILWAY_API_TOKEN.length === 0) {
    throw new Error("RAILWAY_API_TOKEN is required for the Railway workspace token.");
  }
  if (typeof env.RAILWAY_TOKEN === "string" && env.RAILWAY_TOKEN.length > 0) {
    throw new Error("RAILWAY_TOKEN must be unset for workspace-token CLI/SDK operations.");
  }
  if (env.RAILWAY_PROJECT_ID !== PRODUCTION_PROJECT_ID) {
    throw new Error("RAILWAY_PROJECT_ID must identify the exact production project.");
  }
  if (env.RAILWAY_ENVIRONMENT_ID !== PRODUCTION_ENVIRONMENT_ID) {
    throw new Error("RAILWAY_ENVIRONMENT_ID must identify the exact production deployment environment.");
  }
}

export function hasRailwayProjectToken(env = process.env) {
  return typeof env.RAILWAY_PROJECT_TOKEN === "string" && env.RAILWAY_PROJECT_TOKEN.length > 0;
}
