#!/usr/bin/env python3
"""Fail CI on missing proprietary metadata or unapproved dependency licenses.

The parser implements the SPDX expression grammar (AND binds tighter than OR).
Legacy package-manager display strings are normalized only through exact aliases;
unknown strings and identifiers remain rejected.
"""
import argparse
import importlib.metadata
import json
import re
import sys
from pathlib import Path

# SPDX identifiers approved for dependency use. Keep this list deliberately small.
ALLOWED_LICENSES = {
    "MIT", "ISC", "BSD-2-Clause", "BSD-3-Clause",
    "Apache-2.0", "PSF-2.0", "MPL-2.0", "Zlib", "CC0-1.0",
    "Unlicense", "BlueOak-1.0.0", "MIT-0",
}
# Exceptions are not implicitly approved by approving the underlying license.
ALLOWED_EXCEPTIONS = set()

# Exact legacy labels emitted by pip-licenses/license-checker and older metadata.
LEGACY_ALIASES = {
    "mit license": "MIT",
    "apache software license": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "mozilla public license 2.0": "MPL-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "bsd license": "BSD-3-Clause",
    "bsd 2-clause license": "BSD-2-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "python software foundation license": "PSF-2.0",
    "psf": "PSF-2.0",
    "psf license": "PSF-2.0",
    "zlib license": "Zlib",
    "unlicense": "Unlicense",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu affero general public license v3": "AGPL-3.0-only",
    "eclipse public license 2.0": "EPL-2.0",
    "creative commons attribution 4.0 international": "CC-BY-4.0",
}

CLASSIFIER_ALIASES = {
    "apache software license": "Apache-2.0",
    "mit license": "MIT",
    "bsd license": "BSD-3-Clause",
    "bsd 2-clause license": "BSD-2-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu affero general public license v3": "AGPL-3.0-only",
    "eclipse public license 2.0": "EPL-2.0",
    "creative commons attribution 4.0 international": "CC-BY-4.0",
}

ATTRIBUTION_LICENSES = {"CC-BY-4.0", "CC-BY-3.0"}
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*|[()]")
SPDX_KEYWORDS = {"AND", "OR", "WITH"}


class LicenseExpressionError(ValueError):
    pass


def normalize_legacy(value):
    """Normalize exact legacy labels; never use substring matching."""
    raw = str(value or "").strip()
    if not raw or raw.upper() in {"UNKNOWN", "UNLICENSED"}:
        return raw
    # pip-licenses joins multiple legacy license classifiers with semicolons.
    # Treat all listed terms as cumulative obligations (AND), not alternatives.
    parts = [part.strip() for part in raw.split(";") if part.strip()]
    normalized = []
    for part in parts:
        alias = LEGACY_ALIASES.get(part.casefold())
        normalized.append(alias or part)
    return " AND ".join(normalized)


def tokenize(expression):
    tokens = []
    cursor = 0
    for match in TOKEN_RE.finditer(expression):
        if expression[cursor:match.start()].strip():
            raise LicenseExpressionError(
                f"invalid SPDX syntax near {expression[cursor:match.start()]!r}"
            )
        tokens.append(match.group(0))
        cursor = match.end()
    if expression[cursor:].strip():
        raise LicenseExpressionError(f"invalid SPDX syntax near {expression[cursor:]!r}")
    if not tokens:
        raise LicenseExpressionError("empty license expression")
    return tokens


