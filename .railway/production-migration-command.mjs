export function shellQuote(value) {
  return "'" + String(value).replaceAll("'", "'\\''") + "'";
}

export function buildQuiescenceCommand({ workerId, apiHealthUrl }) {
  if (!workerId || !apiHealthUrl) {
    throw new Error("workerId and apiHealthUrl are required");
  }
  const checkerCode =
    "from app.runtime_entry import require_verified_database_tls, materialize_database_url, materialize_database_ssl_root_cert; " +
    "require_verified_database_tls(); materialize_database_url(); materialize_database_ssl_root_cert(); " +
    "from scripts.verify_outreach_quiescence import main; raise SystemExit(main())";
  return `python -c ${shellQuote(checkerCode)} --worker-id ${shellQuote(workerId)} --api-health-url ${shellQuote(apiHealthUrl)}`;
}
