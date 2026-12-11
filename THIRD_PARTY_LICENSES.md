# Third-party license review

Agent Platform is proprietary. This does not change, replace, or relicense third-party software.

Before adding, upgrading, or removing dependencies:

1. Review the dependency's license and any bundled assets, models, fonts, datasets, or generated code.
2. Confirm commercial SaaS use and redistribution of bundled artifacts are permitted for the intended use.
3. Reject copyleft, network-copyleft, non-commercial, source-disclosure, or unknown licenses unless the project owner has explicitly approved the specific dependency and compliance plan.
4. Preserve required notices and attribution. Keep required license texts and notices in the applicable distribution artifacts.
5. Record exceptions in this file with dependency name, version, license, scope, rationale, reviewer, and date.
6. Re-run the CI license-policy workflow after dependency changes.

CI parses SPDX expressions using SPDX operator precedence: every term in an AND expression must be approved; an OR expression is accepted when at least one available licensing choice is approved; WITH exceptions require an explicit approved license/exception pair. Legacy package-manager labels are normalized only by exact aliases. Missing metadata is resolved from installed distribution metadata (PEP 639 license expressions, legacy license fields, then recognized OSI Trove classifiers); unresolved metadata remains a hard failure.

First-party packages are excluded from the third-party allowlist only when their exact project/package identity is verified and the repository declares them proprietary/private. This is not a third-party license exception.

Attribution licenses (for example CC-BY-4.0) are not treated as permissive-license allowlist entries. They require a version-specific review entry and preservation of the required attribution notice before CI can pass. After explicit project-owner approval, record the exact package key, SPDX license, and notice obligation on a line in this format: `Approved attribution exception: package@version | CC-BY-4.0 | Preserve the upstream attribution notice in the applicable distribution.` Do not add this marker before the review is complete. Copyleft licenses such as LGPL remain blocked unless the project owner explicitly approves the exact dependency and a compliance plan. Python package exceptions use the exact `Approved Python license exception: package@version | SPDX-ID |` marker. The scanner requires the installed package name, installed version, and SPDX identifier to match exactly; a version upgrade therefore fails closed until the exception is reviewed and updated.

The scanner is a screening control, not legal advice or a substitute for reviewing upstream license texts and transitive obligations.

## Approved exceptions

Approved attribution exception: caniuse-lite@1.0.30001829 | CC-BY-4.0 | Approved as a version-specific data dependency exception. Preserve the upstream copyright and license notices, provide the required attribution, and retain those notices in this file and in every shipped distribution that includes the dependency. This approval does not extend to other `caniuse-lite` versions or to CC-BY-4.0 dependencies generally.

Approved Python license exception: psycopg@3.3.9 | LGPL-3.0-only | Project-owner exception for this exact `psycopg` release only. Unmodified use of the LGPL library does not by itself relicense the proprietary application, but LGPL notice, relinking/replacement, and redistribution obligations must be assessed for each distribution model. Re-review and update this entry for every version upgrade.

Approved Python license exception: psycopg-binary@3.3.9 | LGPL-3.0-only | Project-owner exception for this exact `psycopg-binary` release only. This package bundles compiled code including libpq; before distributing wheels, container images, or other artifacts containing it, obtain legal review of the applicable LGPL-3.0 obligations, preserve required notices and license texts, and ensure recipients can exercise applicable LGPL rights (including replacement/relinking rights where required). Re-review and update this entry for every version upgrade. This is not blanket LGPL approval.

Approved Python license exception: psycopg@3.3.10 | LGPL-3.0-only | Project-owner approval dated 2026-12-11 for this exact `psycopg` adapter release only. This exception does not cover `psycopg-binary` or any other version. Unmodified use of the LGPL library does not by itself relicense the proprietary application, but LGPL notice, relinking/replacement, and redistribution obligations must be assessed for each distribution model. Re-review and update this entry for every version upgrade.