class SPDXParser:
    def __init__(self, expression):
        self.tokens = tokenize(expression)
        self.index = 0

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def take(self):
        token = self.peek()
        if token is None:
            raise LicenseExpressionError("unexpected end of SPDX expression")
        self.index += 1
        return token

    def parse(self):
        result = self.parse_or()
        if self.peek() is not None:
            raise LicenseExpressionError(f"unexpected token {self.peek()!r}")
        return result

    def parse_or(self):
        node = self.parse_and()
        while self.peek() == "OR":
            self.take()
            node = ("OR", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_with()
        while self.peek() == "AND":
            self.take()
            node = ("AND", node, self.parse_with())
        return node

    def parse_with(self):
        node = self.parse_atom()
        if self.peek() == "WITH":
            self.take()
            exception = self.take()
            if exception in SPDX_KEYWORDS or exception in {"(", ")"}:
                raise LicenseExpressionError("expected SPDX exception identifier after WITH")
            node = ("WITH", node, exception)
        return node

    def parse_atom(self):
        token = self.take()
        if token == "(":
            node = self.parse_or()
            if self.take() != ")":
                raise LicenseExpressionError("expected closing parenthesis")
            return node
        if token == ")" or token in SPDX_KEYWORDS:
            raise LicenseExpressionError(f"unexpected token {token!r}")
        return ("LICENSE", token)


def expression_allowed(node):
    kind = node[0]
    if kind == "LICENSE":
        return node[1] in ALLOWED_LICENSES
    if kind == "AND":
        return expression_allowed(node[1]) and expression_allowed(node[2])
    if kind == "OR":
        return expression_allowed(node[1]) or expression_allowed(node[2])
    if kind == "WITH":
        base = node[1]
        return (
            base[0] == "LICENSE"
            and base[1] in ALLOWED_LICENSES
            and (base[1], node[2]) in ALLOWED_EXCEPTIONS
        )
    return False


def license_ok(value):
    if not value or str(value).strip().upper() in {"UNKNOWN", "UNLICENSED"}:
        return False
    normalized = normalize_legacy(value)
    try:
        return expression_allowed(SPDXParser(normalized).parse())
    except LicenseExpressionError:
        return False


def installed_python_license(name):
    """Resolve missing pip-licenses values from installed distribution metadata."""
    try:
        metadata = importlib.metadata.distribution(name).metadata
    except importlib.metadata.PackageNotFoundError:
        return None

    expression = metadata.get("License-Expression")
    if expression and expression.strip().upper() != "UNKNOWN":
        return expression

    legacy = metadata.get("License")
    if legacy and legacy.strip().upper() != "UNKNOWN":
        return legacy

    classifiers = metadata.get_all("Classifier") or []
    licenses = []
    prefix = "License :: OSI Approved :: "
    for classifier in classifiers:
        if classifier.startswith(prefix):
            label = classifier[len(prefix):].strip()
            mapped = CLASSIFIER_ALIASES.get(label.casefold())
            if mapped:
                licenses.append(mapped)
    if licenses:
        # Multiple Trove license classifiers are treated cumulatively, which is
        # stricter than assuming they are interchangeable alternatives.
        return " AND ".join(dict.fromkeys(licenses))
    return None


def load_json(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def is_first_party_python(name, pyproject):
    return (
        name.casefold().replace("_", "-") == pyproject.get("name", "").casefold().replace("_", "-")
        and pyproject.get("license") == "LicenseRef-Proprietary"
    )


def is_first_party_npm(package, package_data):
    name = package_data.get("name")
    version = package_data.get("version")
    identity_matches = (
        package == f"{name}@{version}"
        if version
        else isinstance(name, str) and package.startswith(f"{name}@")
    )
    return (
        identity_matches
        and package_data.get("private") is True
        and package_data.get("license") == "UNLICENSED"
    )


def attribution_exception_approved(package, license_id, third_party_text):
    marker = f"Approved attribution exception: {package} | {license_id} |"
    return marker in third_party_text


def python_license_exception_approved(package, version, license_id, third_party_text):
    """Require exact package, installed version, and SPDX license for Python exceptions."""
    if not package or not version:
        return False
    marker = f"Approved Python license exception: {package}@{version} | {license_id} |"
    return marker in third_party_text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--python-json", required=True)
    parser.add_argument("--npm-json", required=True, help="Comma-separated npm audit JSON files")
    args = parser.parse_args()
    failures = []

    pyproject_text = Path("pyproject.toml").read_text(encoding="utf-8")
    try:
        import tomllib
        pyproject = tomllib.loads(pyproject_text).get("project", {})
    except (ImportError, ValueError):
        pyproject = {}

    python_items = load_json(args.python_json)
    third_party_text = Path("THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    for item in python_items:
        name = item.get("Name", item.get("name", "unknown-python-package"))
        lic = item.get("License", item.get("license", ""))
        if is_first_party_python(name, pyproject):
            continue
        if not lic or str(lic).strip().upper() == "UNKNOWN":
            lic = installed_python_license(name) or lic
        version = item.get("Version", item.get("version", ""))
        normalized_license = normalize_legacy(lic)
        if not license_ok(lic) and not python_license_exception_approved(name, version, normalized_license, third_party_text):
            failures.append(f"Python dependency {name}: unapproved/unknown license {lic!r}")

    npm_root_packages = {
        package_data.get("name"): package_data
        for package_data in (
            load_json("voice-worker/package.json"),
            load_json("web/package.json"),
        )
    }

    for npm_path in args.npm_json.split(","):
        npm_path = npm_path.strip()
        npm_items = load_json(npm_path)
        for package, info in npm_items.items():
            lic = info.get("licenses") if isinstance(info, dict) else info
            first_party = next(
                (
                    package_data for package_data in npm_root_packages.values()
                    if is_first_party_npm(package, package_data)
                ),
                None,
            )
            if first_party and is_first_party_npm(package, first_party):
                continue
            if not license_ok(lic):
                normalized_license = normalize_legacy(lic)
                if (
                    normalized_license in ATTRIBUTION_LICENSES
                    and attribution_exception_approved(package, normalized_license, third_party_text)
                ):
                    continue
                if normalized_license in ATTRIBUTION_LICENSES:
                    reason = "attribution license requires an approved, version-specific entry in THIRD_PARTY_LICENSES.md"
                else:
                    reason = "unapproved/unknown license"
                failures.append(f"npm dependency {package} ({npm_path}): {reason} {lic!r}")

    for package_file in ("voice-worker/package.json", "web/package.json"):
        package_data = load_json(package_file)
        # If the package is present in the report, its exact package identity
        # must satisfy the private + UNLICENSED first-party rule.
        for npm_path in args.npm_json.split(","):
            npm_items = load_json(npm_path.strip())
            for package in npm_items:
                if package.startswith(f"{package_data.get('name')}@") and not is_first_party_npm(package, package_data):
                    failures.append(f"{package_file}: first-party package must be private and UNLICENSED")

        if package_data.get("private") is not True or package_data.get("license") != "UNLICENSED":
            failures.append(f"{package_file}: expected private=true and license='UNLICENSED'")

    if pyproject.get("license") != "LicenseRef-Proprietary":
        failures.append("pyproject.toml: missing LicenseRef-Proprietary metadata")
    license_text = Path("LICENSE").read_text(encoding="utf-8")
    if "Proprietary License" not in license_text or "All rights reserved." not in license_text:
        failures.append("LICENSE: proprietary notice missing")
    readme = Path("README.md").read_text(encoding="utf-8")
    if "## License and intellectual property" not in readme:
        failures.append("README.md: ownership notice missing")

    if failures:
        print("\n".join(f"FAIL: {failure}" for failure in failures), file=sys.stderr)
        return 1
    print("License metadata and third-party license policy checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
