from datetime import UTC, datetime
import os
import signal
import threading
import time

import app.workers.scheduler as scheduler_module
from app.workers.scheduler import SingleProcessWorker


def make_worker():
    worker = SingleProcessWorker.__new__(SingleProcessWorker)
    worker._region_id = "us-east-1"
    worker._worker_id = "test-worker"
    worker._now = lambda: datetime.now(UTC)
    worker._heartbeat = lambda started_at=None: None
    worker._stop_heartbeat = lambda: None
    worker._poll = lambda: None
    worker._recover_outreach_leases = lambda: None
    worker._daily_optimization = lambda: None
    return worker


def test_sigterm_drains_inflight_job_before_stopped_heartbeat(monkeypatch):
    monkeypatch.setattr(scheduler_module, "_validate_outreach_recovery_database", lambda: None)
    job_started = threading.Event()
    release_job = threading.Event()
    job_finished = threading.Event()
    heartbeat_events = []
    worker = make_worker()

    def poll():
        job_started.set()
        assert release_job.wait(5), "test did not release the in-flight job"
        job_finished.set()

    worker._poll = poll
    worker._heartbeat = lambda started_at=None: heartbeat_events.append("started") if started_at is not None else None

    def stop_heartbeat():
        assert job_finished.is_set(), "heartbeat stopped before scheduled work drained"
        heartbeat_events.append("stopped")

    worker._stop_heartbeat = stop_heartbeat

    def send_sigterm():
        if not job_started.wait(5):
            release_job.set()
            os.kill(os.getpid(), signal.SIGTERM)
            return
        os.kill(os.getpid(), signal.SIGTERM)
        # shutdown(wait=True) must wait until this in-flight job is released.
        time.sleep(0.1)
        release_job.set()

    terminator = threading.Thread(target=send_sigterm, daemon=True)
    terminator.start()
    worker.run()
    terminator.join(timeout=3)

    assert not terminator.is_alive()
    assert job_started.is_set()
    assert job_finished.is_set()
    assert heartbeat_events == ["started", "stopped"]


def test_sigterm_between_start_request_and_scheduler_running_is_not_lost(monkeypatch):
    monkeypatch.setattr(scheduler_module, "_validate_outreach_recovery_database", lambda: None)
    heartbeat_events = []
    worker = make_worker()
    worker._heartbeat = lambda started_at=None: heartbeat_events.append("started")
    worker._stop_heartbeat = lambda: heartbeat_events.append("stopped")

    class Scheduler:
        def __init__(self, **_kwargs):
            self.running = False
            self.shutdown_wait = None

        def add_job(self, *_args, **_kwargs):
            return None

        def add_listener(self, *_args, **_kwargs):
            return None

        def start(self):
            # Simulate SIGTERM after the handler is installed but before the
            # scheduler reports itself running.
            os.kill(os.getpid(), signal.SIGTERM)
            self.running = True

        def shutdown(self, *, wait):
            self.shutdown_wait = wait
            self.running = False

    scheduler = Scheduler()
    monkeypatch.setattr(scheduler_module, "BackgroundScheduler", lambda **_kwargs: scheduler)
    worker.run()

    assert scheduler.shutdown_wait is True
    assert scheduler.running is False
    assert heartbeat_events == ["started", "stopped"]


def test_worker_rejects_non_main_thread_before_startup():
    worker = make_worker()
    errors = []

    def invoke():
        try:
            worker.run()
        except Exception as exc:  # captured from the worker thread
            errors.append(exc)

    thread = threading.Thread(target=invoke)
    thread.start()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert "main thread" in str(errors[0])
