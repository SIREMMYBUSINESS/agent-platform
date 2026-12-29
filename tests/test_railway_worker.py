import builtins
import sys
from types import ModuleType

import pytest

import app.workers.railway_entry as railway_entry
from app.workers.railway_entry import _worker_args


def test_railway_worker_uses_only_selected_domain_and_approved_region():
    args = _worker_args({
        "DEPLOYMENT_REGION_ID": "eu-west-1",
        "WORKER_DOMAINS": "inbound",
        "WORKER_CONCURRENCY": "3",
    })

    assert "--concurrency=3" in args
    assert "--queues=agent.control,agent.eu-west-1.inbound,agent.inbound" in args


def test_railway_worker_rejects_unknown_domain_and_region():
    with pytest.raises(ValueError, match="WORKER_DOMAINS"):
        _worker_args({"WORKER_DOMAINS": "customers"})
    with pytest.raises(ValueError, match="unsupported deployment region"):
        _worker_args({"DEPLOYMENT_REGION_ID": "unknown-region", "WORKER_DOMAINS": "inbound"})


def test_railway_worker_validates_concurrency():
    with pytest.raises(ValueError, match="positive integer"):
        _worker_args({"WORKER_DOMAINS": "inbound", "WORKER_CONCURRENCY": "many"})
    with pytest.raises(ValueError, match="between 1 and 64"):
        _worker_args({"WORKER_DOMAINS": "inbound", "WORKER_CONCURRENCY": "0"})



def test_railway_worker_materializes_ca_before_database_runtime(monkeypatch):
    events = []
    monkeypatch.setattr(
        railway_entry,
        "materialize_database_url",
        lambda: events.append("database_url"),
    )
    monkeypatch.setattr(
        railway_entry,
        "materialize_control_database_url",
        lambda: events.append("control_database_url"),
    )

    def materialize_ca(*, required):
        events.append(("database_ca", required))

    monkeypatch.setattr(railway_entry, "materialize_database_ssl_root_cert", materialize_ca)

    railway_entry._materialize_railway_secrets()

    assert events == [
        "database_url",
        "control_database_url",
        ("database_ca", True),
    ]


def test_railway_worker_initializes_secrets_before_importing_scheduler(monkeypatch):
    events = []
    scheduler = ModuleType("app.workers.scheduler")
    scheduler.run_worker = lambda: events.append("run_worker")
    original_import = builtins.__import__

    def tracking_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app.workers.scheduler":
            events.append("import_scheduler")
            return scheduler
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", tracking_import)
    monkeypatch.setattr(
        railway_entry,
        "_materialize_railway_secrets",
        lambda: events.append("materialize_secrets"),
    )
    monkeypatch.setattr(sys, "argv", ["railway_entry"])

    railway_entry.main()

    assert events == ["materialize_secrets", "import_scheduler", "run_worker"]
