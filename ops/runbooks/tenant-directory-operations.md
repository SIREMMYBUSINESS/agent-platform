# Tenant directory operations

The tenant directory is intended for opaque tenant IDs, home-region assignments,
and minimum routing audit metadata. It must not contain tenant names, business
names, contacts, conversations, messages, appointments, campaign data, provider
payloads, or customer event history.

## Current provisioning slice

PR #114 adds an operator-only, staging-gated command to create a tenant's first
home-region assignment and its append-only audit record. It does not provision
a tenant or business, copy customer data, move a tenant, change an existing
assignment, or enable regional routing.

Before running it:

1. Use a separate PostgreSQL control database; do not point it at the regional
   customer database. The control database must have the repository's current
   Alembic head applied.
2. Set `ENVIRONMENT=staging`, `CONTROL_DATABASE_URL` to the separate control
   database URL, and `TENANT_DIRECTORY_PROVISIONING_ENABLED=true` in the
   trusted operator environment.
3. Keep `TENANT_REGION_ROUTING_ENABLED=false`. This command seeds the directory
   without activating runtime regional routing.
4. Confirm the opaque tenant ID and approved region ID from the trusted
   provisioning/change record. Use a stable non-email operator ID and an
   optional change/ticket reference. Do not put customer details in the
   reference.

Run from an interactive trusted terminal:

```bash
python -m alembic -c alembic.ini upgrade head
python -m app.admin.provision_tenant_assignment \
  --tenant-id <opaque-tenant-id> \
  --home-region-id eu-west-1 \
  --actor-id ops-automation \
  --change-reference OPS-2026-041
```

The command asks for explicit confirmation. A repeat with the same active
assignment is idempotent and does not append a duplicate audit. A conflicting
or non-active assignment is rejected; this command cannot change an existing
home region. The assignment row and audit entry commit in one transaction.
PostgreSQL prevents audit updates and deletes.

## What is not enabled

- The command is restricted to `ENVIRONMENT=staging` and requires
  `TENANT_DIRECTORY_PROVISIONING_ENABLED=true`.
- API-key verification material and grants have not yet been moved out of the
  regional customer database.
- The current control database schema is not yet a minimal dedicated schema;
  full control-plane separation is still in progress.
- No cross-region forwarding, tenant transfer, worker cutover, or customer
  residency guarantee is provided.
- Do not enable `TENANT_REGION_ROUTING_ENABLED` or move a live tenant from this
  provisioning slice.
