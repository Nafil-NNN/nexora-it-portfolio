"""Alembic environment. Every run is guarded: only listed database and owner role pairs.

The connection comes from one of two places:
- a caller that already opened it (config.attributes["connection"] and ["app_env"]), or
- MIGRATION_DATABASE_URL, for the command line.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine, pool

from app.config import AppEnv, load_migration_settings
from app.db.guard import guard_connection
from app.db.models import Base

config = context.config

if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name)


def run(connection: Connection, app_env: AppEnv) -> None:
    app_role = guard_connection(connection, app_env, destructive=False)
    # End the guard's own transaction, so Alembic starts and commits its own.
    connection.rollback()
    config.attributes["app_role"] = app_role
    config.attributes["app_env"] = app_env
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline (--sql) mode is disabled: the target guard needs a real connection")

if "connection" in config.attributes:
    run(config.attributes["connection"], config.attributes["app_env"])
else:
    settings = load_migration_settings()
    engine = create_engine(settings.migration_database_url.get_secret_value(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            run(connection, settings.app_env)
    finally:
        engine.dispose()
