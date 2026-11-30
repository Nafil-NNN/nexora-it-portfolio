"""Start the API for local use on nexora_dev. Run from the backend folder, in your own terminal:

    .venv\\Scripts\\python scripts\\run_dev_api.py

You are asked for the nexora_app database password at a hidden prompt. It stays in this
process: it is not written to a file, put on a command line or set in the environment.
Stop with Ctrl+C. Only the development database is reachable this way.
"""

import sys
from getpass import getpass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import uvicorn  # noqa: E402
from sqlalchemy import URL  # noqa: E402

from app.cli import has_console  # noqa: E402
from app.config import AppEnv, Settings  # noqa: E402
from app.main import create_app  # noqa: E402

DATABASE, ROLE = "nexora_dev", "nexora_app"
ORIGIN = "http://localhost:5173"
HOST, PORT = "127.0.0.1", 8000


def settings_for(password: str, *, host: str = "localhost", port: int = 5432) -> Settings:
    url = URL.create(
        "postgresql+psycopg", username=ROLE, password=password,
        host=host, port=port, database=DATABASE,
    )
    return Settings(
        _env_file=None, app_env=AppEnv.DEVELOPMENT,
        database_url=url.render_as_string(hide_password=False), allowed_origin=ORIGIN,
    )


def main() -> int:
    if not has_console():
        print("Run this in an interactive terminal so the password prompt stays hidden.")
        return 2
    try:
        password = getpass(f"Password for the database role {ROLE}: ")
    except (KeyboardInterrupt, EOFError):
        print("Not started.")
        return 2
    app = create_app(settings_for(password))
    print(f"API on http://{HOST}:{PORT} for {DATABASE}. Open {ORIGIN}. Stop with Ctrl+C.")
    print("A wrong password shows only when the first request needs the database.")
    uvicorn.run(app, host=HOST, port=PORT, proxy_headers=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
