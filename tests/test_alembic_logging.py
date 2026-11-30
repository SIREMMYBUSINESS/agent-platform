"""Running migrations must not disable application loggers for the rest of the process."""

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

import app.routes.campaigns  # noqa: F401  (imported so its logger exists before migrations run)
import app.routes.optimization  # noqa: F401


def test_offline_migration_leaves_application_loggers_enabled():
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    for name in ("app.routes.campaigns", "app.routes.optimization"):
        assert logging.getLogger(name).disabled is False
    command.upgrade(config, "0030_tenant_db_route:0031_voice_number_routes", sql=True)
    for name in ("app.routes.campaigns", "app.routes.optimization"):
        assert logging.getLogger(name).disabled is False, f"{name} was disabled by Alembic's logging setup"


def test_control_plane_migrations_leave_application_loggers_enabled():
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic-control.ini"))
    command.upgrade(config, "head", sql=True)
    for name in ("app.routes.campaigns", "app.routes.optimization"):
        assert logging.getLogger(name).disabled is False, f"{name} was disabled by control-plane logging setup"
