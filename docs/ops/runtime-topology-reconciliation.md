# Runtime topology reconciliation

**Evidence snapshot:** 2026-12-29 (read-only repository and Railway inspection).

This document separates the Cloudflare application Worker, the Cloudflare voice
Worker, the Railway API process, and the PostgreSQL-backed Python queue worker.
They are different runtime roles.

## Staging

| Component | Platform | Repository/configuration | Role |
| --- | --- | --- | --- |
| Web application | Cloudflare Workers | `web/wrangler.json`, `web/workers/app.ts` | React Router application/SSR edge. Its staging deployment workflow sets `VITE_PLATFORM_API_URL` to the Render staging API. |
| Backend API + queue worker | Render | `render.yaml`, `Dockerfile`, `ops/staging/start.sh` | FastAPI application plus a Python PostgreSQL queue-worker process launched alongside it in the same Render service. |
| Voice gateway | Cloudflare Workers | `voice-worker/wrangler.jsonc` | Twilio voice webhook/media Worker; its configured platform API origin is the Render staging API. |

The web application Worker is not the Python queue worker. The Render staging
startup script runs `python -m app.runtime_entry worker` in the background and
then starts the API, so staging also has a combined API + queue-worker runtime
inside its Render service. The voice gateway is a separate Worker and should
not be conflated with either the web application Worker or the Python queue
worker.

The staging web deployment workflow is
`.github/workflows/web-staging-deploy.yml`; it deploys the web Worker through
Wrangler after validating an HTTPS Render API origin. The voice Worker has its
own protected staging workflow at
`.github/workflows/voice-worker-deploy.yml`.

## Railway production: observed configuration

Railway project: `LEADCLOSE.AI` (Agent Platform services in this project).
Environment: `deployment`.

The read-only Railway service description reported the live API service as
`live-with-staged-changes`. For fields with pending changes, Railway's
`stagedChanges[].from` is the live value and `to` is the staged value.

| Component | Observed live/staged state | Evidence |
| --- | --- | --- |
| `agent-platform` API service | Live service; latest deployment `b8064a41-f953-4b02-9072-26b5f3c6d982`, release SHA `75b2a953bc2efedbdd7c90c41738c2b1f8e5c556`. Deployment was `SLEEPING` at inspection. | Railway `describe_service` and `environment_status`. |
| API service process command | **Live value:** `sh -c 'opentelemetry-instrument python -m app.runtime_entry worker & exec opentelemetry-instrument python -m app.runtime_entry api'`. **Staged value:** `python -m app.runtime_entry api`. | `stagedChanges` for `deploy.startCommand`. |
| `agent-platform-worker` separate service | `staged-create`; no live deployment. | Railway `describe_service`. |
| Pending Railway patch | `c007ad8a-b189-444f-bf5a-f199a90168c0`, status `STAGED`, 31 changes. | Railway `describe_service` / `environment_status`. |

### What this establishes

- The current live Railway start command is a **combined API + queue-worker
  process command**. When that service is awake and starts successfully, it
  launches `app.runtime_entry worker` in the background and the API as the
  foreground process in the same Railway service/container.
- At the inspection time, the combined service deployment was **sleeping**.
  Therefore no process in that sleeping deployment should be described as
  currently running. The configured command establishes what should start
  when Railway wakes/restarts it; it does not independently prove that the
  worker booted successfully or that its queue poller is healthy.
- The separate `agent-platform-worker` service is **not live**. It exists only
  as a staged creation in the pending patch.
- The pending patch is a proposed split cutover: it creates the dedicated
  worker service and changes the API service's start command from combined
  mode to API-only. It is not an already completed deployment.

To prove worker execution after a controlled service start, inspect the
sanitized worker startup logs and the PostgreSQL worker-heartbeat freshness.
A configured start command alone is not runtime health evidence.

## Repository configuration discrepancy

The root `railway.json` currently specifies an API-only start command:
`python -m app.runtime_entry api`. The dedicated configs
`ops/railway/api.railway.json` and `ops/railway/worker.railway.json`
also describe the split-service target.

That repository configuration does **not** match the observed live Railway
start command, which is still combined. The staged Railway patch's API
start-command change is consistent with the root/API-only configuration and
the proposed split, but the patch has not been applied.

The previous wording in `ops/railway/README.md` that described the root
`railway.json` as the current combined-service config was inaccurate and has
been corrected to point to this evidence-based distinction.

## Change-control boundary

This reconciliation is documentation-only. It does not:

- apply or discard Railway patch `c007ad8a-b189-444f-bf5a-f199a90168c0`;
- change a Railway service, deployment, variable, domain, or replica;
- wake or stop the Railway API, worker, or PostgreSQL;
- deploy either Cloudflare Worker or the Render staging service;
- run an Alembic migration.

Any production split from the combined process to separate API and worker
services requires a separately reviewed cutover plan, including staging
acceptance, worker heartbeat/log verification, queue-drain behavior, and
rollback criteria.
