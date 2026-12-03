from __future__ import annotations

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from scripts import probe_platform_twilio as probe_script


class PlatformTwilioProbeTests(unittest.TestCase):
    def run_main(self, *, sid: str, token: str):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": sid, "TWILIO_AUTH_TOKEN": token}, clear=False):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = probe_script.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_token_is_not_configured_without_network_call(self):
        with patch.object(probe_script, "expected_account_sid", return_value="AC" + "1" * 32):
            with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": "AC" + "1" * 32, "TWILIO_AUTH_TOKEN": ""}, clear=False):
                with patch.object(probe_script, "urlopen") as network:
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = probe_script.main()
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue().splitlines(), ["ok", "not_configured"])
        network.assert_not_called()

    def test_sid_mismatch_fails_closed_before_network_call(self):
        with patch.object(probe_script, "expected_account_sid", return_value="AC" + "1" * 32):
            with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": "AC" + "2" * 32, "TWILIO_AUTH_TOKEN": "fake-secret"}, clear=False):
                with patch.object(probe_script, "urlopen") as network:
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = probe_script.main()
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue().splitlines(), ["mismatch"])
        network.assert_not_called()

    def test_fake_token_never_appears_in_stdout_or_stderr(self):
        fake_token = "FAKE_TWILIO_SECRET_DO_NOT_LEAK"
        sid = "AC" + "1" * 32
        response = type("Response", (), {"status": 200, "__enter__": lambda self: self, "__exit__": lambda self, *args: None})()
        with patch.object(probe_script, "expected_account_sid", return_value=sid):
            with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": sid, "TWILIO_AUTH_TOKEN": fake_token}, clear=False):
                with patch.object(probe_script, "urlopen", return_value=response) as network:
                    code, stdout, stderr = self.run_main(sid=sid, token=fake_token)
        self.assertEqual(code, 0)
        self.assertEqual(stdout.splitlines(), ["ok", "ok"])
        self.assertEqual(stderr, "")
        self.assertNotIn(fake_token, stdout)
        self.assertNotIn(fake_token, stderr)
        network.assert_called_once()
        self.assertEqual(network.call_args.kwargs["timeout"], 5)

    def test_provider_exception_is_sanitized(self):
        sid = "AC" + "1" * 32
        with patch.object(probe_script, "expected_account_sid", return_value=sid):
            with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": sid, "TWILIO_AUTH_TOKEN": "fake-secret"}, clear=False):
                with patch.object(probe_script, "urlopen", side_effect=RuntimeError("sensitive provider response")):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = probe_script.main()
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue().splitlines(), ["ok", "failed"])
        self.assertNotIn("sensitive provider response", output.getvalue())


if __name__ == "__main__":
    unittest.main()
