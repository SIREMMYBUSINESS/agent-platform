import { randomBytes } from "node:crypto";
import { vi } from "vitest";
import { createSessionCookie } from "../app/.server/session";

export type Upstream = {
  status?: number;
  body?: unknown;
  raw?: string;
  url?: string;
  throw?: boolean;
  contentType?: string;
};

export const SESSION_SECRET = randomBytes(32).toString("base64");
export const API_KEY = "ap_" + "a".repeat(43);
export const APP_ORIGIN = "https://web.example.test";

export async function sessionCookie(): Promise<string> {
  return (await createSessionCookie(API_KEY, SESSION_SECRET)).split(";")[0];
}

export const routeContext = { cloudflare: { env: { SESSION_ENCRYPTION_KEY: SESSION_SECRET } } };

/** Replaces global fetch with a queue of upstream responses, consumed in call order. */
export function mockUpstream(queue: Upstream[]) {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  vi.stubGlobal("fetch", async (url: string | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    const next = queue.shift();
    if (!next) throw new Error("Unexpected upstream call: " + String(url));
    if (next.throw) {
      throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
    }
    const status = next.status ?? 200;
    const bodyText = status === 204 || status === 205 || status === 304
      ? null
      : next.raw ?? JSON.stringify(next.body ?? {});
    const response = new Response(bodyText, {
      status,
      headers: { "content-type": next.contentType ?? "application/json" },
    });
    Object.defineProperty(response, "url", { value: next.url ?? String(url) });
    return response;
  });
  return calls;
}

export function appRequest(path: string, cookie: string, init: RequestInit & { headers?: Record<string, string> } = {}) {
  return new Request(APP_ORIGIN + path, {
    ...init,
    headers: { cookie, ...(init.headers ?? {}) },
  });
}
