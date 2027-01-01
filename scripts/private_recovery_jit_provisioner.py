"""Provision one ephemeral GitHub JIT runner for an already-queued recovery job.

The host adapter is provider-specific and is supplied by the trusted external
provisioning environment. This controller never creates cloud infrastructure
itself and never dispatches a workflow.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


API = "https://api.github.com"
RUNNER_GROUP_NAME = "railway-private-recovery-jit"
REQUIRED_LABELS = {"self-hosted", "linux", "x64", "railway-private-recovery"}
ALLOWED_WORKFLOWS = {
    ".github/workflows/production-recovery-inventory-private-runner.yml",
    ".github/workflows/private-recovery-network-probe.yml",
}


class ProvisioningError(RuntimeError):
    """A fail-closed provisioning or lifecycle error."""


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ProvisioningError(f"required setting {name} is missing")
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    if not raw.isdigit() or int(raw) < 1:
        raise ProvisioningError(f"{name} must be a positive integer")
    return int(raw)


def load_config() -> dict[str, Any]:
    repo = _required("GITHUB_REPOSITORY")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ProvisioningError("GITHUB_REPOSITORY is malformed")
    organization = _required("GITHUB_ORGANIZATION")
    if repo.split("/", 1)[0].lower() != organization.lower():
        raise ProvisioningError("repository must be transferred to the configured GitHub organization")
    token = _required("GITHUB_APP_INSTALLATION_TOKEN")
    group_id = _required("GITHUB_RUNNER_GROUP_ID")
    if not group_id.isdigit():
        raise ProvisioningError("GITHUB_RUNNER_GROUP_ID must be numeric")
    run_id = _required("EXPECTED_WORKFLOW_RUN_ID")
    job_id = _required("EXPECTED_WORKFLOW_JOB_ID")
    if not run_id.isdigit() or not job_id.isdigit():
        raise ProvisioningError("expected workflow run and job IDs must be numeric")
    adapter = Path(_required("PRIVATE_RUNNER_HOST_ADAPTER"))
    if not adapter.is_absolute() or not adapter.is_file() or not os.access(adapter, os.X_OK):
        raise ProvisioningError("PRIVATE_RUNNER_HOST_ADAPTER must be an executable absolute path")
    return {
        "repo": repo,
        "organization": organization,
        "token": token,
        "group_id": int(group_id),
        "run_id": int(run_id),
        "job_id": int(job_id),
        "adapter": str(adapter),
        "online_timeout": _positive_int("RUNNER_ONLINE_TIMEOUT_SECONDS", 180),
        "job_timeout": _positive_int("RUNNER_JOB_TIMEOUT_SECONDS", 1200),
        "cleanup_timeout": _positive_int("RUNNER_CLEANUP_TIMEOUT_SECONDS", 180),
        "poll_interval": _positive_int("RUNNER_POLL_INTERVAL_SECONDS", 5),
    }


def github_request(
    config: dict[str, Any],
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    allow_404: bool = False,
) -> dict[str, Any] | None:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        API + path,
        data=body,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {config['token']}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "agent-platform-private-recovery-provisioner",
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except HTTPError as exc:
        if allow_404 and exc.code == 404:
            return None
        raise ProvisioningError(f"GitHub API request failed: {method} {path} (HTTP {exc.code})") from None
    except (URLError, TimeoutError, ValueError):
        raise ProvisioningError(f"GitHub API request failed: {method} {path}") from None


def validate_runner_group(config: dict[str, Any]) -> None:
    repo = config["repo"]
    group_id = config["group_id"]
    organization = config["organization"]
    org = github_request(config, "GET", f"/orgs/{organization}")
    if not org or org.get("login", "").lower() != organization.lower():
        raise ProvisioningError("configured GitHub owner is not an accessible organization")
    group = github_request(
        config, "GET", f"/orgs/{organization}/actions/runner-groups/{group_id}"
    )
    if not group or group.get("name") != RUNNER_GROUP_NAME:
        raise ProvisioningError("configured runner group is not the dedicated recovery group")
    if group.get("visibility") != "selected":
        raise ProvisioningError("runner group must be restricted to selected repositories")
    if group.get("restricted_to_workflows") is not True:
        raise ProvisioningError("runner group must be restricted to approved workflows")
    selected_workflows = set(group.get("selected_workflows") or [])
    required_workflows = {
        f"{repo}/{path}@refs/heads/main" for path in ALLOWED_WORKFLOWS
    }
    if selected_workflows != required_workflows:
        raise ProvisioningError("runner group workflow allowlist must exactly match the reviewed main-branch recovery workflows")

    repository = github_request(config, "GET", f"/repos/{repo}")
    repo_id = repository.get("id") if repository else None
    if not isinstance(repo_id, int):
        raise ProvisioningError("could not verify repository identity for runner-group scope")
    expected_public_access = repository.get("private") is False
    if group.get("allows_public_repositories") is not expected_public_access:
        raise ProvisioningError("runner group public-repository setting must match repository visibility")
    selected = github_request(
        config,
        "GET",
        f"/orgs/{organization}/actions/runner-groups/{group_id}/repositories?per_page=100",
    )
    selected_ids = sorted(
        item.get("id") for item in (selected or {}).get("repositories", [])
        if isinstance(item.get("id"), int)
    )
    if (selected or {}).get("total_count") != 1 or selected_ids != [repo_id]:
        raise ProvisioningError("runner group must be scoped exclusively to this repository")


def validate_queued_job(config: dict[str, Any]) -> str:
    repo = config["repo"]
    run = github_request(
        config, "GET", f"/repos/{repo}/actions/runs/{config['run_id']}"
    )
    if not run or run.get("event") != "workflow_dispatch":
        raise ProvisioningError("expected workflow run is missing or not manually dispatched")
    # GitHub workflow-run paths may append @refs/heads/<branch>.
    workflow_path = (run.get("path") or "").split("@", 1)[0]
    if workflow_path not in ALLOWED_WORKFLOWS or run.get("head_branch") != "main":
        raise ProvisioningError("workflow path is not allowlisted or dispatch must target main")

    jobs = github_request(
        config,
        "GET",
        f"/repos/{repo}/actions/runs/{config['run_id']}/jobs?per_page=100",
    )
    matches = [
        item for item in (jobs or {}).get("jobs", [])
        if item.get("id") == config["job_id"]
    ]
    if len(matches) != 1:
        raise ProvisioningError("expected workflow job was not found")
    job = matches[0]
    if job.get("status") != "queued":
        raise ProvisioningError("expected workflow job is not queued")
    labels = set(job.get("labels") or [])
    if not REQUIRED_LABELS.issubset(labels):
        raise ProvisioningError("queued job does not request the recovery runner labels")
    if job.get("runner_id") is not None:
        raise ProvisioningError("queued job is already assigned to a runner")
    return workflow_path


def invoke_host_adapter(config: dict[str, Any], action: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            [config["adapter"], action],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ProvisioningError(f"host adapter {action} operation failed") from None
    if completed.returncode != 0:
        raise ProvisioningError(f"host adapter {action} operation failed")
    try:
        result = json.loads(completed.stdout)
    except (TypeError, ValueError):
        raise ProvisioningError(f"host adapter {action} returned invalid JSON") from None
    if not isinstance(result, dict):
        raise ProvisioningError(f"host adapter {action} returned an invalid response")
    return result


def wait_for_runner(
    config: dict[str, Any], runner_id: int, *, online: bool, timeout: int
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout
    path = f"/orgs/{config['organization']}/actions/runners/{runner_id}"
    while time.monotonic() < deadline:
        runner = github_request(config, "GET", path, allow_404=True)
        if online and runner and runner.get("status") == "online":
            return runner
        if not online and runner is None:
            return None
        time.sleep(config["poll_interval"])
    raise ProvisioningError("timed out waiting for the expected runner lifecycle state")


def wait_for_job(config: dict[str, Any], expected_runner_id: int) -> dict[str, Any]:
    """Wait for completion and prove the exact JIT runner executed this job."""
    deadline = time.monotonic() + config["job_timeout"]
    path = f"/repos/{config['repo']}/actions/jobs/{config['job_id']}"
    while time.monotonic() < deadline:
        job = github_request(config, "GET", path)
        if job:
            assigned_runner_id = job.get("runner_id")
            if assigned_runner_id is not None and assigned_runner_id != expected_runner_id:
                raise ProvisioningError("queued workflow job was assigned to an unexpected runner")
            if job.get("status") == "completed":
                if assigned_runner_id != expected_runner_id:
                    raise ProvisioningError("completed workflow job does not identify the expected JIT runner")
                return job
        time.sleep(config["poll_interval"])
    raise ProvisioningError("timed out waiting for the queued workflow job to finish")


def execute(config: dict[str, Any]) -> int:
    validate_runner_group(config)
    workflow_path = validate_queued_job(config)
    runner_name = f"recovery-jit-{config['run_id']}-{config['job_id']}"
    labels = sorted(REQUIRED_LABELS)
    generated = github_request(
        config,
        "POST",
        f"/orgs/{config['organization']}/actions/runners/generate-jitconfig",
        {
            "name": runner_name,
            "runner_group_id": config["group_id"],
            "labels": labels,
            "work_folder": "_work",
        },
    )
    runner = (generated or {}).get("runner") or {}
    runner_id = runner.get("id")
    encoded_config = (generated or {}).get("encoded_jit_config")
    if not isinstance(runner_id, int) or not isinstance(encoded_config, str) or not encoded_config:
        raise ProvisioningError("GitHub did not return a valid JIT runner configuration")

    host_id: str | None = None
    primary_error: Exception | None = None
    job: dict[str, Any] | None = None
    try:
        provisioned = invoke_host_adapter(
            config,
            "provision",
            {
                "runner_name": runner_name,
                "runner_id": runner_id,
                "runner_group": RUNNER_GROUP_NAME,
                "labels": labels,
                "repository": config["repo"],
                "workflow_path": workflow_path,
                "encoded_jit_config": encoded_config,
                "one_job_only": True,
                "network_requirement": "authorized-railway-private-network",
            },
        )
        host_id = provisioned.get("host_id")
        if not isinstance(host_id, str) or not host_id.strip():
            raise ProvisioningError("host adapter did not return a host_id")
        wait_for_runner(
            config, runner_id, online=True, timeout=config["online_timeout"]
        )
        job = wait_for_job(config, runner_id)
        wait_for_runner(
            config, runner_id, online=False, timeout=config["cleanup_timeout"]
        )
    except Exception as exc:
        primary_error = exc
    finally:
        # Remove any registration that survived cancellation or a failed job.
        try:
            github_request(
                config,
                "DELETE",
                f"/orgs/{config['organization']}/actions/runners/{runner_id}",
                allow_404=True,
            )
        except Exception as exc:
            primary_error = primary_error or exc
        if host_id is not None:
            try:
                destroyed = invoke_host_adapter(
                    config, "destroy", {"host_id": host_id, "runner_id": runner_id}
                )
                if destroyed.get("destroyed") is not True:
                    raise ProvisioningError("host adapter did not attest host destruction")
            except Exception as exc:
                primary_error = primary_error or exc

    if primary_error:
        raise primary_error
    if not job or job.get("conclusion") != "success":
        conclusion = (job or {}).get("conclusion", "unknown")
        raise ProvisioningError(f"workflow job completed without success (conclusion={conclusion})")
    print(
        f"PRIVATE_RECOVERY_JIT=PASS runner_id={runner_id} "
        f"workflow_run_id={config['run_id']} job_id={config['job_id']} host_destroyed=true"
    )
    return 0


def main() -> int:
    try:
        config = load_config()
        return execute(config)
    except Exception as exc:
        # Deliberately omit exception details from adapters, URLs, and credentials.
        print(f"PRIVATE_RECOVERY_JIT=BLOCKED ({type(exc).__name__})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
