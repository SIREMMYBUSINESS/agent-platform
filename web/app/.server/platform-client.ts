// Server-only client for the Agent Platform API. Used from route loaders and
// actions only; the workspace API key never reaches browser code.

const API_BASE = (import.meta.env.VITE_PLATFORM_API_URL || "").replace(/\/$/, "");

export type PlatformRequestKind = "not_configured" | "connection" | "redirected" | "invalid_response";

export class PlatformApiError extends Error {
  constructor(readonly path: string, readonly status: number, detail?: string) {
    super(detail || "Request failed (" + status + ").");
    this.name = "PlatformApiError";
  }
}

export class PlatformRequestError extends Error {
  constructor(readonly path: string, readonly kind: PlatformRequestKind, readonly detail = "") {
    super(kind === "not_configured" ? "The platform API is not configured for this environment." : kind);
    this.name = "PlatformRequestError";
  }
}

export function platformApiBase(): string {
  return API_BASE;
}

function safeFetchErrorCode(error: unknown): string {
  if (error && typeof error === "object") {
    const cause = "cause" in error ? error.cause : undefined;
    if (cause && typeof cause === "object" && "code" in cause && typeof cause.code === "string" && /^[A-Za-z0-9_-]{1,40}$/.test(cause.code)) {
      return cause.code;
    }
    if ("name" in error && typeof error.name === "string" && /^[A-Za-z]+$/.test(error.name)) {
      return error.name;
    }
  }
  return "unknown";
}

/**
 * Authenticated fetch to the Agent Platform API, returning the raw Response.
 * - Sends the workspace API key as a Bearer token (ap_ key, unchanged auth model).
 * - Rejects any final response served from a different origin, since fetch strips
 *   Authorization on cross-origin redirects but the response would still be untrusted.
 * Throws PlatformRequestError for "not_configured", "connection" and "redirected".
 * Used directly by pass-through proxies that forward the upstream status and body.
 */
export async function platformFetch(
  path: string,
  apiKey: string,
  method = "GET",
  body?: unknown,
): Promise<Response> {
  const endpoint = path.split("?")[0];
  if (!API_BASE) throw new PlatformRequestError(endpoint, "not_configured");
  const hasBody = body !== undefined;
  let response: Response;
  try {
    response = await fetch(API_BASE + path, {
      method,
      headers: {
        Authorization: "Bearer " + apiKey,
        Accept: "application/json",
        ...(hasBody ? { "Content-Type": "application/json" } : {}),
      },
      ...(hasBody ? { body: JSON.stringify(body) } : {}),
      // Render can issue canonical redirects; the origin check below guards them.
      redirect: "follow",
    });
  } catch (error) {
    const detail = safeFetchErrorCode(error);
    console.warn("Platform API request failed", { path: endpoint, errorCode: detail });
    throw new PlatformRequestError(endpoint, "connection", detail);
  }
  if (response.url && new URL(response.url).origin !== new URL(API_BASE).origin) {
    throw new PlatformRequestError(endpoint, "redirected", new URL(response.url).host);
  }
  return response;
}

/**
 * Authenticated JSON request to the Agent Platform API.
 * - Error responses: parses `detail` leniently and throws PlatformApiError.
 * - Success responses: must be JSON, otherwise PlatformRequestError("invalid_response").
 */
export async function platformRequest<T>(
  path: string,
  apiKey: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const endpoint = path.split("?")[0];
  const response = await platformFetch(path, apiKey, method, body);
  if (!response.ok) {
    const payload = (await response.json().catch(() => ({}))) as { detail?: unknown };
    throw new PlatformApiError(endpoint, response.status, typeof payload.detail === "string" ? payload.detail : undefined);
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new PlatformRequestError(endpoint, "invalid_response");
  }
}
