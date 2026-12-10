import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as conversationsRoute from "../app/routes/conversations";
import * as contactsRoute from "../app/routes/contact-conversations";
import * as leadsRoute from "../app/routes/leads";
import * as onboardingRoute from "../app/routes/api-onboarding";
import * as staffRoute from "../app/routes/api-staff-availability";
import { APP_ORIGIN, appRequest, mockUpstream, routeContext, sessionCookie, type Upstream } from "./helpers";

const GENERIC_LEADS = "Could not load leads. Check staging API availability and retry.";
const GENERIC_CONTACT = "Could not load the contact timeline. Check API availability and retry.";
const REDIRECTED = "The staging API redirected to an unexpected host.";
const NOT_AVAILABLE = "This contact is not available in the active tenant and business scope.";

let cookie: string;
beforeEach(async () => {
  cookie = await sessionCookie();
  vi.spyOn(console, "warn").mockImplementation(() => {});
});
afterEach(() => vi.unstubAllGlobals());

function isRedirect(result: unknown, location: string) {
  return result instanceof Response && result.status === 302 && (result.headers.get("location") ?? "").includes(location);
}

describe("leads loader", () => {
  const load = () => leadsRoute.loader({ request: appRequest("/leads", cookie), context: routeContext } as never) as Promise<any>;

  it("returns items on success", async () => {
    mockUpstream([{ body: { items: [{ id: "1" }], offset: 0, limit: 25 } }]);
    const result = await load();
    expect(result.items).toHaveLength(1);
    expect(result.error).toBeNull();
  });

  it("redirects to login on 401", async () => {
    mockUpstream([{ status: 401, body: {} }]);
    expect(isRedirect(await load(), "reason=expired")).toBe(true);
  });

  it("explains a 403 without exposing details", async () => {
    mockUpstream([{ status: 403, body: {} }]);
    expect((await load()).error).toBe("This API key does not have permission to read leads for this tenant.");
  });

  it("reports other HTTP errors with their status", async () => {
    mockUpstream([{ status: 500, body: {} }]);
    expect((await load()).error).toBe("The leads service returned HTTP 500.");
  });

  it("reports a cross-origin response as a redirect problem", async () => {
    mockUpstream([{ body: { items: [] }, url: "https://evil.example.net/x" }]);
    expect((await load()).error).toBe(REDIRECTED);
  });

  it("uses the generic message for network failures and invalid payloads", async () => {
    mockUpstream([{ throw: true }]);
    expect((await load()).error).toBe(GENERIC_LEADS);
    mockUpstream([{ body: { nope: 1 } }]);
    expect((await load()).error).toBe(GENERIC_LEADS);
  });
});

describe("conversations loader", () => {
  const load = () => conversationsRoute.loader({ request: appRequest("/conversations", cookie), context: routeContext } as never) as Promise<any>;

  it("reports a 500 with the service name", async () => {
    mockUpstream([{ status: 500, body: {} }]);
    expect((await load()).error).toBe("The conversations service returned HTTP 500.");
  });

  it("returns items on success", async () => {
    mockUpstream([{ body: { items: [] } }]);
    const result = await load();
    expect(result.error).toBeNull();
    expect(Array.isArray(result.items)).toBe(true);
  });
});

describe("contact timeline loader", () => {
  const load = (search = "") => contactsRoute.loader({
    request: appRequest("/contacts/c1/conversations" + search, cookie),
    context: routeContext,
    params: { contactId: "c1" },
  } as never) as Promise<any>;

  it("returns both datasets on success", async () => {
    mockUpstream([{ body: { items: [] } }, { body: { items: [] } }]);
    const result = await load();
    expect(result.error).toBeNull();
    expect(result.conversations && result.timeline).toBeTruthy();
  });

  it("forwards the timeline cursor", async () => {
    const calls = mockUpstream([{ body: { items: [] } }, { body: { items: [] } }]);
    await load("?cursor=abc");
    expect(calls.some((c) => c.url.includes("cursor=abc"))).toBe(true);
  });

  it("reports a 404 as not available", async () => {
    mockUpstream([{ status: 404, body: {} }, { body: { items: [] } }]);
    expect((await load()).error).toBe(NOT_AVAILABLE);
  });

  it("redirects to login when the timeline returns 401", async () => {
    mockUpstream([{ body: { items: [] } }, { status: 401, body: {} }]);
    expect(isRedirect(await load(), "reason=expired")).toBe(true);
  });

  it("reports the conversations status when it fails first", async () => {
    mockUpstream([{ status: 500, body: {} }, { body: { items: [] } }]);
    expect((await load()).error).toBe("The contact timeline service returned HTTP 500.");
  });

  it("reports the timeline status when only the timeline fails", async () => {
    mockUpstream([{ body: { items: [] } }, { status: 503, body: {} }]);
    expect((await load()).error).toBe("The contact timeline service returned HTTP 503.");
  });

  it("uses the generic message for network failures", async () => {
    mockUpstream([{ throw: true }, { body: { items: [] } }]);
    expect((await load()).error).toBe(GENERIC_CONTACT);
  });

  // Precedence regressions: the original code checked unexpected redirects on both
  // responses before any 401/404 handling, and a network rejection beat everything.
  it("prefers an unexpected redirect over a login redirect in the same request pair", async () => {
    mockUpstream([{ status: 401, body: {} }, { body: { items: [] }, url: "https://evil.example.net/x" }]);
    expect((await load()).error).toBe(REDIRECTED);
  });

  it("prefers an unexpected redirect over a 404 in the same request pair", async () => {
    mockUpstream([{ status: 404, body: {} }, { body: { items: [] }, url: "https://evil.example.net/x" }]);
    expect((await load()).error).toBe(REDIRECTED);
  });

  it("prefers a 404 over an HTTP status from the other request", async () => {
    mockUpstream([{ status: 404, body: {} }, { status: 500, body: {} }]);
    expect((await load()).error).toBe(NOT_AVAILABLE);
  });

  it("lets a network failure win over a login redirect in the other request", async () => {
    mockUpstream([{ throw: true }, { status: 401, body: {} }]);
    expect((await load()).error).toBe(GENERIC_CONTACT);
  });
});

