"""Shared helpers: running Alembic on a guarded connection, and inserting synthetic rows."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, insert, text

from app.config import AppEnv
from app.db.guard import guard_connection
from app.db.models import Session, Ticket, TicketEvent, User

BACKEND = Path(__file__).resolve().parents[1]
APP_TABLES = {"users", "sessions", "tickets", "ticket_events"}
ALL_TABLES = APP_TABLES | {"alembic_version"}

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_numbers = count(1)


def alembic(engine: Engine, action: str, revision: str, app_env: AppEnv = AppEnv.TEST) -> None:
    config = Config(str(BACKEND / "alembic.ini"))
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        config.attributes["app_env"] = app_env
        getattr(command, action)(config, revision)


def public_tables(connection: Connection) -> set[str]:
    return set(
        connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars()
    )


def assert_safe_to_rebuild(engine: Engine) -> None:
    """Refuse to drop anything unless this is nexora_test holding no rows and nothing unexpected."""
    with engine.connect() as connection:
        guard_connection(connection, AppEnv.TEST, destructive=True)
        database = connection.execute(text("SELECT current_database()")).scalar_one()
        if database != "nexora_test":
            raise RuntimeError(f"These tests run on nexora_test only, not {database}")
        tables = public_tables(connection)
        if tables - ALL_TABLES:
            raise RuntimeError(f"Unexpected tables, stopping: {sorted(tables - ALL_TABLES)}")
        for table in sorted(tables & APP_TABLES):
            if connection.execute(text(f"SELECT EXISTS (SELECT 1 FROM public.{table})")).scalar_one():
                raise RuntimeError(f"Table {table} holds rows, stopping so nothing is destroyed")


@contextmanager
def rolled_back(engine: Engine):
    """A connection whose work is always thrown away."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def _insert(connection: Connection, model, values: dict) -> int:
    return connection.execute(insert(model).values(**values).returning(model.id)).scalar_one()


def add_user(connection: Connection, **changes) -> int:
    n = next(_numbers)
    values = {
        "email": f"user{n}@example.com",
        "full_name": "Synthetic User",
        "password_hash": "synthetic-not-a-real-hash",
        "role": "employee",
        "created_at": NOW,
        "updated_at": NOW,
    }
    return _insert(connection, User, values | changes)


def add_session(connection: Connection, user_id: int, **changes) -> int:
    n = next(_numbers)
    values = {
        "user_id": user_id,
        "token_hash": n.to_bytes(32, "big"),
        "csrf_token": "c" * 43,
        "created_at": NOW,
        "last_seen_at": NOW,
        "expires_at": NOW + timedelta(hours=8),
    }
    return _insert(connection, Session, values | changes)


def add_ticket(connection: Connection, requester_id: int, **changes) -> int:
    values = {
        "title": "Synthetic laptop problem",
        "description": "Synthetic description for a test ticket.",
        "priority": "medium",
        "requester_id": requester_id,
        "created_at": NOW,
        "updated_at": NOW + timedelta(hours=3),
    }
    return _insert(connection, Ticket, values | changes)


def add_event(connection: Connection, ticket_id: int, actor_id: int, **changes) -> int:
    values = {
        "ticket_id": ticket_id,
        "actor_id": actor_id,
        "event_type": "created",
        "to_status": "open",
        "ticket_version": 1,
    }
    return _insert(connection, TicketEvent, values | changes)
