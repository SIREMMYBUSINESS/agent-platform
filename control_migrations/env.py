from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import settings

config = context.config
if config.config_file_name is not None:
    # Do not disable application loggers that already exist in this process.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

CONTROL_VERSION_TABLE = "control_plane_alembic_version"


def run_migrations_offline() -> None:
    url = settings.control_database_url or config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url, literal_binds=True, dialect_opts={"paramstyle": "named"},
        version_table=CONTROL_VERSION_TABLE,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        context.configure(connection=supplied_connection, version_table=CONTROL_VERSION_TABLE)
        with context.begin_transaction():
            context.run_migrations()
        return
    if not settings.control_database_url:
        raise RuntimeError("CONTROL_DATABASE_URL is required for online control-plane migrations")
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = settings.control_database_url.replace("%", "%%")
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, version_table=CONTROL_VERSION_TABLE)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
