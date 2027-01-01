import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";

const script = await readFile(new URL("./production-backup-restore-rehearsal.sh", import.meta.url), "utf8");

test("initializes and manages disposable PostgreSQL as the unprivileged postgres account", () => {
  assert.match(script, /id postgres/);
  assert.match(script, /install -d -m 700 -o postgres -g postgres "\$PGDATA"/);
  assert.match(script, /runuser -u postgres -- initdb/);
  assert.match(script, /runuser -u postgres -- pg_ctl/);
  assert.match(script, /runuser -u postgres -- pg_ctl -D "\$PGDATA" -m immediate -w stop/);
});

test("checks PostgreSQL readiness before creating the restore database", () => {
  const readiness = script.indexOf('echo "DISPOSABLE_POSTGRES_READINESS=PASS"');
  const createDb = script.indexOf("createdb -h 127.0.0.1");
  const restore = script.indexOf("pg_restore --exit-on-error");
  assert.notEqual(readiness, -1);
  assert.ok(createDb > readiness, "createdb must follow readiness");
  assert.ok(restore > createDb, "pg_restore must follow database creation");
  assert.match(script, /disposable_postgres_readiness_timeout/);
  assert.match(script, /for attempt in \$\(seq 1 30\)/);
});

test("captures initdb exit status and bounded sanitized diagnostics", () => {
  assert.ok(script.includes('echo "${label}_EXIT_CODE=$status"'));
  assert.ok(script.includes('echo "${label}_DIAGNOSTIC_BEGIN"'));
  assert.match(script, /awk 'NR <= 12'/);
  assert.match(script, /disposable_postgres_init_failed/);
  const redacted = execFileSync("sed", [
    "-E",
    "-e", "s#postgres(ql)?://[^[:space:]]+#[REDACTED_POSTGRES_URL]#g",
    "-e", "s/(password|passwd|token|secret|dsn)[=:][^[:space:]]+/[REDACTED]/Ig",
  ], {
    input: "initdb failed postgres://user:pass@example/db password=hunter2\n",
    encoding: "utf8",
  });
  assert.equal(redacted, "initdb failed [REDACTED_POSTGRES_URL] [REDACTED]\n");
});

test("keeps production operations outside the restore procedure", () => {
  assert.match(script, /PRODUCTION_MUTATION_MODE=READ_ONLY/);
  assert.match(script, /PRODUCTION_WRITE_STATEMENTS=NOT_ISSUED/);
  assert.match(script, /PROVIDER_OR_QUEUE_OPERATIONS=NOT_ISSUED/);
  assert.doesNotMatch(script, /alembic upgrade|railway redeploy|queue retry/i);
});
