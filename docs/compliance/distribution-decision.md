# Agent Platform distribution decision record

- **Decision date:** 2026-12-11
- **Decision-maker:** Project owner
- **Status:** Owner decision received; recorded for compliance tracking
- **Scope:** Agent Platform API and worker Docker images

## Owner decision

Agent Platform's distribution model is **hosted service exclusively**.

- API and worker Docker images remain inside hosting infrastructure.
- Agent Platform does not provide prebuilt Docker images to customers, partners, or other third parties.
- Customers access the platform as a hosted service and do not receive application images.

## Effect on the LGPL assessment

1. **No planned customer image distribution.** A customer-facing Docker image source-delivery and relinking package is not required on the assumption that images will be distributed.
2. **Hosting providers still require review.** Render's and Railway's access to, possession of, and contractual role concerning deployed images must be assessed by licensing counsel. Hosted operation alone does not automatically resolve every conveyance question.
3. **Psycopg packages remain separate.** `psycopg`, `psycopg-c`, and `psycopg-binary` each require an individual technical and licensing assessment.
4. **OS package inventory remains outstanding.** The final image in PR #167 must be assessed for exact Debian packages, versions, licenses, and linked libraries.

## What this decision does not do

- It does not authorize any LGPL exception.
- It does not establish legal compliance for any package.
- It does not change `main`.

## Status

| Item | Status |
| --- | --- |
| Owner distribution decision | Confirmed |
| Counsel review of Render and Railway arrangements | Pending |
| Exact OS package and library inventory | Pending |
| Psycopg C-extension replacement and relinking assessment | Pending |
| License exception changes (PR #165) | Hold |
| PR #167 advancement | Hold |

Both PR #165 and PR #167 remain drafts until the pending gates are satisfied.
