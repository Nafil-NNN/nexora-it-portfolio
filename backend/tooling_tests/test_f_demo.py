"""The demo database tool, on the throwaway server only.

A role with CREATEDB and CREATEROLE but no superuser stands for the hosting service's admin.
"""

import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from app import seed, seed_data
from app.config import AppEnv, Settings
from app.db.guard import GuardError
from app.main import create_app
from scripts import demo_database
from tooling import demo
from tooling_tests import cluster, support

ADMIN = "cloud_admin"
PROJECT = "quiet-sun-12345678"
ORIGIN = "https://demo.example.com"
PASSWORDS = support.PASSWORDS


class Demo:
    def __init__(self, server) -> None:
        self.server = server
        self.admin_password, self.owner_password, self.app_password = (
            secrets.token_urlsafe(24) for _ in range(3))
        self.target = demo.Target(cluster.HOST, PROJECT, port=server.port)

    def provision(self) -> None:
        demo.provision(
            self.target, admin_user=ADMIN, admin_password=self.admin_password,
            admin_database="postgres", owner_password=self.owner_password,
            app_password=self.app_password)

    def reset(self, **options):
        return demo.reset(self.target, self.owner_password, PASSWORDS, **options)

    def value(self, query: str):
        return self.server.value(demo.DATABASE, query)

    def run(self, *statements: str) -> None:
        self.server.run(demo.DATABASE, *statements)

    def snapshot(self):
        with self.server.admin(demo.DATABASE) as connection:
            return {
                table: connection.execute(f"SELECT * FROM public.{table} ORDER BY id").fetchall()
                for table in demo.DATA_TABLES
            }

    def app(self, audit_dir, **options) -> TestClient:
        settings = Settings(
            _env_file=None, app_env=AppEnv.PRODUCTION, demo_mode=True, allowed_origin=ORIGIN,
            **options,
            audit_log_dir=audit_dir,
            database_url=f"postgresql+psycopg://{demo.APP}:{self.app_password}"
                         f"@{cluster.HOST}:{self.server.port}/{demo.DATABASE}",
        )
        return TestClient(create_app(settings), base_url=ORIGIN)


def remove(server) -> None:
    server.run("postgres", f"DROP DATABASE IF EXISTS {demo.DATABASE} WITH (FORCE)",
               f"DROP ROLE IF EXISTS {demo.APP}", f"DROP ROLE IF EXISTS {demo.OWNER}",
               f"DROP ROLE IF EXISTS {ADMIN}")


@pytest.fixture
def hosted(server):
    remove(server)
    made = Demo(server)
    with server.admin() as connection:
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN CREATEDB CREATEROLE PASSWORD {}").format(
            sql.Identifier(ADMIN), sql.Literal(made.admin_password)))
    yield made
    remove(server)


@pytest.fixture
def ready(hosted):
    hosted.provision()
    hosted.reset()
    return hosted


def sign_in(client, email: str, password: str):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password},
                           headers={"origin": ORIGIN})
    assert response.status_code == 200, response.text
    body = response.json()
    return {"origin": ORIGIN, "x-session-ref": body["session_ref"], "x-csrf-token": body["csrf_token"]}


EMPLOYEE = next(a for a in seed_data.ACCOUNTS if a.role == "employee")
TICKET = {"title": "Visitor ticket", "description": "Made by a visitor to the demo.", "priority": "low"}


def test_provisioning_gives_a_labelled_database_the_application_may_use(hosted):
    hosted.provision()
    counts, confirmed = demo.check(hosted.target, hosted.owner_password, hosted.app_password)

    assert counts == dict.fromkeys(demo.DATA_TABLES, 0) and confirmed is False
    for role in (demo.OWNER, demo.APP):
        assert hosted.value(
            "SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls FROM pg_roles"
            f" WHERE rolname = '{role}'") is False
    assert hosted.value(f"SELECT has_database_privilege('{ADMIN}', current_database(), 'CONNECT')") is False


def test_provisioning_refuses_a_second_run(hosted):
    hosted.provision()

    with pytest.raises(demo.DemoRefused, match="already exists"):
        hosted.provision()


def diagnose(hosted, admin_password=None):
    lines: list[str] = []
    clean = demo.diagnose(
        hosted.target, admin_user=ADMIN, admin_password=admin_password or hosted.admin_password,
        admin_database="postgres", owner_password=lambda: hosted.owner_password,
        report=lines.append)
    return clean, "\n".join(lines)


