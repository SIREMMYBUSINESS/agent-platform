"""Single-process APScheduler runner for queue polling and periodic jobs."""

from __future__ import annotations

from datetime import UTC, datetime
import logging
import os
import signal
from threading import Event, current_thread, main_thread

from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.persistence.session import session_factory
from app.persistence.unit_of_work import UnitOfWork
from app.queue.poller import DatabaseQueuePoller
from app.workers.runtime import runner
from app.workers.outreach_schema import validate_outreach_recovery_schema


logger = logging.getLogger("app.observability")


def _validate_outreach_recovery_database() -> None:
    """Check the production recovery schema before publishing worker health."""
    with session_factory.engine.connect() as connection:
        validate_outreach_recovery_schema(connection)


class SingleProcessWorker:
    def __init__(self, *, uow_factory=None, now_provider=None) -> None:
        self._uow_factory = uow_factory or (lambda: UnitOfWork(session_factory))
        self._now = now_provider or (lambda: datetime.now(UTC))
        self._region_id = settings.database_region_id or settings.deployment_region_id
        if (settings.tenant_region_routing_enabled
                and settings.database_region_id != settings.deployment_region_id):
            raise RuntimeError("regional worker database must match its deployment region")
        self._worker_id = os.environ.get("RAILWAY_SERVICE_ID", "agent-platform-worker")[:120]
        self._poller = DatabaseQueuePoller(
            uow_factory=self._uow_factory,
            runner=runner,
            now_provider=self._now,
            region_id=self._region_id if settings.tenant_region_routing_enabled else None,
        )

    def _heartbeat(self, *, started_at: datetime | None = None) -> None:
        with self._uow_factory() as uow:
            uow.worker_heartbeats.touch(
                worker_id=self._worker_id,
                region_id=self._region_id,
                now=self._now(),
                started_at=started_at,
            )

    def _stop_heartbeat(self) -> None:
        with self._uow_factory() as uow:
            uow.worker_heartbeats.stop(worker_id=self._worker_id, now=self._now())

    def _guarded(self, name: str, callback) -> None:
        try:
            callback()
        except Exception as exc:
            logger.error("scheduled worker job failed", extra={
                "component": "workflow", "operation": name,
                "outcome": "failed", "error_type": type(exc).__name__,
            })

    def _poll(self) -> None:
        processed = self._poller.run_once()
        if processed:
            logger.info("database queue batch processed", extra={
                "component": "workflow", "operation": "poll",
                "outcome": "completed", "task_count": processed,
            })

    def _recover_outreach_leases(self) -> None:
        from app.services.outreach_execution import OutreachExecutionService
        recovered = OutreachExecutionService(
            uow_factory=self._uow_factory, now_provider=self._now,
        ).recover_stale_sends(limit=100)
        if recovered:
            logger.warning("stale outreach delivery leases recovered", extra={
                "component": "workflow", "operation": "outreach_lease_recovery",
                "outcome": "completed", "message_count": recovered,
            })

    def _daily_optimization(self) -> None:
        from app.workers.optimization_batch import run_daily_optimization
        run_daily_optimization()

    def run(self) -> None:
        from apscheduler.schedulers.base import SchedulerNotRunningError
        from app.regions.catalog import get_region

        # Python only permits installing process signal handlers on the main
        # thread. Fail explicitly before touching the heartbeat or starting
        # jobs if an embedding caller violates that contract.
        if current_thread() is not main_thread():
            raise RuntimeError("the PostgreSQL worker must run on the main thread to handle SIGTERM")

        get_region(self._region_id)
        # Do not publish a healthy heartbeat or start unrelated scheduled work
        # while the outreach recovery contract is incompatible. Migrations are
        # an operator-controlled production operation, never a worker action.
        _validate_outreach_recovery_database()
        shutdown_requested = Event()
        previous_sigterm_handler = signal.getsignal(signal.SIGTERM)

        def request_graceful_shutdown(_signum, _frame) -> None:
            # Signal handlers must not acquire APScheduler locks, wait for jobs,
            # or perform database/logging work. The main thread owns shutdown.
            shutdown_requested.set()

        signal.signal(signal.SIGTERM, request_graceful_shutdown)
        scheduler = None
        heartbeat_started = False
        try:
            started_at = self._now()
            self._heartbeat(started_at=started_at)
            heartbeat_started = True
            scheduler = BackgroundScheduler(
                timezone="UTC",
                executors={"default": ThreadPoolExecutor(max_workers=3)},
                job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 30},
            )
            scheduler.add_job(
                lambda: self._guarded("queue_poll", self._poll),
                "interval", seconds=5, id="postgres_queue_poll", next_run_time=started_at,
            )
            scheduler.add_job(
                lambda: self._guarded("outreach_lease_recovery", self._recover_outreach_leases),
                "interval", seconds=5, id="outreach_lease_recovery", next_run_time=started_at,
            )
            scheduler.add_job(
                lambda: self._guarded("worker_heartbeat", self._heartbeat),
                "interval", seconds=10, id="worker_heartbeat", next_run_time=started_at,
            )
            scheduler.add_job(
                lambda: self._guarded("daily_optimization", self._daily_optimization),
                "cron", hour=3, minute=0, id="daily_optimization",
            )
            scheduler.add_listener(
                lambda event: logger.error("scheduler job raised an error", extra={
                    "component": "workflow", "operation": "scheduler",
                    "outcome": "failed", "error_type": type(event.exception).__name__,
                }) if event.exception else None,
                EVENT_JOB_ERROR,
            )
            logger.info("PostgreSQL worker starting", extra={
                "component": "workflow", "operation": "startup", "outcome": "started",
                "region_id": self._region_id,
            })

            # BackgroundScheduler.start() returns to this main thread. If
            # SIGTERM arrived before or during start(), Event.wait() returns
            # immediately and shutdown is still performed here, closing the
            # former check/start race.
            scheduler.start()
            shutdown_requested.wait()
        finally:
            shutdown_error = None
            try:
                if scheduler is not None and scheduler.running:
                    # wait=True drains in-flight jobs; this call is deliberately
                    # outside the signal handler to avoid scheduler-lock deadlock.
                    scheduler.shutdown(wait=True)
            except SchedulerNotRunningError:
                pass
            except Exception as exc:
                shutdown_error = exc
                logger.error("worker scheduler shutdown failed; leaving heartbeat running", extra={
                    "component": "workflow", "operation": "shutdown",
                    "outcome": "failed", "error_type": type(exc).__name__,
                })
            try:
                # A stopped heartbeat is proof of a completed drain. Never
                # publish it if APScheduler shutdown itself failed.
                if heartbeat_started and shutdown_error is None:
                    self._stop_heartbeat()
            except Exception as exc:
                logger.error("worker heartbeat shutdown failed", extra={
                    "component": "workflow", "operation": "shutdown",
                    "outcome": "failed", "error_type": type(exc).__name__,
                })
            finally:
                signal.signal(signal.SIGTERM, previous_sigterm_handler)
            if shutdown_error is not None:
                raise RuntimeError("worker scheduler shutdown failed; heartbeat left running") from shutdown_error


def run_worker() -> None:
    SingleProcessWorker().run()


__all__ = ["SingleProcessWorker", "run_worker"]
