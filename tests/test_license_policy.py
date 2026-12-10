import pytest

from scripts.check_license_policy import (
    LicenseExpressionError,
    SPDXParser,
    attribution_exception_approved,
    is_first_party_npm,
    is_first_party_python,
    license_ok,
    normalize_legacy,
    python_license_exception_approved,
)


@pytest.mark.parametrize("expression", [
    "MIT",
    "Apache-2.0",
    "MPL-2.0",
    "MIT-0",
    "(AFL-2.1 OR BSD-3-Clause)",
    "Apache-2.0 OR (GPL-3.0-only AND MIT)",
])
def test_approved_license_or_approved_alternative(expression):
    assert license_ok(expression)


@pytest.mark.parametrize("expression", [
    "GPL-3.0-only",
    "LGPL-3.0-only",
    "CC-BY-4.0",
    "UNKNOWN",
    "UNLICENSED",
    "",
    "MIT License Extra",
    "MIT AND GPL-3.0-only",
])
def test_blocked_unknown_or_unapproved_license(expression):
    assert not license_ok(expression)


def test_and_requires_every_license_to_be_approved():
    assert license_ok("MIT AND BSD-3-Clause")
    assert not license_ok("MIT AND LGPL-3.0-only")


def test_or_accepts_an_approved_choice_but_not_when_both_are_unapproved():
    assert license_ok("AFL-2.1 OR BSD-3-Clause")
    assert not license_ok("GPL-3.0-only OR LGPL-3.0-only")


def test_parentheses_and_precedence_follow_spdx_grammar():
    assert license_ok("GPL-3.0-only OR (MIT AND BSD-3-Clause)")
    assert not license_ok("(GPL-3.0-only OR MIT) AND LGPL-3.0-only")


def test_with_requires_an_explicitly_approved_exception():
    assert not license_ok("Apache-2.0 WITH LLVM-exception")


@pytest.mark.parametrize(("legacy", "expected"), [
    ("Apache Software License", "Apache-2.0"),
    ("Mozilla Public License 2.0 (MPL 2.0)", "MPL-2.0"),
    ("Apache Software License; MIT License", "Apache-2.0 AND MIT"),
    ("BSD License", "BSD-3-Clause"),
    ("3-Clause BSD License", "BSD-3-Clause"),
    ("GNU Lesser General Public License v3 (LGPLv3)", "LGPL-3.0-only"),
    ("Creative Commons Attribution 4.0 International", "CC-BY-4.0"),
])
def test_exact_legacy_aliases(legacy, expected):
    assert normalize_legacy(legacy) == expected
    if expected in {"LGPL-3.0-only", "CC-BY-4.0"}:
        assert not license_ok(legacy)


@pytest.mark.parametrize("expression", [
    "MIT AND",
    "(MIT OR BSD-3-Clause",
    "MIT OR )",
    "MIT / BSD",
])
def test_malformed_spdx_expressions_are_rejected(expression):
    with pytest.raises(LicenseExpressionError):
        SPDXParser(expression).parse()



def test_first_party_python_requires_exact_proprietary_project_metadata():
    project = {"name": "agent-platform", "license": "LicenseRef-Proprietary"}
    assert is_first_party_python("agent-platform", project)
    assert not is_first_party_python("another-package", project)
    assert not is_first_party_python("agent-platform", {"name": "agent-platform", "license": "MIT"})


def test_first_party_npm_requires_exact_private_unlicensed_package_identity():
    package = {
        "name": "agent-platform-voice-worker",
        "version": "0.1.0",
        "private": True,
        "license": "UNLICENSED",
    }
    assert is_first_party_npm("agent-platform-voice-worker@0.1.0", package)
    assert not is_first_party_npm("agent-platform-voice-worker@0.2.0", package)
    web_package = {"name": "agent-platform-web", "private": True, "license": "UNLICENSED"}
    assert is_first_party_npm("agent-platform-web@0.0.0", web_package)
    assert not is_first_party_npm("other-package@0.0.0", web_package)
    assert not is_first_party_npm(
        "agent-platform-voice-worker@0.1.0",
        {**package, "private": False},
    )
    assert not is_first_party_npm(
        "agent-platform-voice-worker@0.1.0",
        {**package, "license": "MIT"},
    )



def test_attribution_license_requires_exact_versioned_approval_record():
    package = "caniuse-lite@1.0.30001829"
    assert not attribution_exception_approved(package, "CC-BY-4.0", "## Approved exceptions\nNone currently.")
    record = "Approved attribution exception: caniuse-lite@1.0.30001829 | CC-BY-4.0 | Preserve upstream copyright and license notices and provide required attribution in THIRD_PARTY_LICENSES.md and shipped distributions."
    assert attribution_exception_approved(package, "CC-BY-4.0", record)
    assert not attribution_exception_approved(package, "CC-BY-3.0", record)
    assert not attribution_exception_approved("caniuse-lite@1.0.30001830", "CC-BY-4.0", record)


def test_python_lgpl_exceptions_are_exact_to_package_version_and_license():
    record = "\\n".join([
        "Approved Python license exception: psycopg@3.3.9 | LGPL-3.0-only | Python adapter exception.",
        "Approved Python license exception: psycopg-binary@3.3.9 | LGPL-3.0-only | Bundled libpq exception.",
        "Approved Python license exception: psycopg@3.3.10 | LGPL-3.0-only | Exact-version project-owner approval.",
    ])
    assert python_license_exception_approved("psycopg", "3.3.9", "LGPL-3.0-only", record)
    assert python_license_exception_approved("psycopg-binary", "3.3.9", "LGPL-3.0-only", record)
    assert python_license_exception_approved("psycopg", "3.3.10", "LGPL-3.0-only", record)
    assert not python_license_exception_approved("psycopg", "3.3.11", "LGPL-3.0-only", record)
    assert not python_license_exception_approved("psycopg-binary", "3.3.10", "LGPL-3.0-only", record)
    assert not python_license_exception_approved("psycopg3", "3.3.9", "LGPL-3.0-only", record)
    assert not python_license_exception_approved("psycopg", "3.3.9", "GPL-3.0-only", record)
    assert not python_license_exception_approved("psycopg-binary", "3.3.9", "MIT", record)
    assert not python_license_exception_approved("psycopg", "", "LGPL-3.0-only", record)
