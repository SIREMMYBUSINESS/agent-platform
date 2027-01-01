from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import private_recovery_jit_provisioner as provisioner


BASE = {
    "repo": "ExampleOrg/agent-platform",
    "organization": "ExampleOrg",
    "token": "never-print-this",
    "group_id": 42,
    "run_id": 1234,
    "job_id": 5678,
    "adapter": "/tmp/fake-host-adapter",
    "online_timeout": 1,
    "job_timeout": 1,
    "cleanup_timeout": 1,
    "poll_interval": 1,
}


class PrivateRecoveryJitProvisionerTests(unittest.TestCase):
    def test_wait_for_job_requires_the_expected_jit_runner(self):
        completed = {
            "id": BASE["job_id"],
            "status": "completed",
            "conclusion": "success",
            "runner_id": 77,
        }
        with patch.object(provisioner, "github_request", return_value=completed):
            self.assertEqual(provisioner.wait_for_job(BASE, 77), completed)

    def test_wait_for_job_rejects_a_different_runner(self):
        completed = {
            "id": BASE["job_id"],
            "status": "completed",
            "conclusion": "success",
            "runner_id": 88,
        }
        with patch.object(provisioner, "github_request", return_value=completed):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "unexpected runner"):
                provisioner.wait_for_job(BASE, 77)

    def test_wait_for_job_rejects_missing_runner_identity_on_completion(self):
        completed = {
            "id": BASE["job_id"],
            "status": "completed",
            "conclusion": "success",
            "runner_id": None,
        }
        with patch.object(provisioner, "github_request", return_value=completed):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "does not identify"):
                provisioner.wait_for_job(BASE, 77)

    def test_runner_group_must_be_repository_and_workflow_restricted(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(
                f"{BASE['repo']}/{path}@refs/heads/main"
                for path in provisioner.ALLOWED_WORKFLOWS
            ),
        }
        repository = {"id": 99, "private": False}
        selected = {"total_count": 1, "repositories": [{"id": 99, "private": False}]}
        with patch.object(
            provisioner, "github_request", side_effect=[{"login": "ExampleOrg"}, group, repository, selected]
        ) as request:
            provisioner.validate_runner_group(BASE)
        self.assertEqual(request.call_count, 4)

    def test_runner_group_rejects_unapproved_workflow(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(
                [f"{BASE['repo']}/{path}@refs/heads/main" for path in provisioner.ALLOWED_WORKFLOWS]
                + ["ExampleOrg/agent-platform/.github/workflows/other.yml@refs/heads/main"]
            ),
        }
        with patch.object(
            provisioner, "github_request", side_effect=[{"login": "ExampleOrg"}, group]
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "workflow allowlist"):
                provisioner.validate_runner_group(BASE)

    def test_runner_group_rejects_public_visibility(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "all",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(f"{BASE['repo']}/{path}@refs/heads/main" for path in provisioner.ALLOWED_WORKFLOWS),
        }
        with patch.object(provisioner, "github_request", side_effect=[{"login": "ExampleOrg"}, group]):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "selected repositories"):
                provisioner.validate_runner_group(BASE)

    def test_runner_group_public_access_must_match_public_repo(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": False,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(
                f"{BASE['repo']}/{path}@refs/heads/main"
                for path in provisioner.ALLOWED_WORKFLOWS
            ),
        }
        with patch.object(
            provisioner,
            "github_request",
            side_effect=[{"login": "ExampleOrg"}, group, {"id": 99, "private": False}],
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "public-repository setting"):
                provisioner.validate_runner_group(BASE)

    def test_runner_group_rejects_additional_repository_members(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(f"{BASE['repo']}/{path}@refs/heads/main" for path in provisioner.ALLOWED_WORKFLOWS),
        }
        with patch.object(
            provisioner,
            "github_request",
            side_effect=[{"login": "ExampleOrg"}, group, {"id": 99, "private": False}, {"total_count": 2, "repositories": [{"id": 99, "private": False}, {"id": 100}]}],
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "exclusively"):
                provisioner.validate_runner_group(BASE)

    def test_only_manually_dispatched_allowlisted_workflows_are_eligible(self):
        with patch.object(
            provisioner,
            "github_request",
            side_effect=[
                {"event": "workflow_dispatch", "head_branch": "main",
                 "path": ".github/workflows/private-recovery-network-probe.yml@refs/heads/main"},
                {"jobs": [{
                    "id": 5678,
                    "status": "queued",
                    "labels": sorted(provisioner.REQUIRED_LABELS),
                    "runner_id": None,
                }]},
            ],
        ):
            self.assertEqual(
                provisioner.validate_queued_job(BASE),
                ".github/workflows/private-recovery-network-probe.yml",
            )

    def test_rejects_non_manual_workflow(self):
        with patch.object(provisioner, "github_request", return_value={"event": "push"}):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "not manually dispatched"):
                provisioner.validate_queued_job(BASE)

    def test_rejects_unapproved_workflow_path(self):
        with patch.object(
            provisioner, "github_request",
            return_value={"event": "workflow_dispatch", "path": ".github/workflows/ci.yml"},
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "not allowlisted"):
                provisioner.validate_queued_job(BASE)

    def test_rejects_job_without_required_labels(self):
        with patch.object(
            provisioner, "github_request",
            side_effect=[
                {"event": "workflow_dispatch", "head_branch": "main",
                 "path": ".github/workflows/private-recovery-network-probe.yml"},
                {"jobs": [{"id": 5678, "status": "queued", "labels": ["ubuntu-latest"]}]},
            ],
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "labels"):
                provisioner.validate_queued_job(BASE)

    def test_rejects_job_that_is_not_queued_or_is_already_assigned(self):
        for job in (
            {"id": 5678, "status": "in_progress", "labels": sorted(provisioner.REQUIRED_LABELS)},
            {"id": 5678, "status": "queued", "labels": sorted(provisioner.REQUIRED_LABELS), "runner_id": 7},
        ):
            with self.subTest(job=job), patch.object(
                provisioner, "github_request",
                side_effect=[
                    {"event": "workflow_dispatch",
                     "path": ".github/workflows/private-recovery-network-probe.yml"},
                    {"jobs": [job]},
                ],
            ):
                with self.assertRaises(provisioner.ProvisioningError):
                    provisioner.validate_queued_job(BASE)

    def test_adapter_receives_jit_payload_on_stdin_not_argv(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": '{"host_id":"host-1"}'})()
        with patch.object(provisioner.subprocess, "run", return_value=completed) as run:
            result = provisioner.invoke_host_adapter(
                BASE, "provision", {"encoded_jit_config": "sensitive-one-time-value"}
            )
        self.assertEqual(result, {"host_id": "host-1"})
        self.assertEqual(run.call_args.args[0], [BASE["adapter"], "provision"])
        self.assertIn("sensitive-one-time-value", run.call_args.kwargs["input"])
        self.assertNotIn("sensitive-one-time-value", str(run.call_args.args[0]))

    def test_adapter_stderr_is_not_exposed(self):
        completed = type("Completed", (), {"returncode": 1, "stdout": "", "stderr": "secret details"})()
        with patch.object(provisioner.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "adapter provision operation failed"):
                provisioner.invoke_host_adapter(BASE, "provision", {})

    def test_github_http_error_does_not_expose_response_body(self):
        from urllib.error import HTTPError
        error = HTTPError("https://api.github.com/private", 403, "forbidden", {}, None)
        with patch.object(provisioner, "urlopen", side_effect=error):
            with self.assertRaises(provisioner.ProvisioningError) as raised:
                provisioner.github_request(BASE, "GET", "/repos/example/repo")
        self.assertNotIn("never-print-this", str(raised.exception))
        self.assertNotIn("forbidden", str(raised.exception))


    def test_execute_runs_one_job_and_tears_down_host_and_registration(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(f"{BASE['repo']}/{path}@refs/heads/main" for path in provisioner.ALLOWED_WORKFLOWS),
        }
        responses = [
            {"login": "ExampleOrg"},
            group,
            {"id": 99, "private": False},
            {"total_count": 1, "repositories": [{"id": 99, "private": False}]},
            {"event": "workflow_dispatch", "head_branch": "main",
             "path": ".github/workflows/private-recovery-network-probe.yml@refs/heads/main"},
            {"jobs": [{
                "id": 5678,
                "status": "queued",
                "labels": sorted(provisioner.REQUIRED_LABELS),
                "runner_id": None,
            }]},
            {"runner": {"id": 77}, "encoded_jit_config": "one-time-jit-config"},
            {},
        ]
        with (
            patch.object(provisioner, "github_request", side_effect=responses) as api,
            patch.object(
                provisioner,
                "invoke_host_adapter",
                side_effect=[{"host_id": "ephemeral-1"}, {"destroyed": True}],
            ) as adapter,
            patch.object(
                provisioner,
                "wait_for_runner",
                side_effect=[{"id": 77, "status": "online"}, None],
            ),
            patch.object(
                provisioner,
                "wait_for_job",
                return_value={"status": "completed", "conclusion": "success"},
            ),
        ):
            self.assertEqual(provisioner.execute(BASE), 0)

        self.assertEqual([call.args[1] for call in adapter.call_args_list], ["provision", "destroy"])
        provision_payload = adapter.call_args_list[0].args[2]
        self.assertEqual(provision_payload["encoded_jit_config"], "one-time-jit-config")
        self.assertTrue(provision_payload["one_job_only"])
        self.assertEqual(adapter.call_args_list[1].args[2]["host_id"], "ephemeral-1")
        self.assertEqual(api.call_args_list[-1].args[1], "DELETE")

    def test_execute_attempts_teardown_when_job_wait_fails(self):
        group = {
            "name": provisioner.RUNNER_GROUP_NAME,
            "visibility": "selected",
            "allows_public_repositories": True,
            "restricted_to_workflows": True,
            "selected_workflows": sorted(f"{BASE['repo']}/{path}@refs/heads/main" for path in provisioner.ALLOWED_WORKFLOWS),
        }
        responses = [
            {"login": "ExampleOrg"},
            group,
            {"id": 99, "private": False},
            {"total_count": 1, "repositories": [{"id": 99, "private": False}]},
            {"event": "workflow_dispatch", "head_branch": "main",
             "path": ".github/workflows/private-recovery-network-probe.yml"},
            {"jobs": [{
                "id": 5678,
                "status": "queued",
                "labels": sorted(provisioner.REQUIRED_LABELS),
                "runner_id": None,
            }]},
            {"runner": {"id": 77}, "encoded_jit_config": "one-time-jit-config"},
            {},
        ]
        with (
            patch.object(provisioner, "github_request", side_effect=responses) as api,
            patch.object(
                provisioner,
                "invoke_host_adapter",
                side_effect=[{"host_id": "ephemeral-1"}, {"destroyed": True}],
            ) as adapter,
            patch.object(provisioner, "wait_for_runner", return_value={"id": 77, "status": "online"}),
            patch.object(
                provisioner,
                "wait_for_job",
                side_effect=provisioner.ProvisioningError("job timeout"),
            ),
        ):
            with self.assertRaisesRegex(provisioner.ProvisioningError, "job timeout"):
                provisioner.execute(BASE)

        self.assertEqual([call.args[1] for call in adapter.call_args_list], ["provision", "destroy"])
        self.assertEqual(api.call_args_list[-1].args[1], "DELETE")


if __name__ == "__main__":
    unittest.main()
