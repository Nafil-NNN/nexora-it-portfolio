"""Import every direct dependency and print the installed versions."""

import importlib
import platform
from importlib.metadata import version

MODULES = {
    "alembic": "alembic",
    "argon2": "argon2-cffi",
    "fastapi": "fastapi",
    "httpx": "httpx",
    "psycopg": "psycopg",
    "pydantic": "pydantic",
    "pydantic_settings": "pydantic-settings",
    "pytest": "pytest",
    "sqlalchemy": "SQLAlchemy",
    "uvicorn": "uvicorn",
}

print(f"Python {platform.python_version()}")
for module, distribution in MODULES.items():
    importlib.import_module(module)
    print(f"import ok  {module:<18} {version(distribution)}")

import psycopg  # noqa: E402

print(f"psycopg implementation: {psycopg.pq.__impl__}, libpq {psycopg.pq.version()}")
