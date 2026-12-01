"""CI only: run the demo image against a disposable PostgreSQL and verify it from outside.

Expects PostgreSQL on 127.0.0.1:5432 that trusts local connections (a service container that
lives only for the job), a built image, and Docker. It stands in for the hosting services:
an admin role without superuser provisions the database, and the container gets the memory and
processor share of a small free instance. All passwords are made here and never printed.
"""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app import seed  # noqa: E402
from tooling import demo  # noqa: E402

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "nexora-demo"
NAME = "nexora-demo-check"
PORT = 10000
URL = f"http://127.0.0.1:{PORT}"
ORIGIN = "https://demo.invalid"  # the image runs as production, which requires https


def docker(*arguments: str, **options) -> str:
    return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True,
                          **options).stdout.strip()


def main() -> int:
    if os.environ.get("CI") != "true":
        print("This runs only in CI, against a disposable server.")
        return 2
    with psycopg.connect(host="127.0.0.1", dbname="postgres", user="postgres", autocommit=True) as db:
        db.execute("CREATE ROLE cloud_admin LOGIN CREATEDB CREATEROLE")
    target = demo.Target("127.0.0.1", "ci-disposable-1")
    owner, application = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    passwords = seed.SeedPasswords(secrets.token_urlsafe(18), secrets.token_urlsafe(18))
    demo.provision(target, admin_user="cloud_admin", admin_password="unused-under-trust",
                   admin_database="postgres", owner_password=owner, app_password=application,
                   report=print)
    demo.reset(target, owner, passwords)
    print("seeded")

    environment = os.environ | {
        "APP_ENV": "production", "DEMO_MODE": "true", "RENDER_EXTERNAL_URL": ORIGIN,
        "DEMO_QUICK_LOGIN": "true",
        "DATABASE_URL": f"postgresql+psycopg://{demo.APP}:{application}@127.0.0.1:5432/{demo.DATABASE}",
    }
    started = time.monotonic()
    docker("run", "--detach", "--name", NAME, "--network", "host",
           "--memory", "512m", "--memory-swap", "512m", "--cpus", "0.1",
           # Values come from the environment, so they are not on the command line.
           "--env", "APP_ENV", "--env", "DEMO_MODE", "--env", "RENDER_EXTERNAL_URL", "--env", "DATABASE_URL", "--env", "DEMO_QUICK_LOGIN",
           IMAGE, env=environment)
    failed = True
    try:
        while True:
            try:
                httpx.get(f"{URL}/api/v1/health", timeout=5).raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() - started > 300:
                    raise SystemExit("The container did not become ready") from None
                time.sleep(2)
        print(f"ready after {time.monotonic() - started:.0f} s on 0.1 CPU")
        verify = subprocess.run(
            [sys.executable, str(BACKEND / "scripts" / "verify_demo.py"), "--url", URL, "--origin", ORIGIN],
            env=os.environ | {"NEXORA_VERIFY_ADMIN_PASSWORD": passwords.admin,
                              "NEXORA_VERIFY_DEMO_PASSWORD": passwords.demo},
        )
        peak = int(docker("exec", NAME, "cat", "/sys/fs/cgroup/memory.peak"))
        print(f"peak memory: {peak / 1024 / 1024:.0f} MiB of 512")
        state = docker("inspect", "--format", "{{.State.Running}} {{.State.OOMKilled}} {{.RestartCount}}", NAME)
        print(f"running, out of memory, restarts: {state}")
        user = docker("exec", NAME, "id", "-u")
        # The hosted DATABASE_URL names this file to verify the database's certificate.
        docker("exec", NAME, "test", "-s", "/etc/ssl/certs/ca-certificates.crt")
        files = docker("exec", NAME, "sh", "-c", "ls /srv")
        print(f"user id: {user}; /srv holds: {' '.join(files.split())}")

        demo.reset(target, owner, passwords)  # while the application is running
        again = httpx.post(f"{URL}/api/v1/auth/login", headers={"origin": ORIGIN}, timeout=60,
                           json={"email": "aina.demo@example.com", "password": passwords.demo})
        print(f"reset while running; sign-in afterwards answers {again.status_code} (429: still limited)")

        docker("restart", NAME)  # the sign-in limit is held in memory
        for _ in range(150):
            try:
                httpx.get(f"{URL}/api/v1/health", timeout=5).raise_for_status()
                break
            except httpx.HTTPError:
                time.sleep(2)
        quick = subprocess.run(
            [sys.executable, str(BACKEND / "scripts" / "verify_demo.py"), "--url", URL,
             "--origin", ORIGIN, "--anonymous"])

        logs = subprocess.run(["docker", "logs", NAME], capture_output=True, text=True)
        text = logs.stdout + logs.stderr
        leaked = [value for value in (owner, application, passwords.admin, passwords.demo) if value in text]
        print(f"passwords in the container log: {len(leaked)}")
        failed = bool(
            verify.returncode or quick.returncode or leaked or state != "true false 0" or user == "0"
            or again.status_code not in (200, 429) or "tooling" in files or "migrations" in files
        )
        if failed:
            print(text[-4000:])
    finally:
        subprocess.run(["docker", "rm", "--force", NAME], capture_output=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
