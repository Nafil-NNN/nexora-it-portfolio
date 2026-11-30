"""Shared helpers for the tooling tests."""

import json

from app import seed
from app.audit import AuditLog
from app.config import AppEnv
from tooling import preparation
from tooling_tests import cluster

TABLES = ("users", "sessions", "tickets", "ticket_events")
PASSWORDS = seed.SeedPasswords("synthetic-admin-password-1", "synthetic-demo-password-1")


class Interrupt(BaseException):
    """Stands for Ctrl+C: not an Exception, but one that escapes fails only its own test."""


def where(server) -> preparation.Server:
    return preparation.Server(cluster.HOST, server.port)


def credentials(server, name: str) -> tuple[str, str]:
    target = preparation.TARGETS[name]
    return server.passwords[target.owner], server.passwords[target.app]


def apply(server, name: str):
    return preparation.apply(name, *credentials(server, name), where(server))


def check(server, name: str):
    return preparation.check(name, *credentials(server, name), where(server))


def run_seed(engine, audit_dir, app_env=AppEnv.TEST, **options):
    return seed.seed(engine, app_env, PASSWORDS, AuditLog(audit_dir), **options)


def counts(server, database: str = "nexora_e2e") -> dict[str, int]:
    """Seen from a separate connection, so only committed rows are counted."""
    return {t: server.value(database, f"SELECT count(*) FROM public.{t}") for t in TABLES}


EMPTY_COUNTS = dict.fromkeys(TABLES, 0)


def audit_records(audit_dir) -> list[dict]:
    if not audit_dir.exists():
        return []
    lines = [line for path in sorted(audit_dir.iterdir()) for line in path.read_text().splitlines()]
    return [json.loads(line) for line in lines]


def relations(server, database: str = "nexora_e2e") -> list[str]:
    with server.admin(database) as connection:
        return [row[0] for row in connection.execute(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE nspname = 'public' ORDER BY relname"
        )]
