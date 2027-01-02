#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
set +x

fail() {
  echo "REHEARSAL_ERROR=$1" >&2
  exit 1
}

: "${PRODUCTION_READONLY_DATABASE_URL:?Dedicated read-only production URL is required}"
: "${DATABASE_SSL_ROOT_CERT_B64:?Railway PostgreSQL CA certificate is required}"
: "${EXPECTED_ALEMBIC_REVISION:?Expected Alembic revision is required}"

if [[ "$EXPECTED_ALEMBIC_REVISION" != "0029_single_worker_heartbeat" ]]; then
  fail "unexpected_expected_revision"
fi

case "$PRODUCTION_READONLY_DATABASE_URL" in
  postgres://*|postgresql://*) ;;
  *) fail "production_url_must_use_postgresql_scheme" ;;
esac

# Require the workflow to construct the TLS parameters itself. Refuse ambiguous
# connection strings rather than accepting a caller-supplied weaker SSL mode.
if [[ "$PRODUCTION_READONLY_DATABASE_URL" == *"sslmode="* ||
      "$PRODUCTION_READONLY_DATABASE_URL" == *"sslrootcert="* ]]; then
  fail "production_url_must_not_override_enforced_tls_parameters"
fi

printf '%s' "$DATABASE_SSL_ROOT_CERT_B64" | base64 -d > /tmp/railway-root-ca.pem   || fail "invalid_railway_ca_encoding"
chmod 600 /tmp/railway-root-ca.pem
unset DATABASE_SSL_ROOT_CERT_B64

if [[ "$PRODUCTION_READONLY_DATABASE_URL" == *"?"* ]]; then
  PRODUCTION_DSN="${PRODUCTION_READONLY_DATABASE_URL}&sslmode=verify-full&sslrootcert=%2Ftmp%2Frailway-root-ca.pem"
else
  PRODUCTION_DSN="${PRODUCTION_READONLY_DATABASE_URL}?sslmode=verify-full&sslrootcert=%2Ftmp%2Frailway-root-ca.pem"
fi
unset PRODUCTION_READONLY_DATABASE_URL

DUMP_FILE=/tmp/production-snapshot.dump
PGDATA=/tmp/rehearsal-pgdata
LOCAL_PORT=55432
LOCAL_DSN="postgresql://postgres@127.0.0.1:${LOCAL_PORT}/agent_platform_rehearsal"
PG_STARTED=0

now_ms() { date +%s%3N; }
cleanup() {
  if [[ "$PG_STARTED" == "1" ]]; then
    runuser -u postgres -- pg_ctl -D "$PGDATA" -m immediate -w stop >/dev/null 2>&1 || true
  fi
  rm -rf "$PGDATA" "$DUMP_FILE" /tmp/railway-root-ca.pem
}

# Railway Sandbox commands execute as root. PostgreSQL refuses initdb as root,
# so the disposable cluster must be owned and started by the image's postgres
# account. Keep command diagnostics useful but never print connection strings.
run_with_safe_diagnostics() {
  local capture_stdout=0
  if [[ "$1" == "--capture-stdout" ]]; then
    capture_stdout=1
    shift
  fi
  local label="$1"
  local diagnostic_file="$2"
  shift 2
  local status=0
  if [[ "$capture_stdout" == "1" ]]; then
    "$@" 2>"$diagnostic_file" || status=$?
  else
    "$@" >/dev/null 2>"$diagnostic_file" || status=$?
  fi
  if (( status != 0 )); then
    echo "${label}_EXIT_CODE=$status" >&2
    echo "${label}_DIAGNOSTIC_BEGIN" >&2
    sed -E \
      -e 's#postgres(ql)?://[^[:space:]]+#[REDACTED_POSTGRES_URL]#g' \
      -e 's/(password|passwd|token|secret|dsn)[=:][^[:space:]]+/[REDACTED]/Ig' \
      "$diagnostic_file" | awk 'NR <= 12' >&2
    echo "${label}_DIAGNOSTIC_END" >&2
    rm -f "$diagnostic_file"
    return "$status"
  fi
  rm -f "$diagnostic_file"
}
trap cleanup EXIT

