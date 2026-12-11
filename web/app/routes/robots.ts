export async function loader({ request }: { request: Request }) {
  const configured = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  const site = new URL(configured || new URL(request.url).origin);
  const hostnames = [site.hostname, new URL(request.url).hostname].map((hostname) => hostname.toLowerCase());

  // The staging Worker uses a workers.dev hostname. Check both the configured
  // canonical origin and incoming host so a misconfigured build cannot expose staging.
  const isNonProduction = hostnames.some((hostname) => hostname.endsWith(".workers.dev")
    || hostname.includes("staging")
    || hostname === "localhost"
    || hostname === "127.0.0.1");

  const rules = isNonProduction
    ? "User-agent: *\nDisallow: /\n"
    : [
        "User-agent: *",
        "Allow: /",
        "Disallow: /login",
        "Disallow: /dashboard",
        "Disallow: /onboarding",
        "Disallow: /leads",
        "Disallow: /conversations",
        "Disallow: /availability",
        "Disallow: /contacts/",
        "Disallow: /api/",
        "Sitemap: " + site.origin + "/sitemap.xml",
        "",
      ].join("\n");

  return new Response(rules, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=3600",
    },
  });
}