def test_diagnose_finds_nothing_before_provisioning(hosted):
    clean, report = diagnose(hosted)

    assert clean is True
    assert f"role {demo.OWNER}: does not exist" in report
    assert f"database {demo.DATABASE}: does not exist" in report


def test_diagnose_reports_a_half_made_setup_and_leaves_it(hosted):
    hosted.server.run("postgres", f"CREATE ROLE {demo.OWNER} LOGIN")

    clean, report = diagnose(hosted)

    assert clean is False
    assert f"role {demo.OWNER}: EXISTS" in report and f"role {demo.APP}: does not exist" in report
    assert hosted.server.value(
        "postgres", f"SELECT count(*) FROM pg_roles WHERE rolname = '{demo.OWNER}'") == 1


def test_diagnose_looks_inside_a_provisioned_database(ready):
    before = ready.snapshot()

    clean, report = diagnose(ready)

    assert clean is False
    assert "label matches" in report and "alembic_version" in report and "rows in tickets: 24" in report
    assert ready.snapshot() == before
    for password in (ready.admin_password, ready.owner_password, ready.app_password):
        assert password not in report


def test_diagnose_connections_cannot_write(hosted):
    with demo._read_only(hosted.target, "postgres", ADMIN, hosted.admin_password) as connection:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            connection.execute("CREATE ROLE should_not_exist")


def test_a_wrong_admin_password_is_explained_without_repeating_it(hosted):
    wrong = "wrong-" + secrets.token_urlsafe(24)

    with pytest.raises(demo.DemoRefused, match="password authentication failed") as looked:
        diagnose(hosted, admin_password=wrong)
    hosted.admin_password = wrong
    with pytest.raises(demo.DemoRefused, match="while signing in as the admin role") as provisioned:
        hosted.provision()

    assert "Nothing was changed." in str(provisioned.value)
    for message in (str(looked.value), str(provisioned.value)):
        assert wrong not in message


def run_setup(hosted, monkeypatch, folder, *entries):
    remaining = iter(entries)
    monkeypatch.setattr("builtins.input", lambda question: demo.DATABASE)
    monkeypatch.setattr(demo_database, "getpass", lambda question, echo_char: next(remaining))
    return demo_database.setup(hosted.target, ADMIN, "postgres", folder=folder)


def test_setup_needs_only_the_admin_password(hosted, monkeypatch, capsys, tmp_path, audit_dir):
    wrong = "wrong-" + secrets.token_urlsafe(16)
    url = f"postgresql://{ADMIN}:{hosted.admin_password}@{cluster.HOST}/postgres?sslmode=require"

    assert run_setup(hosted, monkeypatch, tmp_path / "secrets", wrong, f"psql '{url}'") == 0

    output = capsys.readouterr().out
    assert "did not accept" in output and "7 accounts, 24 tickets" in output
    [saved] = (tmp_path / "secrets").iterdir()
    lines = saved.read_text(encoding="utf-8").splitlines()
    value = lambda start: next(x for x in lines if x.startswith(start)).rsplit(" ", 1)[1]
    hosted.owner_password = value(f"Database role {demo.OWNER}")
    hosted.app_password = value(f"Database role {demo.APP}")
    admin_login = value("Administrator:")
    for secret in (wrong, hosted.admin_password, hosted.owner_password, hosted.app_password,
                   admin_login, value("Every other")):
        assert secret not in output
    assert hosted.admin_password not in saved.read_text(encoding="utf-8")
    assert demo_database.saved_passwords(saved.parent) == {
        "owner": hosted.owner_password, "application": hosted.app_password,
        "admin": admin_login, "demo": value("Every other")}
    sign_in(hosted.app(audit_dir),
            next(a for a in seed_data.ACCOUNTS if a.role == "admin").email, admin_login)


def test_setup_leaves_an_existing_database_alone(ready, monkeypatch, tmp_path):
    before = ready.snapshot()

    with pytest.raises(demo.DemoRefused, match="already exists"):
        run_setup(ready, monkeypatch, tmp_path / "secrets", ready.admin_password)

    assert ready.snapshot() == before and not (tmp_path / "secrets").exists()


def rotate(hosted, monkeypatch, folder, saved_password):
    folder.mkdir()
    url = demo_database.database_url(hosted.target, saved_password)
    (folder / "nexora-demo-20260101-000000-000000.txt").write_text(
        f"{url}\nDatabase role {demo.APP}: {saved_password}\n", encoding="utf-8")
    copied: list[str] = []
    monkeypatch.setattr(demo_database, "copy_to_clipboard", lambda value: copied.append(value) or True)
    monkeypatch.setattr("builtins.input", lambda question: demo.DATABASE)
    return demo_database.rotate_app(hosted.target, folder=folder), copied


