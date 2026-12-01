"""The hidden prompts of the demo database command. No database and no network."""

import pytest

from scripts import demo_database
from tooling import demo

OWNER = "o" * 32
APP = "a-A_0.~" * 5


def typed(monkeypatch, *entries):
    """Feed the hidden prompts, and fail if any prompt would show what is typed."""
    remaining = iter(entries)

    def fake(question, *, echo_char=None):
        assert echo_char == "*"
        return next(remaining)

    monkeypatch.setattr(demo_database, "getpass", fake)
    return remaining


@pytest.mark.parametrize("value", [
    "", "\x16", "x" * 23, "x" * 129, "x" * 30 + " ", "x" * 30 + "!", "x" * 30 + "\n",
    "x" * 30 + "é",
])
def test_the_role_password_rule_is_unchanged(value):
    assert demo.role_password_problem(value)


def test_acceptable_role_passwords():
    assert demo.role_password_problem("x" * 24) is None
    assert demo.role_password_problem(APP) is None


def test_the_description_counts_without_repeating_the_characters():
    text = demo.describe_characters("Secret !\x16#")
    assert text == ("10 characters received; not allowed: 1 spaces, 1 control codes, "
                    "2 other symbols")


def test_a_refused_or_mistyped_password_is_asked_for_again(monkeypatch, capsys):
    remaining = typed(monkeypatch, "\x16", OWNER, "typo", OWNER, OWNER)
    assert demo_database.new_secret("New: ", demo.role_password_problem) == OWNER
    assert next(remaining, None) is None
    output = capsys.readouterr().out
    assert "1 characters received" in output and "differ" in output
    assert OWNER not in output and "typo" not in output


def test_the_second_password_must_differ_from_the_first(monkeypatch, capsys):
    typed(monkeypatch, OWNER, APP, APP)
    problem = demo_database.differing(demo.role_password_problem, OWNER)
    assert demo_database.new_secret("New: ", problem) == APP
    assert "must differ" in capsys.readouterr().out


@pytest.mark.parametrize("entries, code", [
    ((APP, APP), 0), ((APP, OWNER), 1), (("short", "short"), 1),
])
def test_password_test_needs_no_environment_and_connects_nowhere(
        monkeypatch, capsys, entries, code):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setattr(demo_database, "has_console", lambda: True)
    for name in ("provision", "reset", "check", "approved_target", "engine_for"):
        monkeypatch.setattr(demo, name, lambda *a, **k: pytest.fail("reached the database"))
    typed(monkeypatch, *entries)
    assert demo_database.main(["password-test"]) == code
    output = capsys.readouterr().out
    assert all(entry not in output for entry in entries)


TARGET = demo.Target("ep-quiet-sun-1.ap-southeast-1.aws.neon.tech", "quiet-sun-12345678")


@pytest.mark.parametrize("entry, password", [
    ("  npg_abc123\t", "npg_abc123"),
    (f"postgresql://neondb_owner:npg_abc123@{TARGET.host}/neondb?sslmode=require", "npg_abc123"),
    ("psql 'postgresql://neondb_owner:npg_abc123@ep-quiet-sun-1-pooler.ap-southeast-1"
     ".aws.neon.tech/neondb'", "npg_abc123"),
])
def test_the_admin_password_may_arrive_as_a_connection_string(entry, password):
    assert demo_database.admin_password_from(entry, TARGET) == password


def test_a_connection_string_for_another_endpoint_is_refused():
    with pytest.raises(demo.DemoRefused, match="different endpoint") as refused:
        demo_database.admin_password_from(
            "postgresql://u:npg_abc123@ep-other.aws.neon.tech/neondb", TARGET)
    assert "npg_abc123" not in str(refused.value)


def test_saved_passwords_never_replace_a_file_or_enter_a_repository(tmp_path):
    folder = tmp_path / "secrets"
    first, second = (demo_database.save_secrets(folder, text) for text in ("one", "two"))
    assert first != second and first.read_text() == "one" and second.read_text() == "two"

    (tmp_path / "repository" / ".git").mkdir(parents=True)
    with pytest.raises(demo.DemoRefused, match="Git repository"):
        demo_database.save_secrets(tmp_path / "repository" / "secrets", "three")
    assert not (tmp_path / "repository" / "secrets").exists()


def saved_file(folder, owner="own-1"):
    folder.mkdir(exist_ok=True)
    (folder / "nexora-demo-20260101-000000-000000.txt").write_text(
        f"Database role {demo.OWNER} (never give this to Render): {owner}\n"
        f"Database role {demo.APP}: app-2\n\n"
        "Administrator: adm-3\nEvery other demo account: dem-4\n", encoding="utf-8")
    return folder


def test_the_daily_reset_secrets_come_from_a_checked_database(monkeypatch, capsys, tmp_path):
    folder, stored = saved_file(tmp_path / "secrets"), {}
    monkeypatch.setattr(demo, "check", lambda target, owner, app: ({"users": 7}, True))
    monkeypatch.setattr("builtins.input", lambda question: demo.DATABASE)
    monkeypatch.setattr(demo_database, "require_private", lambda repository: None)
    monkeypatch.setattr(demo_database, "set_github_secret",
                        lambda name, value, repository: stored.__setitem__(name, value))

    assert demo_database.github_secrets(TARGET, "someone/ops", folder=folder) == 0

    assert stored == {
        "NEXORA_DEMO_DB_HOST": TARGET.host, "NEXORA_DEMO_PROJECT_ID": TARGET.project_id,
        "NEXORA_DEMO_OWNER_PASSWORD": "own-1", "NEXORA_DEMO_ADMIN_PASSWORD": "adm-3",
        "NEXORA_DEMO_PASSWORD": "dem-4",
    }
    output = capsys.readouterr().out
    assert not any(secret in output for secret in ("own-1", "app-2", "adm-3", "dem-4"))


def test_nothing_is_stored_when_the_check_refuses(monkeypatch, tmp_path):
    def refuse(*arguments):
        raise demo.DemoRefused("not the demo database")

    monkeypatch.setattr(demo, "check", refuse)
    monkeypatch.setattr(demo_database, "require_private", lambda repository: None)
    monkeypatch.setattr(demo_database, "set_github_secret",
                        lambda *a: pytest.fail("stored a secret"))
    with pytest.raises(demo.DemoRefused):
        demo_database.github_secrets(TARGET, "someone/ops", folder=saved_file(tmp_path / "secrets"))


def test_a_secret_is_passed_on_standard_input_only(monkeypatch):
    calls = []

    def run(command, **options):
        calls.append((command, options["input"]))
        return type("Done", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(demo_database.subprocess, "run", run)
    demo_database.set_github_secret("NAME", "value-that-is-secret", "someone/ops")
    assert calls == [(["gh", "secret", "set", "NAME", "--repo", "someone/ops"], "value-that-is-secret")]


@pytest.mark.parametrize("code, visibility", [(0, "PUBLIC"), (0, "INTERNAL"), (1, "")])
def test_secrets_are_never_stored_outside_a_private_repository(monkeypatch, tmp_path, code, visibility):
    answer = type("Done", (), {"returncode": code, "stdout": visibility + "\n"})()
    monkeypatch.setattr(demo_database.subprocess, "run", lambda *a, **k: answer)
    monkeypatch.setattr(demo, "check", lambda *a: pytest.fail("went on"))
    with pytest.raises(demo.DemoRefused, match="not a private repository"):
        demo_database.github_secrets(TARGET, "someone/ops", folder=saved_file(tmp_path / "secrets"))
