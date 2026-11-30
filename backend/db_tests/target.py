"""Where the database tests connect. Set in memory by scripts/db_foundation_test.py only.

The database and role names are fixed. Only the server address can differ.
"""

from dataclasses import dataclass

from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.pool import NullPool

DATABASE = "nexora_test"
OWNER_ROLE = "nexora_test_owner"
APP_ROLE = "nexora_test_app"


class Secret:
    """A value that does not show itself in output or tracebacks."""

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"


@dataclass(frozen=True)
class Target:
    owner_password: Secret
    app_password: Secret
    host: str = "localhost"
    port: int = 5432

    def engine(self, role: str, database: str = DATABASE) -> Engine:
        password = {OWNER_ROLE: self.owner_password, APP_ROLE: self.app_password}[role]
        url = URL.create(
            "postgresql+psycopg",
            username=role,
            password=password.reveal(),
            host=self.host,
            port=self.port,
            database=database,
        )
        return create_engine(
            url,
            poolclass=NullPool,
            connect_args={"connect_timeout": 10, "options": "-c lock_timeout=5000"},
        )


current: Target | None = None