def test_rotating_the_application_password_changes_nothing_else(ready, monkeypatch, capsys, tmp_path):
    before, old = ready.snapshot(), ready.app_password

    code, [url] = rotate(ready, monkeypatch, tmp_path / "secrets", old)

    new = demo_database.app_password_in(url, ready.target)
    assert code == 0 and new != old
    assert demo.signs_in(ready.target, demo.APP, new)
    assert not demo.signs_in(ready.target, demo.APP, old)
    assert ready.snapshot() == before
    newest = sorted((tmp_path / "secrets").iterdir())[-1].read_text(encoding="utf-8")
    assert newest.count(new) == 2 and old not in newest
    output = capsys.readouterr().out
    assert "now refused" in output and old not in output and new not in output


def test_rotation_with_a_stale_password_changes_nothing(ready, monkeypatch, tmp_path):
    with pytest.raises(demo.DemoRefused, match="not accepted"):
        rotate(ready, monkeypatch, tmp_path / "secrets", secrets.token_urlsafe(32))

    assert demo.signs_in(ready.target, demo.APP, ready.app_password)
    assert len(list((tmp_path / "secrets").iterdir())) == 1


def quick(client, role: str):
    response = client.post("/api/v1/auth/demo-login", json={"role": role}, headers={"origin": ORIGIN})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["role"] == role
    return {"origin": ORIGIN, "x-session-ref": body["session_ref"], "x-csrf-token": body["csrf_token"]}


def test_quick_sign_in_enters_each_role_with_its_own_permissions(ready, audit_dir):
    app = ready.app(audit_dir, demo_quick_login=True)
    admin, support, employee = (TestClient(app.app, base_url=ORIGIN) for _ in range(3))
    heads = [quick(c, r) for c, r in ((admin, "admin"), (support, "it_support"), (employee, "employee"))]

    codes = [c.get("/api/v1/users", headers=h).status_code
             for c, h in zip((admin, support, employee), heads)]
    assert codes == [200, 403, 403]
    assert employee.post("/api/v1/tickets", json=TICKET, headers=heads[2]).status_code == 201
    assert admin.post("/api/v1/tickets", json=TICKET, headers=heads[0]).status_code == 403
    refused = admin.post("/api/v1/users/1/reset-password", json={"temporary_password": "x" * 20},
                         headers=heads[0])
    assert refused.json()["error"]["code"] == "DEMO_RESTRICTED"


def test_two_visitors_to_one_account_have_separate_sessions(ready, audit_dir):
    app = ready.app(audit_dir, demo_quick_login=True)
    first, second = (TestClient(app.app, base_url=ORIGIN) for _ in range(2))
    one, two = quick(first, "employee"), quick(second, "employee")

    assert one["x-session-ref"] != two["x-session-ref"] and one["x-csrf-token"] != two["x-csrf-token"]
    assert first.get("/api/v1/tickets", headers=two).status_code == 409
    assert first.post("/api/v1/auth/logout", headers=one).status_code == 204
    assert first.get("/api/v1/tickets", headers=one).status_code == 401
    assert second.get("/api/v1/tickets", headers=two).status_code == 200


def test_wrong_password_guesses_do_not_shut_quick_sign_in(ready, audit_dir):
    client = ready.app(audit_dir, demo_quick_login=True)
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"email": EMPLOYEE.email, "password": "wrong"},
                    headers={"origin": ORIGIN})
    locked = client.post("/api/v1/auth/login", headers={"origin": ORIGIN},
                         json={"email": EMPLOYEE.email, "password": PASSWORDS.demo})
    assert locked.status_code == 401

    quick(client, "employee")

    assert ready.value(f"SELECT locked_until > now() FROM users WHERE email = '{EMPLOYEE.email}'")


def test_quick_sign_in_refuses_a_changed_account_and_anything_unlisted(ready, audit_dir):
    client = ready.app(audit_dir, demo_quick_login=True)
    for body in ({"role": "root"}, {"role": "admin", "email": EMPLOYEE.email}, {}):
        assert client.post("/api/v1/auth/demo-login", json=body,
                           headers={"origin": ORIGIN}).status_code == 422
    ready.run("UPDATE users SET role = 'admin' WHERE email = 'aina.demo@example.com'")

    response = client.post("/api/v1/auth/demo-login", json={"role": "employee"},
                           headers={"origin": ORIGIN})

    assert response.status_code == 401 and "set-cookie" not in response.headers


