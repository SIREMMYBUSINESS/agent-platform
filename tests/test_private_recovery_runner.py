from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from scripts.run_private_production_recovery_inventory import validate_environment


BASE_ENV = {
    "DATABASE_URL": "postgresql://readonly:secret@db.railway.internal:5432/app",
    "DATABASE_SSL_ROOT_CERT_B64": "c2FtcGxl",
    "EXPECTED_WORKER_ID": "worker-service-id",
    "PRODUCTION_DEPLOYMENT_SOURCE_SHA": "a" * 40,
    "RUNNER_NAME": "jit-recovery-runner-123",
}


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


if __name__ == "__main__":
    unittest.main()
