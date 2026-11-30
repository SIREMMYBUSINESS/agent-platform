import type { Route } from "./+types/api-staff-availability";
import { readSessionCredential } from "../.server/session";

const API_BASE = (import.meta.env.VITE_PLATFORM_API_URL || "").replace(/\/$/, "");
const BUSINESS_ID = "[A-Za-z0-9_-]{1,128}";
const UUID = "[0-9a-fA-F-]{36}";

function matchesOrigin(request: Request) {
  const origin = request.headers.get("Origin");
  return !!origin && origin === new URL(request.url).origin;
}

function allowedRequest(path: unknown, method: unknown): path is string {
  if (typeof path !== "string" || typeof method !== "string") return false;
  if (method === "GET") {
    return path === "/staff-availability/businesses"
      || new RegExp(`^/businesses/${BUSINESS_ID}/staff-availability$`).test(path)
      || new RegExp(`^/businesses/${BUSINESS_ID}/holidays$`).test(path)
      || new RegExp(`^/businesses/${BUSINESS_ID}/staff/${UUID}/time-off$`).test(path);
  }
  if (method === "PUT") {
    return new RegExp(`^/businesses/${BUSINESS_ID}/staff/${UUID}/availability$`).test(path);
  }
  if (method === "POST") {
    return new RegExp(`^/businesses/${BUSINESS_ID}/holidays$`).test(path)
      || new RegExp(`^/businesses/${BUSINESS_ID}/staff/${UUID}/time-off$`).test(path);
  }
  if (method === "DELETE") {
    return new RegExp(`^/businesses/${BUSINESS_ID}/holidays/${UUID}$`).test(path)
      || new RegExp(`^/businesses/${BUSINESS_ID}/staff/${UUID}/time-off/${UUID}$`).test(path);
  }
  return false;
}

export async function action({ request, context }: Route.ActionArgs) {
  if (request.method !== "POST") {
    return Response.json({ detail: "Use POST for workspace availability operations." }, { status: 405 });
  }
  if (!matchesOrigin(request)) {
    return Response.json({ detail: "Request origin could not be verified." }, { status: 403 });
  }
  const credential = await readSessionCredential(request, context.cloudflare.env.SESSION_ENCRYPTION_KEY);
  if (!credential) {
    return Response.json({ detail: "Your workspace session has expired. Sign in again." }, {
      status: 401, headers: { "Cache-Control": "private, no-store" },
    });
  }

  let input: { path?: unknown; method?: unknown; body?: unknown };
  try {
    const parsed: unknown = await request.json();
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return Response.json({ detail: "Invalid availability request." }, { status: 400 });
    }
    input = parsed as { path?: unknown; method?: unknown; body?: unknown };
  } catch {
    return Response.json({ detail: "Invalid availability request." }, { status: 400 });
  }
  if (!allowedRequest(input.path, input.method)) {
    return Response.json({ detail: "This availability operation is not available." }, { status: 400 });
  }
  if (!API_BASE) {
    return Response.json({ detail: "The platform API is not configured for this environment." }, { status: 503 });
  }

  try {
    const response = await fetch(API_BASE + input.path, {
      method: String(input.method),
      headers: {
        Authorization: "Bearer " + credential,
        Accept: "application/json",
        ...(input.body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      ...(input.body === undefined ? {} : { body: JSON.stringify(input.body) }),
      redirect: "follow",
    });
    if (response.url && new URL(response.url).origin !== new URL(API_BASE).origin) {
      return Response.json({ detail: "The platform API redirected to an unexpected host." }, {
        status: 502, headers: { "Cache-Control": "private, no-store" },
      });
    }
    const headers = new Headers({ "Cache-Control": "private, no-store" });
    const contentType = response.headers.get("Content-Type");
    if (contentType) headers.set("Content-Type", contentType);
    const body = response.status === 204 || response.status === 205 || response.status === 304
      ? null
      : await response.arrayBuffer();
    return new Response(body, { status: response.status, headers });
  } catch {
    return Response.json({ detail: "The platform API request could not be completed." }, {
      status: 502, headers: { "Cache-Control": "private, no-store" },
    });
  }
}
