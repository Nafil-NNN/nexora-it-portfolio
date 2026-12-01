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
