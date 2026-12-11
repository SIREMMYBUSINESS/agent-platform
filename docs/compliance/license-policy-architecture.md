# License policy architecture

- **Status:** Draft architecture proposal; not an approval of any dependency license
- **Scope:** Python, npm, container-image operating-system packages, bundled/native components, and first-party proprietary metadata
- **Distribution assumption:** Hosted service exclusively, as recorded in [distribution-decision.md](distribution-decision.md)
- **Implementation rule:** This document does not change the active license checker, its allowlist, dependency exceptions, or CI enforcement.

## 1. Objective

Make routine dependency upgrades predictable without weakening the repository's fail-closed licensing controls.

A routine version update should not require a policy edit when all of the following remain true:

1. The dependency's detected SPDX license expression is unchanged.
2. The dependency remains within an already reviewed package scope and use context.
3. No new bundled, vendored, generated, native, or transitive component changes the compliance profile.
4. Required notices and attribution remain available and are carried into the applicable hosted artifacts.
5. The dependency's distribution and linking characteristics remain within the reviewed deployment model.

A changed license, unknown license, newly bundled component, changed linking model, or changed distribution model must still trigger review. No automated system can guarantee that future upstream metadata or legal obligations will never change.

## 2. Policy architecture

The target design separates policy data, evidence collection, evaluation, and CI presentation.

| Layer | Responsibility | Required behavior |
| --- | --- | --- |
| Policy manifest | Version-independent license-family rules and package-specific constraints | Machine-readable, reviewed, auditable; no silent defaults |
| Exception registry | Narrow, documented exceptions | Explicit package identity, scope, evidence, owner, approval and review date |
| Evidence collectors | Python, npm, OS packages, native libraries and bundled artifacts | Emit versioned inventory and detected license evidence |
| Policy evaluator | Apply SPDX parsing and policy rules to evidence | Deterministic; unknown or incomplete evidence fails closed |
| CI reporting | Explain findings and attach inventories | Actionable package, version, source, detected license, rule and remediation |

The evaluator must not infer approval from a package name, popularity, repository visibility, a permissive-looking free-text label, or an upstream metadata field that cannot be mapped reliably to SPDX.

## 3. Policy manifest model

The eventual manifest should be centrally stored (proposed location: `compliance/license-policy.yml`) and schema-validated. The exact schema and all license-family decisions require project-owner and qualified licensing-counsel review before enforcement.

Proposed fields:

- `schema_version`: version of the policy format.
- `rules`: SPDX identifier or expression-family rules, each with a status, scope, conditions, obligations, and a stable rule ID.
- `package_constraints`: package-specific conditions where a license family alone is insufficient (for example, native extensions, bundled libraries, or a particular distribution channel).
- `exceptions`: narrowly scoped approvals with exact package identity, permitted versions or version range, detected SPDX expression, ecosystem, purpose, artifact/distribution scope, rationale, evidence reference, approver, approval date, review/expiry date, and required notices.
- `scanner_config`: pinned scanner versions and evidence sources, not approval decisions.

Statuses should distinguish at least:

- **approved-with-conditions** — only after documented review, within the recorded scope and obligations;
- **review-required** — no automatic pass until the missing review or evidence is supplied;
- **blocked** — not permitted under the current project policy;
- **unknown** — evidence is missing, ambiguous, malformed, or unrecognized and must fail closed.

This document intentionally does not assign new license families to these statuses. The existing checker remains authoritative until a separately reviewed implementation PR demonstrates parity and receives explicit approval. In particular, no new LGPL, GPL, AGPL, attribution, or other copyleft exception is created here.

## 4. Version-independent approvals and package-specific exceptions

The architecture should avoid requiring an exception entry for every routine version bump. A reviewed license-family rule may cover later versions only when the license expression, use conditions, package role, notices, linking/bundling behavior, and distribution profile remain within the approved scope.

Package-specific constraints take precedence over a general family rule. This is necessary for packages whose distribution characteristics matter independently of their declared license. The `psycopg`, `psycopg-c`, and `psycopg-binary` packages must remain separately identified and assessed; approval for one must never imply approval for another.

Existing exact-version entries in `THIRD_PARTY_LICENSES.md` must not be broadened or silently migrated into family-wide approvals. Any migration must preserve current effective decisions, include parity tests, and be reviewed as its own change.

## 5. Evidence collection coverage

The target inventory must cover more than top-level package manifests.

### Python

- Direct and transitive installed distributions.
- Installed package name and version, normalized SPDX expression, and metadata source.
- Bundled wheels, native extensions, and libraries included in wheels or application images.
- Python dependency resolution must be reproducible; CI must not silently rewrite committed dependency inputs.

### npm

- Production dependency trees for each deployed workspace (currently `voice-worker` and `web`).
- Exact package identity and version from the committed lockfile.
- License evidence for nested dependencies and bundled assets.
- Use `npm ci`; do not accept a generated lockfile diff as an incidental CI side effect.

### Container images and operating-system packages

