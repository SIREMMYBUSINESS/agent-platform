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
  assert.ok(script.includes('rm -f "$diagnostic_file"\n    return "$status"'));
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

test("routes source identity query failures through bounded sanitized diagnostics", () => {
  assert.ok(
    script.includes('SOURCE_META="$(run_with_safe_diagnostics --capture-stdout SOURCE_IDENTITY /tmp/source-check.err \\'),
    "source metadata must use the diagnostic wrapper while preserving psql stdout",
  );
  assert.ok(script.includes('psql "$PRODUCTION_DSN" -X -qAt'));
  assert.ok(!script.includes('2>/tmp/source-check.err)'));
  assert.match(script, /read_only_source_identity_check_failed/);

  const helper = script.match(/run_with_safe_diagnostics\(\) \{[\s\S]*?\n\}/)?.[0];
  assert.ok(helper, "diagnostics helper must remain available");

  const invocation = `${helper}
diagnostic_file="$(mktemp)"
run_with_safe_diagnostics --capture-stdout TEST "$diagnostic_file" bash -c 'echo "ERROR: 42501 password=hunter2 postgres://user:pass@example/db" >&2; echo "source|meta"; exit 7'
`;
  assert.throws(
    () => execFileSync("bash", ["-c", invocation], { encoding: "utf8" }),
    (error) => {
      const stderr = String(error.stderr);
      assert.match(stderr, /TEST_EXIT_CODE=7/);
      assert.match(stderr, /42501/);
      assert.match(stderr, /\[REDACTED\]/);
      assert.match(stderr, /\[REDACTED_POSTGRES_URL\]/);
      assert.match(stderr, /TEST_DIAGNOSTIC_BEGIN/);
      assert.match(stderr, /TEST_DIAGNOSTIC_END/);
      assert.doesNotMatch(stderr, /hunter2|user:pass/);
      assert.match(String(error.stdout), /source\|meta/);
      return true;
    },
  );
});

test("keeps production operations outside the restore procedure", () => {
  assert.match(script, /PRODUCTION_MUTATION_MODE=READ_ONLY/);
  assert.match(script, /PRODUCTION_WRITE_STATEMENTS=NOT_ISSUED/);
  assert.match(script, /PROVIDER_OR_QUEUE_OPERATIONS=NOT_ISSUED/);
  assert.doesNotMatch(script, /alembic upgrade|railway redeploy|queue retry/i);
});
