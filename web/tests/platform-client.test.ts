import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlatformApiError, PlatformRequestError, platformFetch, platformRequest } from "../app/.server/platform-client";
import { API_KEY, mockUpstream, type Upstream } from "./helpers";

describe("platformRequest", () => {
  beforeEach(() => vi.spyOn(console, "warn").mockImplementation(() => {}));
  afterEach(() => vi.unstubAllGlobals());

  function queue(...items: Upstream[]) {
    return mockUpstream(items);
  }

  it("returns parsed JSON and sends the Bearer key on GET", async () => {
    const calls = queue({ body: { items: [1] } });
    const result = await platformRequest<{ items: number[] }>("/leads?offset=0&limit=25", API_KEY);
    expect(result.items).toEqual([1]);
    const init = calls[0].init!;
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer " + API_KEY);
    expect(init.body).toBeUndefined();
    expect(init.method).toBe("GET");
  });

  it("sends a JSON body and content type on POST", async () => {
    const calls = queue({ body: { ok: true } });
    await platformRequest("/businesses", API_KEY, "POST", { name: "x" });
    const init = calls[0].init!;
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ name: "x" }));
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  it("maps an API error to PlatformApiError with the detail as its message", async () => {
    queue({ status: 403, body: { detail: "Operation not permitted" } });
    const error = await platformRequest("/verticals", API_KEY).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(PlatformApiError);
    expect((error as PlatformApiError).status).toBe(403);
    expect((error as Error).message).toBe("Operation not permitted");
  });

  it("uses a generic message when an error body has no JSON detail", async () => {
    queue({ status: 500, raw: "boom", contentType: "text/plain" });
    const error = await platformRequest("/x", API_KEY).catch((e: unknown) => e);
    expect((error as PlatformApiError).status).toBe(500);
    expect((error as Error).message).toBe("Request failed (500).");
  });

  it("rejects a final response served from another origin", async () => {
    queue({ body: {}, url: "https://evil.example.net/x" });
    const error = await platformRequest("/x", API_KEY).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(PlatformRequestError);
    expect((error as PlatformRequestError).kind).toBe("redirected");
  });

  it("rejects a successful non-JSON body as invalid_response", async () => {
    queue({ raw: "<html>", contentType: "text/html" });
    const error = await platformRequest("/x", API_KEY).catch((e: unknown) => e);
    expect((error as PlatformRequestError).kind).toBe("invalid_response");
  });

  it("maps a network failure to connection with a safe error code", async () => {
    queue({ throw: true });
    const error = await platformRequest("/x", API_KEY).catch((e: unknown) => e);
    expect((error as PlatformRequestError).kind).toBe("connection");
    expect((error as PlatformRequestError).detail).toBe("ECONNREFUSED");
  });

  it("reports the endpoint without its query string", async () => {
    queue({ status: 404, body: { detail: "nope" } });
    const error = await platformRequest("/businesses/abc?x=1", API_KEY).catch((e: unknown) => e);
    expect((error as PlatformApiError).path).toBe("/businesses/abc");
  });
});

describe("platformFetch", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("returns the raw response for proxies, without parsing the body", async () => {
    mockUpstream([{ status: 409, body: { detail: "conflict" } }]);
    const response = await platformFetch("/onboarding/businesses", API_KEY, "POST", { a: 1 });
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ detail: "conflict" });
  });
});
