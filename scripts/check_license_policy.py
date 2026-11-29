#!/usr/bin/env python3
"""Fail CI on missing proprietary metadata or unapproved dependency licenses."""
import argparse
import json
import re
import sys
from pathlib import Path

ALLOWED = {
    "MIT", "MIT LICENSE", "ISC", "BSD", "BSD LICENSE", "BSD 2-CLAUSE",
    "BSD 3-CLAUSE", "BSD-2-CLAUSE", "BSD-3-CLAUSE", "APACHE", "APACHE 2.0",
    "APACHE-2.0", "PYTHON SOFTWARE FOUNDATION LICENSE", "PSF", "PSF-2.0",
    "MOZILLA PUBLIC LICENSE 2.0", "MPL-2.0", "ZLIB", "ZLIB LICENSE",
    "CC0-1.0", "UNLICENSE", "PUBLIC DOMAIN", "BLUEOAK-1.0.0",
}
BLOCKED = re.compile(r"\b(GPL|AGPL|LGPL|SSPL|NON.?COMMERCIAL|CC-BY-SA|CC-BY-NC|EPL|OSL|CDDL)\b", re.I)

def normalize(value):
    return str(value or "").strip().upper().replace("_", "-")

def license_ok(value):
    if not value or BLOCKED.search(value):
        return False
    parts = re.split(r"\s+(?:OR|AND)\s+|\s*[,;]\s*", value, flags=re.I)
    for part in parts:
        cleaned = part.strip().strip("()")
        if not cleaned:
            continue
        norm = normalize(cleaned)
        if norm in ALLOWED:
            continue
        if any(allowed in norm for allowed in ("MIT", "BSD", "APACHE-2.0", "ISC", "MPL-2.0", "PSF", "ZLIB", "CC0-1.0")):
            continue
        return False
    return True

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--python-json", required=True)
    p.add_argument("--npm-json", required=True, help="Comma-separated npm audit JSON files")
    args = p.parse_args()
    failures = []
    python_items = load_json(args.python_json)
    for item in python_items:
        name = item.get("Name", item.get("name", "unknown-python-package"))
        lic = item.get("License", item.get("license", ""))
        if not license_ok(lic):
            failures.append(f"Python dependency {name}: unapproved/unknown license {lic!r}")
    for npm_path in args.npm_json.split(","):
        npm_items = load_json(npm_path.strip())
        for package, info in npm_items.items():
            lic = info.get("licenses") if isinstance(info, dict) else info
            if not license_ok(lic):
                failures.append(f"npm dependency {package} ({npm_path.strip()}): unapproved/unknown license {lic!r}")
    for path in ("voice-worker/package.json", "web/package.json"):
        data = load_json(path)
        if data.get("license") != "UNLICENSED":
            failures.append(f"{path}: expected license metadata 'UNLICENSED'")
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
    if not re.search(r'(?m)^license\s*=\s*"LicenseRef-Proprietary"\s*$', pyproject):
        failures.append("pyproject.toml: missing LicenseRef-Proprietary metadata")
    license_text = Path("LICENSE").read_text(encoding="utf-8")
    if "Proprietary License" not in license_text or "All rights reserved." not in license_text:
        failures.append("LICENSE: proprietary notice missing")
    readme = Path("README.md").read_text(encoding="utf-8")
    if "## License and intellectual property" not in readme:
        failures.append("README.md: ownership notice missing")
    if failures:
        print("\n".join(f"FAIL: {item}" for item in failures), file=sys.stderr)
        return 1
    print("License metadata and third-party license policy checks passed.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
