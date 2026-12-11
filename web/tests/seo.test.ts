import { describe, expect, it } from "vitest";
import * as robotsRoute from "../app/routes/robots";
import * as sitemapRoute from "../app/routes/sitemap";

describe("robots.txt", () => {
  it("blocks indexing on the staging Workers hostname", async () => {
    const response = await robotsRoute.loader({
      request: new Request("https://agent-platform-web-staging.example.workers.dev/robots.txt"),
    } as never);

    expect(response.status).toBe(200);
    const body = await response.text();
    expect(body).toContain("User-agent: *\nDisallow: /\n");
    expect(body).not.toContain("Sitemap:");
  });

  it("allows public production pages but excludes private workspace and API routes", async () => {
    const response = await robotsRoute.loader({
      request: new Request("https://app.example.com/robots.txt"),
    } as never);

    const body = await response.text();
    expect(body).toContain("Allow: /");
    expect(body).toContain("Disallow: /availability");
    expect(body).toContain("Disallow: /contacts/");
    expect(body).toContain("Disallow: /api/");
    expect(body).toContain("Sitemap: https://app.example.com/sitemap.xml");
  });
});

describe("sitemap.xml", () => {
  it("contains only public marketing routes", async () => {
    const response = await sitemapRoute.loader({
      request: new Request("https://app.example.com/sitemap.xml"),
    } as never);

    expect(response.headers.get("Content-Type")).toContain("application/xml");
    const body = await response.text();
    expect(body).toContain("<loc>https://app.example.com/</loc>");
    expect(body).toContain("/ai-receptionist/");
    expect(body).toContain("/ai-appointment-scheduling/");
    expect(body).not.toContain("/dashboard");
    expect(body).not.toContain("/onboarding");
    expect(body).not.toContain("/api/");
  });
});
