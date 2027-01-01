/**
 * RETIRED: this launcher created a Railway Sandbox and invoked the one-shot
 * 0029 -> 0046 executor. It is now a hard stop: no SDK import, Sandbox creation,
 * credential access, database connection, or migration is permitted.
 */
console.error(
  "PRODUCTION_MIGRATION_SANDBOX=BLOCKED retired one-shot launcher; no Railway Sandbox was created",
);
process.exitCode = 1;