describe("onboarding proxy", () => {
  const post = (body: unknown, origin = APP_ORIGIN) => onboardingRoute.action({
    request: appRequest("/api/onboarding", cookie, {
      method: "POST",
      headers: { origin, "content-type": "application/json" },
      body: JSON.stringify(body),
    }),
    context: routeContext,
  } as never) as Promise<Response>;

  it("passes an upstream 409 status and body through", async () => {
    mockUpstream([{ status: 409, body: { detail: "conflict" } }]);
    const response = await post({ path: "/onboarding/businesses", method: "POST", body: { a: 1 } });
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ detail: "conflict" });
  });

  it("passes a 200 body through", async () => {
    mockUpstream([{ body: { ok: true } }]);
    const response = await post({ path: "/verticals", method: "GET" });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true });
  });

  it("returns 204 with no body and keeps the response headers (regression)", async () => {
    mockUpstream([{ status: 204 }]);
    const response = await post({ path: "/businesses/abc12345-0000-0000-0000-000000000000/onboarding/go-live", method: "POST" });
    expect(response.status).toBe(204);
    expect(response.body).toBeNull();
    expect(response.headers.get("Cache-Control")).toBe("private, no-store");
    expect(response.headers.get("Content-Type")).toBe("application/json");
  });

  it("maps network failures to a generic 502", async () => {
    mockUpstream([{ throw: true }]);
    const response = await post({ path: "/verticals", method: "GET" });
    expect(response.status).toBe(502);
    expect(await response.json()).toEqual({ detail: "The platform API request could not be completed." });
  });

  it("maps cross-origin responses to a 502 redirect message", async () => {
    mockUpstream([{ body: {}, url: "https://evil.example.net/x" }]);
    const response = await post({ path: "/verticals", method: "GET" });
    expect(response.status).toBe(502);
    expect(await response.json()).toEqual({ detail: "The platform API redirected to an unexpected host." });
  });

  it("rejects a foreign origin before contacting the API", async () => {
    const calls = mockUpstream([]);
    const response = await post({ path: "/verticals", method: "GET" }, "https://evil.example.net");
    expect(response.status).toBe(403);
    expect(calls).toHaveLength(0);
  });
});

describe("staff availability proxy", () => {
  const post = (body: unknown) => staffRoute.action({
    request: appRequest("/api/staff-availability", cookie, {
      method: "POST",
      headers: { origin: APP_ORIGIN, "content-type": "application/json" },
      body: JSON.stringify(body),
    }),
    context: routeContext,
  } as never) as Promise<Response>;

  it("passes 204 through with no body", async () => {
    mockUpstream([{ status: 204 }]);
    const response = await post({ path: "/staff-availability/businesses", method: "GET" });
    expect(response.status).toBe(204);
    expect(response.body).toBeNull();
  });

  it("passes a 422 through", async () => {
    mockUpstream([{ status: 422, body: { detail: "bad" } }]);
    const response = await post({ path: "/staff-availability/businesses", method: "GET" });
    expect(response.status).toBe(422);
  });

  it("maps network failures to a generic 502", async () => {
    mockUpstream([{ throw: true }]);
    expect((await post({ path: "/staff-availability/businesses", method: "GET" })).status).toBe(502);
  });

  it("rejects disallowed paths before contacting the API", async () => {
    const calls = mockUpstream([]);
    expect((await post({ path: "/admin/secret", method: "GET" })).status).toBe(400);
    expect(calls).toHaveLength(0);
  });
});