def test_logins_reports_each_account_without_signing_in(ready, monkeypatch, capsys):
    saved = {"admin": PASSWORDS.admin, "demo": "not-the-demo-password", "application": ready.app_password}
    copied: list[str] = []
    monkeypatch.setattr(demo_database, "saved_passwords", lambda folder: saved)
    monkeypatch.setattr(demo_database, "copy_to_clipboard", lambda value: copied.append(value) or True)
    before = ready.snapshot()

    assert demo_database.logins(ready.target, "admin") == 0

    output = capsys.readouterr().out
    assert "admin.demo@example.com (admin): active, saved password matches" in output
    assert "DOES NOT MATCH" in output and PASSWORDS.admin not in output
    assert copied == [PASSWORDS.admin] and ready.snapshot() == before


def test_reset_restores_the_demo_and_signs_everyone_out(ready, audit_dir):
    client = ready.app(audit_dir)
    with client:
        headers = sign_in(client, EMPLOYEE.email, PASSWORDS.demo)
        assert client.post("/api/v1/tickets", json=TICKET, headers=headers).status_code == 201
        assert ready.value("SELECT count(*) FROM tickets") == len(seed_data.TICKETS) + 1

        ready.reset()

        assert client.get("/api/v1/tickets", headers=headers).status_code == 401
        assert ready.value("SELECT count(*) FROM tickets") == len(seed_data.TICKETS)
        assert ready.value("SELECT count(*) FROM sessions") == 0
        assert ready.value("SELECT min(id) FROM users") == 1
        again = sign_in(client, EMPLOYEE.email, PASSWORDS.demo)
        assert client.get("/api/v1/tickets", headers=again).status_code == 200


def test_a_failed_reseed_leaves_everything_as_it_was(ready, audit_dir):
    client = ready.app(audit_dir)
    with client:
        headers = sign_in(client, EMPLOYEE.email, PASSWORDS.demo)
        client.post("/api/v1/tickets", json=TICKET, headers=headers)
        before = ready.snapshot()

        def fail(name: str) -> None:
            if name == "ticket 5":
                raise RuntimeError("synthetic failure part way")

        with pytest.raises(RuntimeError, match="part way"):
            ready.reset(step=fail)

        assert ready.snapshot() == before
        assert client.get("/api/v1/tickets", headers=headers).status_code == 200


def test_reset_gives_up_when_the_database_is_busy(ready):
    before = ready.snapshot()
    with ready.server.admin(demo.DATABASE) as other, other.transaction():
        other.execute("SELECT * FROM public.tickets FOR UPDATE")
        with pytest.raises(demo.DemoRefused, match="busy"):
            ready.reset(lock_timeout_ms=300)

    assert ready.snapshot() == before


def test_a_request_during_a_reset_never_sees_it_half_done(ready, audit_dir):
    client = ready.app(audit_dir)
    paused, release = threading.Event(), threading.Event()

    def hold(name: str) -> None:
        if name == "emptied":
            paused.set()
            assert release.wait(30)

    with client, ThreadPoolExecutor(2) as threads:
        headers = sign_in(client, EMPLOYEE.email, PASSWORDS.demo)
        resetting = threads.submit(ready.reset, step=hold)
        assert paused.wait(30)
        during = client.get("/api/v1/tickets", headers=headers)  # waits, then gives up
        release.set()
        resetting.result(timeout=60)

    assert during.status_code == 409 and during.json()["error"]["code"] == "CONCURRENT_UPDATE"


@pytest.mark.parametrize("change, message", [
    ("UPDATE users SET email = 'someone@example.org' WHERE id = 2", "demo accounts"),
    ("UPDATE users SET is_active = false, deactivated_at = now() WHERE id = 2", "demo accounts"),
    ("CREATE TABLE other_data (id int)", "tables"),
    ("UPDATE alembic_version SET version_num = '0002'", "revision"),
    ("COMMENT ON DATABASE nexora_demo IS 'something else'", "labelled"),
])
def test_reset_refuses_anything_unexpected(ready, change, message):
    ready.run(change)
    users = ready.value("SELECT count(*) FROM users")

    with pytest.raises(demo.DemoRefused, match=message):
        ready.reset()

    assert ready.value("SELECT count(*) FROM users") == users
    assert ready.value("SELECT count(*) FROM tickets") == len(seed_data.TICKETS)


