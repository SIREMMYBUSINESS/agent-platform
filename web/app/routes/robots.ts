export async function loader({ request }: { request: Request }) {
  const configured = (import.meta.env.VITE_SITE_URL || "").replace(/\/+$/, "");
  const site = new URL(configured || new URL(request.url).origin);
  const hostname = site.hostname.toLowerCase();

  // The staging Worker uses a workers.dev hostname. Keep pre-production
  // deployments out of search indexes even when a crawler discovers a URL.
  const isNonProduction = hostname.endsWith(".workers.dev")
    || hostname.includes("staging")
    || hostname === "localhost"
    || hostname === "127.0.0.1";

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
        \`Sitemap: \${site.origin}/sitemap.xml\`,
        "",
      ].join("\n");

  return new Response(rules, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=3600",
    },
  });
}
