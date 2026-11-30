"""A throwaway PostgreSQL server for the tooling tests. The installed server is never used.

Its own data directory in the temporary folder, a free port that is not 5432, loopback only,
random role passwords held in memory. Roles, databases and grants follow the project's setup
document. The superuser is trusted on loopback for the life of the server, which holds only
synthetic data and is deleted afterwards.
"""

import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql

BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
PREFIX = "nexora-disposable-pg-"
HOST = "127.0.0.1"
ROLES = ("nexora_owner", "nexora_app", "nexora_test_owner", "nexora_test_app")
DATABASES = {
    "nexora_dev": ("nexora_owner", "nexora_app"),
    "nexora_test": ("nexora_test_owner", "nexora_test_app"),
    "nexora_e2e": ("nexora_test_owner", "nexora_test_app"),
}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    return free_port() if port == 5432 else port


class Cluster:
    def __init__(self, directory: Path, port: int) -> None:
        self.directory, self.port = directory, port
        self.passwords = {role: secrets.token_urlsafe(24) for role in ROLES}

    def admin(self, database: str = "postgres") -> psycopg.Connection:
        """The superuser of this throwaway server."""
        return psycopg.connect(
            host=HOST, port=self.port, dbname=database, user="postgres",
            autocommit=True, connect_timeout=10,
        )

    def run(self, database: str, *statements: str) -> None:
        with self.admin(database) as connection:
            for statement in statements:
                connection.execute(statement)

    def value(self, database: str, query: str):
        with self.admin(database) as connection:
            return connection.execute(query).fetchone()[0]

    def create_database(self, database: str) -> None:
        """Drop and recreate one database with its owner and grants."""
        owner, app = DATABASES[database]
        names = {"d": sql.Identifier(database), "o": sql.Identifier(owner), "a": sql.Identifier(app)}
        with self.admin() as connection:
            for statement in (
                "DROP DATABASE IF EXISTS {d} WITH (FORCE)",
                "CREATE DATABASE {d} OWNER {o} ENCODING 'UTF8' TEMPLATE template0",
                "REVOKE CONNECT, TEMPORARY ON DATABASE {d} FROM PUBLIC",
                "GRANT CONNECT ON DATABASE {d} TO {o}, {a}",
            ):
                connection.execute(sql.SQL(statement).format(**names))
        with self.admin(database) as connection:
            for statement in (
                "REVOKE ALL ON SCHEMA public FROM PUBLIC",
                "GRANT USAGE, CREATE ON SCHEMA public TO {o}",
                "GRANT USAGE ON SCHEMA public TO {a}",
            ):
                connection.execute(sql.SQL(statement).format(**names))

    def create_roles(self) -> None:
        with self.admin() as connection:
            for role in ROLES:
                connection.execute(sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION"
                    " NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(role), sql.Literal(self.passwords[role])))


def _tool(name: str, *arguments: str) -> None:
    subprocess.run(
        [str(BIN / name), *arguments], check=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
    )


@contextmanager
def running():
    """Start a server, yield it, then stop it and delete everything, whatever happened."""
    root = Path(tempfile.mkdtemp(prefix=PREFIX))
    data, log = root / "data", root / "server.log"
    started = False
    try:
        port = free_port()
        _tool("initdb.exe" if os.name == "nt" else "initdb",
              "-D", str(data), "-U", "postgres", "-E", "UTF8", "--auth=trust")
        (data / "pg_hba.conf").write_text(
            f"host all postgres {HOST}/32 trust\nhost all all {HOST}/32 scram-sha-256\n",
            encoding="ascii",
        )
        with open(data / "postgresql.conf", "a", encoding="ascii") as configuration:
            configuration.write(f"\nlisten_addresses = '{HOST}'\nport = {port}\n")
        _tool("pg_ctl.exe" if os.name == "nt" else "pg_ctl",
              "-D", str(data), "-l", str(log), "-w", "start")
        started = True
        server = Cluster(data, port)
        reported = Path(server.value("postgres", "SHOW data_directory"))
        if reported.resolve() != data.resolve() or port == 5432:
            raise RuntimeError("This is not the throwaway server; stopping")
        server.create_roles()
        for database in DATABASES:
            server.create_database(database)
        yield server
    finally:
        if started:
            _tool("pg_ctl.exe" if os.name == "nt" else "pg_ctl",
                  "-D", str(data), "-m", "immediate", "-w", "stop")
        shutil.rmtree(root)


current: Cluster | None = None
