from __future__ import annotations

import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from scripts.run_private_production_recovery_inventory import validate_environment


ROOT = Path(__file__).resolve().parents[1]
BASE_ENV = {
    "DATABASE_URL": "postgresql://readonly:secret@db.railway.internal:5432/app",
    "DATABASE_SSL_ROOT_CERT_B64": "c2FtcGxl",
    "EXPECTED_WORKER_ID": "worker-service-id",
    "PRODUCTION_DEPLOYMENT_SOURCE_SHA": "a" * 40,
    "RUNNER_NAME": "jit-recovery-runner-123",
}


def _workflow_trigger_names(path: str) -> list[str]:
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    start = next(
        index for index, line in enumerate(lines)
        if line == "on:"
    )
    triggers = []
    for line in lines[start + 1:]:
        if line and not line[0].isspace():
            break
        match = re.match(r"^  ([A-Za-z0-9_-]+):\\s*$", line)
        if match:
            triggers.append(match.group(1))
    return triggers


class PrivateRecoveryRunnerTests(unittest.TestCase):
    def test_accepts_jit_runner_runtime_metadata_and_private_configuration(self):
        with patch.dict(os.environ, BASE_ENV, clear=True):
            validate_environment()

    def test_rejects_missing_github_runner_identity(self):
        env = {key: value for key, value in BASE_ENV.items() if key != "RUNNER_NAME"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "GitHub runner runtime"):
                validate_environment()

    def test_rejects_public_or_non_railway_database_host(self):
        env = {**BASE_ENV, "DATABASE_URL": "postgresql://readonly:secret@db.example.com:5432/app"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Railway private-network hostname"):
                validate_environment()

    def test_rejects_missing_ca(self):
        env = {key: value for key, value in BASE_ENV.items() if key != "DATABASE_SSL_ROOT_CERT_B64"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_SSL_ROOT_CERT_B64"):
                validate_environment()

    def test_rejects_invalid_source_sha(self):
        env = {**BASE_ENV, "PRODUCTION_DEPLOYMENT_SOURCE_SHA": "not-a-sha"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "40 hexadecimal"):
                validate_environment()

    def test_production_inventory_workflow_is_manual_and_explicitly_gated(self):
        path = ".github/workflows/production-recovery-inventory-private-runner.yml"
        workflow = (ROOT / path).read_text(encoding="utf-8")
        self.assertEqual(_workflow_trigger_names(path), ["workflow_dispatch"])
        self.assertIn(
            "authorize_read_only_recovery_inventory:\n"
            "        description:",
            workflow,
        )
        self.assertIn(
            "        required: true\n"
            "        type: boolean\n"
            "        default: false",
            workflow,
        )
        self.assertIn(
            "if: ${{ inputs.authorize_read_only_recovery_inventory == true }}",
            workflow,
        )
        self.assertIn("group: railway-private-recovery-jit", workflow)
        self.assertIn("environment: production", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)

    def test_nonproduction_probe_workflow_is_manual_and_isolated(self):
        path = ".github/workflows/private-recovery-network-probe.yml"
        workflow = (ROOT / path).read_text(encoding="utf-8")
        self.assertEqual(_workflow_trigger_names(path), ["workflow_dispatch"])
        self.assertIn(
            "authorize_nonproduction_network_probe:\n"
            "        description:",
            workflow,
        )
        self.assertIn(
            "        required: true\n"
            "        type: boolean\n"
            "        default: false",
            workflow,
        )
        self.assertIn(
            "if: ${{ inputs.authorize_nonproduction_network_probe == true }}",
            workflow,
        )
        self.assertIn("group: railway-private-recovery-jit", workflow)
        self.assertIn("environment: private-network-validation", workflow)
        self.assertIn("PRIVATE_TEST_DATABASE_URL", workflow)
        self.assertNotIn("PRODUCTION_RECOVERY_DATABASE_URL", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)


if __name__ == "__main__":
    unittest.main()
