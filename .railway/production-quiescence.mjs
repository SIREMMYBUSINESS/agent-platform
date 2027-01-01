/**
 * RETIRED: the previous controller removed a combined API/worker deployment.
 * Production now has distinct services. This module intentionally performs no
 * Railway API calls; a replacement must independently identify each service.
 */
export async function stopAndVerify() {
  throw new Error(
    "RETIRED_PRODUCTION_STOP_CONTROLLER: combined API/worker removal is disabled; use no production stop path until split-service controls are reviewed",
  );
}

if (import.meta.url === `file://${process.argv[1]}`) {
  console.error(
    "PRODUCTION_QUIESCENCE=BLOCKED retired combined API/worker stop controller; no Railway request was made",
  );
  process.exitCode = 1;
}
