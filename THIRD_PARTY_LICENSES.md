# Third-party license review

Agent Platform is proprietary. This does not change, replace, or relicense third-party software.

Before adding, upgrading, or removing dependencies:

1. Review the dependency's license and any bundled assets, models, fonts, datasets, or generated code.
2. Confirm commercial SaaS use and redistribution of bundled artifacts are permitted for the intended use.
3. Reject copyleft, network-copyleft, non-commercial, source-disclosure, or unknown licenses unless the project owner has explicitly approved the specific dependency and compliance plan.
4. Preserve required notices and attribution. Keep required license texts and notices in the applicable distribution artifacts.
5. Record exceptions in this file with dependency name, version, license, scope, rationale, reviewer, and date.
6. Re-run the CI license-policy workflow after dependency changes.

CI scans Python and npm production dependency trees. It uses an allowlist for common permissive licenses and fails on blocked, unknown, or unrecognized license strings. The scanner is a screening control, not legal advice or a substitute for reviewing upstream license texts and transitive obligations.

## Approved exceptions

None currently.