- Inventory both API and worker images, including the base image, distro packages, shared libraries, and native components.
- Record package name, version, source package where available, license evidence, and image digest.
- Include libraries installed indirectly by Python wheels or build steps where they are present in the final runtime image.
- Generate an SBOM for each image and retain it with the CI run.
- Select and pin an SBOM generator and license-evidence scanner only after a proof-of-coverage exercise against both final images. Tool output is evidence, not legal approval.

The hosted-only distribution decision is an input to counsel's assessment, not an automatic conclusion that no conveyance or notice obligations can arise. Render and Railway hosting arrangements and final image contents remain subject to the separate pending review recorded in the distribution decision.

## 6. SPDX evaluation and failure semantics

- Parse SPDX expressions according to the SPDX grammar; do not use substring or fuzzy matching.
- Preserve the current parser's tested behavior during the first migration: AND requires every component to pass, OR is evaluated using the current approved-choice semantics, and WITH requires an explicitly permitted base-license/exception pair.
- Treat missing, malformed, ambiguous, or unrecognized expressions as failures with a specific reason.
- Normalize legacy labels only through reviewed, exact aliases. Do not guess a license from a package description or repository URL.
- Where multiple metadata sources disagree, report the conflict and require review rather than selecting the most permissive result.
- A package's policy result must include the rule ID and the evidence source that caused the result.

Any proposed change to SPDX expression semantics must be separately documented and tested; it must not be bundled into a scanner migration.

## 7. CI workflow design

The target CI workflow should:

1. Run on pull requests that modify dependency declarations, lockfiles, license metadata, Dockerfiles, base-image references, scanner configuration, policy files, or relevant build scripts.
2. Also run on relevant changes to the inventory/evaluator itself.
3. Use read-only repository permissions and pinned scanner/tool versions.
4. Install from committed lockfiles or otherwise reproducible dependency inputs.
5. Collect Python, npm, and final-image inventories.
6. Evaluate all inventories against the same policy manifest.
7. Fail on blocked, unknown, out-of-scope, or incomplete evidence.
8. Upload machine-readable SBOMs and human-readable reports as short-retention CI artifacts.
9. Report the exact dependency, version, ecosystem, license evidence, policy rule, and reason for every failure.
10. Avoid credentials, deployment steps, environment approvals, or infrastructure changes.

CI must not silently edit `THIRD_PARTY_LICENSES.md`, update dependencies, create exceptions, or rewrite lockfiles. A passing scan is not a legal opinion and does not replace required human review.

## 8. Regression and acceptance tests

Before replacing the current checker, tests must prove:

- The new manifest reproduces every current allowlist and exception decision without widening approvals.
- A routine version bump with unchanged license and unchanged package/distribution profile does not require a policy-file edit.
- A license change, new dependency, unknown/missing license, conflicting metadata, malformed SPDX expression, or newly bundled component fails with a clear explanation.
- Package-specific constraints override generic family rules.
- Exceptions fail when package identity, ecosystem, version scope, license expression, artifact scope, approval state, or review date does not match.
- Expired or withdrawn exceptions fail.
- Python, npm, API image, and worker image inventories are all evaluated.
- CI is read-only, does not modify lockfiles, and does not deploy or alter hosting infrastructure.

## 9. Staged implementation plan

1. **Policy inventory and parity:** Extract the current checker decisions and exact exceptions into test fixtures. Do not change enforcement.
2. **Manifest and schema:** Add a versioned policy format with validation. Populate only decisions already explicitly approved; keep unresolved cases blocked/review-required.
3. **Evaluator migration:** Implement the manifest evaluator and prove parity with the current checker before switching enforcement.
4. **Python/npm evidence hardening:** Improve reproducibility, metadata-conflict reporting, and actionable CI output.
5. **Image SBOM coverage:** Prove inventory completeness for both final Docker images, then add the pinned scanners and reports.
6. **Exception lifecycle:** Add review dates, evidence links, owner approvals, and expiry/withdrawal tests.
7. **Enforcement cutover:** Replace the legacy evaluator only after parity, coverage, and regression gates pass in a separate implementation PR.

Each stage should be an isolated reviewable change. Do not combine this architecture proposal with application runtime changes, dependency upgrades, PR #165, or PR #167.

## 10. Explicit non-goals and safety boundaries

This proposal does not:

- Approve any new license or dependency.
- Change the existing `ALLOWED_LICENSES`, `ALLOWED_EXCEPTIONS`, or `THIRD_PARTY_LICENSES.md` entries.
- Grant blanket or version-independent LGPL approval.
- Decide the legal status of hosted images or the Render/Railway provider arrangements.
- Replace legal review of package licenses, bundled libraries, attribution, linking, or distribution.
- Modify Dockerfiles, base images, lockfiles, dependency versions, runtime code, GitHub Actions workflows, CI permissions, secrets, hosting settings, or deployments.
- Merge, close, retarget, or otherwise modify PR #165 or PR #167.

## 11. Approval gates

Implementation should not begin until the project owner has reviewed this architecture. Before any license-family rule or exception is enabled, obtain documented approval for the specific license, scope, obligations, and distribution profile. The hosted-only distribution assessment, final API/worker image inventory, and separate Psycopg technical/legal assessment remain independent gates.
