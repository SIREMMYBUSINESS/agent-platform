from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import independent_backup as backup


class FakeProcess:
    def __init__(self, command, **kwargs):
        self.command = command
        self.returncode = 0
        if command[0] == "pg_dump":
            self.stdout = io.BytesIO(b"postgres-dump-fixture")
        else:
            self.stdout = None
            payload = kwargs["stdin"].read()
            kwargs["stdout"].write(b"age-encrypted:" + payload)

    def wait(self, timeout=None):
        return self.returncode


class IndependentBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.url_file = Path(self.temp.name) / "database-url"
        self.url_file.write_text(
            "postgresql://readonly:secret@example.invalid/db?sslmode=verify-full",
            encoding="utf-8",
        )
        self.env = {
            "BACKUP_DATABASE_URL_FILE": str(self.url_file),
            "BACKUP_AGE_RECIPIENT": "age1example",
            "BACKUP_RCLONE_REMOTE": "vault:agent-platform",
            "PG_DUMP_BIN": "pg_dump",
            "AGE_BIN": "age",
            "RCLONE_BIN": "rclone",
        }

    def test_streams_encrypted_export_then_publishes_manifest(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return type("Result", (), {"returncode": 0})()

        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(backup.shutil, "which", return_value="/bin/fake"), \
             patch.object(backup.subprocess, "Popen", side_effect=FakeProcess), \
             patch.object(backup.subprocess, "run", side_effect=fake_run):
            result = backup.create_backup()

        self.assertEqual(result["ciphertext_bytes"], len(b"age-encrypted:postgres-dump-fixture"))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0][1] == "copyto")
        self.assertTrue(calls[1][1] == "copyto")
        self.assertIn(".dump.age", calls[0][3])
        self.assertIn(".manifest.json", calls[1][3])

    def test_libpq_environment_uses_database_name_not_uri(self):
        with patch.dict(os.environ, self.env, clear=True):
            env = backup._pg_environment(backup._database_url())
        self.assertEqual(env["PGDATABASE"], "db")
        self.assertEqual(env["PGHOST"], "example.invalid")
        self.assertEqual(env["PGUSER"], "readonly")
        self.assertEqual(env["PGPASSWORD"], "secret")
        self.assertEqual(env["PGSSLMODE"], "verify-full")
        self.assertNotIn("postgresql://", env["PGDATABASE"])

    def test_rejects_database_url_without_verified_tls(self):
        self.url_file.write_text(
            "postgresql://user:secret@example.invalid/db?sslmode=require",
            encoding="utf-8",
        )
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertRaisesRegex(backup.BackupError, "certificate-verified TLS"):
                backup._database_url()

    def test_rejects_symlinked_database_url_file(self):
        link = Path(self.temp.name) / "url-link"
        link.symlink_to(self.url_file)
        env = dict(self.env, BACKUP_DATABASE_URL_FILE=str(link))
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(backup.BackupError, "non-symlink"):
                backup._database_url()

    def test_missing_storage_remote_fails_closed(self):
        env = dict(self.env)
        del env["BACKUP_RCLONE_REMOTE"]
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(backup.BackupError, "BACKUP_RCLONE_REMOTE"):
                backup.create_backup()

    def test_manifest_contains_ciphertext_hash_and_no_database_url(self):
        captured = []
        original_write_text = Path.write_text

        def capture_manifest(path, data, *args, **kwargs):
            if path.name.endswith(".manifest.json"):
                captured.append(json.loads(data))
            return original_write_text(path, data, *args, **kwargs)

        def fake_run(command, **kwargs):
            return type("Result", (), {"returncode": 0})()

        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(backup.shutil, "which", return_value="/bin/fake"), \
             patch.object(backup.subprocess, "Popen", side_effect=FakeProcess), \
             patch.object(backup.subprocess, "run", side_effect=fake_run), \
             patch.object(Path, "write_text", new=capture_manifest):
            backup.create_backup()

        self.assertEqual(len(captured), 1)
        self.assertEqual(len(captured[0]["ciphertext_sha256"]), 64)
        self.assertNotIn("database_url", captured[0])
        self.assertNotIn("secret", json.dumps(captured[0]).lower())


if __name__ == "__main__":
    unittest.main()