echo "REHEARSAL_STARTED_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "PRODUCTION_MUTATION_MODE=READ_ONLY"
echo "PRODUCTION_TLS_MODE=verify-full"

# PGOPTIONS forces every production connection opened by libpq into a
# read-only transaction. The separate credential must also be non-superuser.
export PGOPTIONS="-c default_transaction_read_only=on"
SOURCE_META="$(run_with_safe_diagnostics --capture-stdout SOURCE_IDENTITY /tmp/source-check.err \
  psql "$PRODUCTION_DSN" -X -qAt -v ON_ERROR_STOP=1 -F '|' -c "
SELECT
  current_setting('transaction_read_only'),
  current_setting('server_version_num'),
  pg_database_size(current_database()),
  current_user,
  r.rolsuper::int,
  r.rolcreatedb::int,
  r.rolcreaterole::int,
  r.rolreplication::int,
  r.rolbypassrls::int,
  (SELECT count(*) FROM information_schema.tables
    WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type='BASE TABLE'),
  (SELECT count(*) FROM pg_indexes
    WHERE schemaname NOT IN ('pg_catalog','information_schema')),
  (SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema')),
  (SELECT count(*) FROM pg_extension),
  (SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
    JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema')
      AND (NOT i.indisvalid OR NOT i.indisready)),
  (SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND NOT c.convalidated),
  (SELECT version_num FROM alembic_version)
FROM pg_roles r
WHERE r.rolname=current_user;
")" || fail "read_only_source_identity_check_failed"


IFS='|' read -r TX_READ_ONLY SERVER_VERSION SOURCE_DB_BYTES SOURCE_ROLE ROLE_SUPER ROLE_CREATEDB ROLE_CREATEROLE ROLE_REPLICATION ROLE_BYPASSRLS SOURCE_TABLES SOURCE_INDEXES SOURCE_CONSTRAINTS SOURCE_EXTENSIONS SOURCE_INVALID_INDEXES SOURCE_UNVALIDATED_CONSTRAINTS SOURCE_REVISION <<< "$SOURCE_META"

[[ "$TX_READ_ONLY" == "on" ]] || fail "source_transaction_not_read_only"
[[ "$SERVER_VERSION" =~ ^[0-9]+$ ]] || fail "source_server_version_unavailable"
[[ "$((SERVER_VERSION / 10000))" == "18" ]] || fail "source_postgresql_major_must_be_18"
[[ "$SOURCE_ROLE" != "" ]] || fail "source_role_unavailable"
[[ "$ROLE_SUPER$ROLE_CREATEDB$ROLE_CREATEROLE$ROLE_REPLICATION$ROLE_BYPASSRLS" == "00000" ]] || fail "source_role_has_elevated_privileges"
[[ "$SOURCE_REVISION" == "$EXPECTED_ALEMBIC_REVISION" ]] || fail "source_alembic_revision_mismatch"
[[ "$SOURCE_INVALID_INDEXES" == "0" ]] || fail "source_has_invalid_or_unready_indexes"
[[ "$SOURCE_UNVALIDATED_CONSTRAINTS" == "0" ]] || fail "source_has_unvalidated_constraints"

AVAILABLE_BYTES="$(df -PB1 /tmp | awk 'NR==2 {print $4}')"
[[ "$AVAILABLE_BYTES" =~ ^[0-9]+$ ]] || fail "sandbox_disk_capacity_unavailable"
REQUIRED_BYTES=$((SOURCE_DB_BYTES * 2 + 536870912))
(( AVAILABLE_BYTES >= REQUIRED_BYTES )) || fail "insufficient_ephemeral_disk_for_dump_and_restore"

echo "SOURCE_POSTGRES_VERSION=$((SERVER_VERSION / 10000)).$((SERVER_VERSION % 100))"
echo "SOURCE_DATABASE_BYTES=$SOURCE_DB_BYTES"
echo "SOURCE_DATABASE_ROLE=$SOURCE_ROLE"
echo "SOURCE_ALEMBIC_REVISION=$SOURCE_REVISION"
echo "SOURCE_TABLES=$SOURCE_TABLES"
echo "SOURCE_INDEXES=$SOURCE_INDEXES"
echo "SOURCE_CONSTRAINTS=$SOURCE_CONSTRAINTS"
echo "SOURCE_EXTENSIONS=$SOURCE_EXTENSIONS"
echo "SOURCE_INVALID_INDEXES=$SOURCE_INVALID_INDEXES"
echo "SOURCE_UNVALIDATED_CONSTRAINTS=$SOURCE_UNVALIDATED_CONSTRAINTS"
echo "SANDBOX_AVAILABLE_BYTES=$AVAILABLE_BYTES"

# The archive is held only in the ephemeral private Sandbox. It is never uploaded
# to GitHub Actions, stored in Railway volumes, or printed to logs.
DUMP_START="$(now_ms)"
pg_dump --dbname="$PRODUCTION_DSN" --format=custom --compress=6 --no-owner --no-acl   --file="$DUMP_FILE" >/dev/null 2>/tmp/pg-dump.err   || fail "production_pg_dump_failed"
DUMP_END="$(now_ms)"
DUMP_MS=$((DUMP_END - DUMP_START))
DUMP_BYTES="$(stat -c '%s' "$DUMP_FILE")"
DUMP_SHA256="$(sha256sum "$DUMP_FILE" | awk '{print $1}')"
rm -f /tmp/pg-dump.err
unset PGOPTIONS

# Restore to a local disposable PostgreSQL 18 instance inside the same private
# Sandbox. It has no public listener and is destroyed with the Sandbox.
command -v runuser >/dev/null 2>&1 || fail "postgres_runuser_unavailable"
id postgres >/dev/null 2>&1 || fail "postgres_os_account_unavailable"
command -v initdb >/dev/null 2>&1 || fail "postgres_initdb_binary_unavailable"
command -v pg_ctl >/dev/null 2>&1 || fail "postgres_pg_ctl_binary_unavailable"
command -v pg_isready >/dev/null 2>&1 || fail "postgres_pg_isready_binary_unavailable"

install -d -m 700 -o postgres -g postgres "$PGDATA" || fail "disposable_postgres_data_directory_failed"
run_with_safe_diagnostics INITDB /tmp/initdb.err \
  runuser -u postgres -- initdb -D "$PGDATA" --username=postgres --auth-local=trust --auth-host=trust --no-sync \
  || fail "disposable_postgres_init_failed"

PG_STARTED=1
run_with_safe_diagnostics PG_CTL_START /tmp/pg-start.err \
  runuser -u postgres -- pg_ctl -D "$PGDATA" -o "-h 127.0.0.1 -p $LOCAL_PORT -c listen_addresses=127.0.0.1 -c fsync=off -c synchronous_commit=off" -w start \
  || fail "disposable_postgres_start_failed"

# Do not begin restore until the server accepts connections on the expected
# loopback-only endpoint. A bounded readiness failure is distinct from initdb.
ready=0
for attempt in $(seq 1 30); do
  if pg_isready -h 127.0.0.1 -p "$LOCAL_PORT" -U postgres -d postgres >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
[[ "$ready" == "1" ]] || fail "disposable_postgres_readiness_timeout"
echo "DISPOSABLE_POSTGRES_READINESS=PASS"

run_with_safe_diagnostics CREATEDB /tmp/createdb.err \
  createdb -h 127.0.0.1 -p "$LOCAL_PORT" -U postgres agent_platform_rehearsal \
  || fail "disposable_database_create_failed"

RESTORE_START="$(now_ms)"
pg_restore --exit-on-error --no-owner --no-acl --dbname="$LOCAL_DSN" "$DUMP_FILE"   >/dev/null 2>/tmp/pg-restore.err || fail "disposable_pg_restore_failed"
RESTORE_END="$(now_ms)"
RESTORE_MS=$((RESTORE_END - RESTORE_START))
rm -f /tmp/pg-restore.err

VALIDATION_START="$(now_ms)"
RESTORED_META="$(psql "$LOCAL_DSN" -X -qAt -v ON_ERROR_STOP=1 -F '|' -c "
SELECT
  current_setting('server_version_num'),
  (SELECT count(*) FROM information_schema.tables
    WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type='BASE TABLE'),
  (SELECT count(*) FROM pg_indexes
    WHERE schemaname NOT IN ('pg_catalog','information_schema')),
  (SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema')),
  (SELECT count(*) FROM pg_extension),
  (SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
    JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema')
      AND (NOT i.indisvalid OR NOT i.indisready)),
  (SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
    WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND NOT c.convalidated),
  (SELECT version_num FROM alembic_version),
  pg_database_size(current_database());
") 2>/tmp/restore-check.err)" || fail "restored_database_validation_failed"
rm -f /tmp/restore-check.err

IFS='|' read -r RESTORED_VERSION RESTORED_TABLES RESTORED_INDEXES RESTORED_CONSTRAINTS RESTORED_EXTENSIONS RESTORED_INVALID_INDEXES RESTORED_UNVALIDATED_CONSTRAINTS RESTORED_REVISION RESTORED_DB_BYTES <<< "$RESTORED_META"

[[ "$((RESTORED_VERSION / 10000))" == "18" ]] || fail "restored_postgresql_major_mismatch"
[[ "$RESTORED_TABLES" == "$SOURCE_TABLES" ]] || fail "restored_table_count_mismatch"
[[ "$RESTORED_INDEXES" == "$SOURCE_INDEXES" ]] || fail "restored_index_count_mismatch"
[[ "$RESTORED_CONSTRAINTS" == "$SOURCE_CONSTRAINTS" ]] || fail "restored_constraint_count_mismatch"
[[ "$RESTORED_EXTENSIONS" == "$SOURCE_EXTENSIONS" ]] || fail "restored_extension_count_mismatch"
[[ "$RESTORED_INVALID_INDEXES" == "0" ]] || fail "restored_database_has_invalid_indexes"
[[ "$RESTORED_UNVALIDATED_CONSTRAINTS" == "0" ]] || fail "restored_database_has_unvalidated_constraints"
[[ "$RESTORED_REVISION" == "$EXPECTED_ALEMBIC_REVISION" ]] || fail "restored_alembic_revision_mismatch"
VALIDATION_END="$(now_ms)"
VALIDATION_MS=$((VALIDATION_END - VALIDATION_START))
TOTAL_MS=$((VALIDATION_END - DUMP_START))

echo "DUMP_BYTES=$DUMP_BYTES"
echo "DUMP_SHA256=$DUMP_SHA256"
echo "DUMP_DURATION_MS=$DUMP_MS"
echo "RESTORE_DURATION_MS=$RESTORE_MS"
echo "VALIDATION_DURATION_MS=$VALIDATION_MS"
echo "TOTAL_DURATION_MS=$TOTAL_MS"
echo "RESTORED_DATABASE_BYTES=$RESTORED_DB_BYTES"
echo "RESTORED_TABLES=$RESTORED_TABLES"
echo "RESTORED_INDEXES=$RESTORED_INDEXES"
echo "RESTORED_CONSTRAINTS=$RESTORED_CONSTRAINTS"
echo "RESTORED_EXTENSIONS=$RESTORED_EXTENSIONS"
echo "RESTORED_ALEMBIC_REVISION=$RESTORED_REVISION"
echo "RESTORED_INVALID_INDEXES=$RESTORED_INVALID_INDEXES"
echo "RESTORED_UNVALIDATED_CONSTRAINTS=$RESTORED_UNVALIDATED_CONSTRAINTS"
echo "RESTORE_ROLE_AND_ACL_REPLAY=NOT_TESTED"
echo "PRODUCTION_WRITE_STATEMENTS=NOT_ISSUED"
echo "PROVIDER_OR_QUEUE_OPERATIONS=NOT_ISSUED"
echo "PRODUCTION_BACKUP_RESTORE_REHEARSAL=PASS"