@pytest.mark.parametrize("change", [{"project_id": "other-project-1"}, {"host": "localhost"}])
def test_reset_refuses_another_project_or_endpoint(ready, change):
    values = {"host": cluster.HOST, "project_id": PROJECT, "port": ready.server.port} | change
    before = ready.snapshot()

    with pytest.raises(demo.DemoRefused, match="labelled"):
        demo.reset(demo.Target(**values), ready.owner_password, PASSWORDS)

    assert ready.snapshot() == before


def test_reset_refuses_every_other_database(prepared):
    """nexora_e2e on the throwaway server, as its own owner: not the demo."""
    owner = "nexora_test_owner"
    engine = create_engine(
        f"postgresql+psycopg://{owner}:{prepared.passwords[owner]}"
        f"@{cluster.HOST}:{prepared.port}/nexora_e2e")
    try:
        with engine.connect() as connection, pytest.raises(demo.DemoRefused, match="not nexora_demo"):
            demo.verify_target(connection, demo.Target(cluster.HOST, PROJECT))
    finally:
        engine.dispose()


def test_the_application_role_cannot_empty_the_database(ready):
    engine = demo.engine_for(ready.target, demo.APP, ready.app_password)
    try:
        for statement in ("TRUNCATE users, sessions, tickets, ticket_events", "DELETE FROM tickets"):
            with engine.connect() as connection, pytest.raises(ProgrammingError):
                connection.execute(text(statement))
    finally:
        engine.dispose()


def test_a_role_with_too_much_privilege_is_refused(ready):
    ready.run(f"GRANT DELETE ON tickets TO {demo.APP}")

    with pytest.raises(GuardError, match="more table privileges"):
        demo.check(ready.target, ready.owner_password, ready.app_password)


@pytest.mark.parametrize("host", [
    "localhost", "127.0.0.1", "db.example.com", "ep-a-pooler.ap-southeast-1.aws.neon.tech",
    "ep-a.ap-southeast-1.aws.neon.tech.evil.example", "ep-a.neon.tech?host=localhost",
])
def test_only_a_direct_neon_endpoint_can_be_named(host):
    with pytest.raises(demo.DemoRefused, match="direct"):
        demo.approved_target(host, PROJECT, "ca.pem")


def test_a_named_endpoint_requires_verified_tls():
    target = demo.approved_target("ep-quiet-sun-1.ap-southeast-1.aws.neon.tech", PROJECT, "ca.pem")

    assert dict(target.tls) == {"sslmode": "verify-full", "sslrootcert": "ca.pem"}


@pytest.mark.parametrize("owner, app", [
    ("short", "a" * 24), ("a" * 24, "a" * 24), ("a" * 23 + "@", "b" * 24),
])
def test_weak_or_url_breaking_role_passwords_are_refused(owner, app):
    with pytest.raises(demo.DemoRefused) as caught:
        demo.check_role_passwords(owner, app)
    assert owner not in str(caught.value)


@pytest.mark.parametrize("app_env", [None, "development", "test", "Production"])
def test_the_command_runs_only_for_production(app_env, monkeypatch, capsys):
    monkeypatch.delenv("APP_ENV", raising=False)
    if app_env:
        monkeypatch.setenv("APP_ENV", app_env)

    assert demo_database.main(["reset", "--unattended"]) == 2
    assert "APP_ENV" in capsys.readouterr().out


def test_an_unattended_reset_needs_the_confirmation_and_every_secret(monkeypatch, capsys):
    for name, value in {
        "APP_ENV": "production", "NEXORA_DEMO_DB_HOST": "ep-a-1.ap-southeast-1.aws.neon.tech",
        "NEXORA_DEMO_PROJECT_ID": PROJECT,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("NEXORA_DEMO_CONFIRM", "NEXORA_DEMO_OWNER_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    assert demo_database.main(["reset", "--unattended"]) == 2
    monkeypatch.setenv("NEXORA_DEMO_CONFIRM", demo.DATABASE)
    assert demo_database.main(["reset", "--unattended"]) == 1
    assert "NEXORA_DEMO_OWNER_PASSWORD is not set" in capsys.readouterr().out


def test_the_web_application_cannot_reach_the_tool():
    """Nothing the API imports leads to the demo tool."""
    import ast
    from pathlib import Path

    import app

    for path in Path(app.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any(n.split(".")[0] in ("tooling", "scripts") for n in names), path
    assert seed.TARGETS.keys() == {"dev", "e2e"}  # the seed command still refuses production
