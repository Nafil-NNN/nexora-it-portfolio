"""Settings rules. All values here are synthetic; no database is contacted."""

import traceback

import pytest

from app.config import AppEnv, SettingsError, load_migration_settings, load_settings

SECRET = "SYNTHETIC-secret-value"
APP_URL = f"postgresql+psycopg://nexora_app:{SECRET}@localhost:5432/nexora_dev"
VALID = {
    "APP_ENV": "development",
    "DATABASE_URL": APP_URL,
    "ALLOWED_ORIGIN": "http://localhost:5173",
}
PRODUCTION = {
    **VALID, "APP_ENV": "production", "ALLOWED_ORIGIN": "https://tickets.example.com",
    "DEMO_MODE": "true",
}


@pytest.fixture
def no_file(tmp_path):
    return tmp_path / "missing.env"


def set_env(monkeypatch, values):
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def write_env(tmp_path, values):
    path = tmp_path / ".env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


def test_valid_development_settings(monkeypatch, no_file):
    set_env(monkeypatch, VALID)
    settings = load_settings(no_file)

    assert settings.app_env is AppEnv.DEVELOPMENT
    assert settings.trusted_proxies == ()
    assert settings.api_docs_enabled and not settings.secure_cookies


def test_valid_production_settings(monkeypatch, no_file):
    set_env(monkeypatch, PRODUCTION)
    settings = load_settings(no_file)

    assert settings.secure_cookies and not settings.api_docs_enabled


@pytest.mark.parametrize("missing", ["APP_ENV", "DATABASE_URL", "ALLOWED_ORIGIN"])
def test_required_settings_have_no_default(monkeypatch, no_file, missing):
    set_env(monkeypatch, {k: v for k, v in VALID.items() if k != missing})

    with pytest.raises(SettingsError, match=missing):
        load_settings(no_file)


@pytest.mark.parametrize("value", ["prod", "Production", "staging", ""])
def test_unknown_environment_is_rejected(monkeypatch, no_file, value):
    set_env(monkeypatch, {**VALID, "APP_ENV": value})

    with pytest.raises(SettingsError, match="APP_ENV"):
        load_settings(no_file)


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:5173", "http://127.0.0.1:5173", "https://tickets.example.com",
     "https://tickets.example.com:8443"],
)
def test_accepted_origins(monkeypatch, no_file, origin):
    set_env(monkeypatch, {**VALID, "ALLOWED_ORIGIN": origin})

    assert load_settings(no_file).allowed_origin == origin


@pytest.mark.parametrize(
    "origin",
    ["", "null", "*", "localhost:5173", "ftp://localhost", "http://", "http://localhost:5173/",
     "http://localhost:5173/app", "http://localhost:5173?a=1", "http://localhost:5173#x",
     "http://localhost:5173?", "http://localhost:5173#", "http://user@localhost:5173",
     "http://a.example,http://b.example", "http://a.example http://b.example",
     "https://*.example.com", "HTTP://localhost:5173", "http://Localhost:5173",
     "http://localhost:80", "https://example.com:443", "http://localhost:", "http://localhost:0",
     "http://localhost:99999", "http://localhost:abc"],
)
def test_rejected_origins(monkeypatch, no_file, origin):
    set_env(monkeypatch, {**VALID, "ALLOWED_ORIGIN": origin})

    with pytest.raises(SettingsError, match="ALLOWED_ORIGIN"):
        load_settings(no_file)


def test_production_requires_https_origin(monkeypatch, no_file):
    set_env(monkeypatch, {**PRODUCTION, "ALLOWED_ORIGIN": "http://tickets.example.com"})

    with pytest.raises(SettingsError, match="https"):
        load_settings(no_file)


@pytest.mark.parametrize(
    "url",
    [f"postgresql://nexora_app:{SECRET}@localhost/nexora_dev",
     f"sqlite:///{SECRET}.db",
     f"postgresql+psycopg://nexora_app:{SECRET}@localhost",
     f"postgresql+psycopg://localhost/{SECRET}",
     f"not a url {SECRET}",
     f"postgresql+psycopg://nexora_app:{SECRET}@localhost:notaport/nexora_dev",
     f"postgresql+psycopg://postgres:{SECRET}@localhost/nexora_dev",
     f"postgresql+psycopg://nexora_owner:{SECRET}@localhost/nexora_dev",
     f"postgresql+psycopg://nexora_test_owner:{SECRET}@localhost/nexora_test"],
)
def test_bad_database_urls_are_rejected_without_echoing_them(monkeypatch, no_file, url):
    set_env(monkeypatch, {**VALID, "DATABASE_URL": url})

    with pytest.raises(SettingsError, match="DATABASE_URL") as caught:
        load_settings(no_file)

    shown = "".join(traceback.format_exception(caught.value)) + repr(caught.value)
    assert SECRET not in shown


def test_other_errors_do_not_echo_secrets(monkeypatch, no_file):
    set_env(monkeypatch, {**VALID, "ALLOWED_ORIGIN": f"http://x/{SECRET}", "APP_ENV": SECRET})

    with pytest.raises(SettingsError) as caught:
        load_settings(no_file)

    assert SECRET not in "".join(traceback.format_exception(caught.value))


def test_secret_is_hidden_when_settings_are_printed(monkeypatch, no_file):
    set_env(monkeypatch, VALID)
    settings = load_settings(no_file)

    assert SECRET not in repr(settings) + str(settings) + settings.model_dump_json()
    assert settings.database_url.get_secret_value() == APP_URL


@pytest.fixture
def declared_development(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")


def test_env_file_is_read_outside_production(tmp_path, declared_development):
    assert load_settings(write_env(tmp_path, VALID)).allowed_origin == VALID["ALLOWED_ORIGIN"]


def test_real_environment_wins_over_env_file(monkeypatch, tmp_path, declared_development):
    monkeypatch.setenv("ALLOWED_ORIGIN", "http://localhost:9999")

    assert load_settings(write_env(tmp_path, VALID)).allowed_origin == "http://localhost:9999"


def test_production_never_reads_the_env_file(monkeypatch, tmp_path):
    path = write_env(tmp_path, PRODUCTION)
    monkeypatch.setenv("APP_ENV", "production")

    with pytest.raises(SettingsError, match="DATABASE_URL"):
        load_settings(path)


@pytest.mark.parametrize("values", [VALID, PRODUCTION], ids=["development", "production"])
def test_app_env_cannot_come_from_the_env_file(tmp_path, values):
    with pytest.raises(SettingsError, match="real environment"):
        load_settings(write_env(tmp_path, values))


def test_migration_tool_also_needs_a_real_app_env(tmp_path):
    values = {"APP_ENV": "test", "MIGRATION_DATABASE_URL": APP_URL}
    with pytest.raises(SettingsError, match="real environment"):
        load_migration_settings(write_env(tmp_path, values))


def test_env_file_cannot_change_the_declared_environment(tmp_path, declared_development):
    path = write_env(tmp_path, {**VALID, "APP_ENV": "test"})

    assert load_settings(path).app_env is AppEnv.DEVELOPMENT


OVERRIDES = ["RATE_LIMIT_LOGIN_PER_IP", "RATE_LIMIT_LOGIN_GLOBAL", "RATE_LIMIT_PASSWORD_CHANGE",
             "RATE_LIMIT_TICKETS_SHORT", "RATE_LIMIT_TICKETS_DAILY"]


@pytest.mark.parametrize("name", OVERRIDES)
@pytest.mark.parametrize("base", [VALID, PRODUCTION], ids=["development", "production"])
def test_rate_limit_overrides_are_refused_outside_test(monkeypatch, no_file, name, base):
    set_env(monkeypatch, {**base, name: "1000"})

    with pytest.raises(SettingsError, match="only when APP_ENV is test"):
        load_settings(no_file)


def test_override_in_env_file_is_refused_in_development(tmp_path, declared_development):
    with pytest.raises(SettingsError, match="only when APP_ENV is test"):
        load_settings(write_env(tmp_path, {**VALID, "RATE_LIMIT_LOGIN_PER_IP": "1000"}))


def test_rate_limit_overrides_work_in_test(monkeypatch, no_file):
    set_env(monkeypatch, {**VALID, "APP_ENV": "test", "RATE_LIMIT_LOGIN_PER_IP": "1000"})

    assert load_settings(no_file).rate_limit_login_per_ip == 1000


def test_trusted_proxies_are_parsed(monkeypatch, no_file):
    set_env(monkeypatch, {**VALID, "TRUSTED_PROXIES": "127.0.0.1, 10.0.0.0/8,::1"})

    assert load_settings(no_file).trusted_proxies == ("127.0.0.1", "10.0.0.0/8", "::1")


def test_empty_trusted_proxies_line_means_none(tmp_path, declared_development):
    assert load_settings(write_env(tmp_path, {**VALID, "TRUSTED_PROXIES": ""})).trusted_proxies == ()


@pytest.mark.parametrize("value", ["proxy.example.com", "10.0.0.1/8", "0.0.0.0/0", "::/0", "*"])
def test_bad_trusted_proxies_are_rejected(monkeypatch, no_file, value):
    set_env(monkeypatch, {**VALID, "TRUSTED_PROXIES": value})

    with pytest.raises(SettingsError, match="TRUSTED_PROXIES"):
        load_settings(no_file)


def test_api_settings_never_hold_the_migration_connection(tmp_path, declared_development):
    owner_url = f"postgresql+psycopg://nexora_owner:{SECRET}@localhost/nexora_dev"
    settings = load_settings(write_env(tmp_path, {**VALID, "MIGRATION_DATABASE_URL": owner_url}))

    assert not hasattr(settings, "migration_database_url")
    assert "nexora_owner" not in str(settings.model_dump())


def test_migration_settings_are_separate(monkeypatch, no_file):
    owner_url = f"postgresql+psycopg://nexora_owner:{SECRET}@localhost/nexora_dev"
    set_env(monkeypatch, {"APP_ENV": "development", "MIGRATION_DATABASE_URL": owner_url})
    settings = load_migration_settings(no_file)

    assert settings.migration_database_url.get_secret_value() == owner_url
    assert SECRET not in repr(settings)


def test_audit_log_directory_must_be_absolute(monkeypatch, no_file, tmp_path):
    set_env(monkeypatch, {**VALID, "AUDIT_LOG_DIR": "relative/folder"})
    with pytest.raises(SettingsError, match="AUDIT_LOG_DIR"):
        load_settings(no_file)
    monkeypatch.setenv("AUDIT_LOG_DIR", str(tmp_path))
    assert load_settings(no_file).audit_log_dir == tmp_path


def test_default_audit_log_directory_is_inside_the_ignored_logs_folder(monkeypatch, no_file):
    set_env(monkeypatch, VALID)
    monkeypatch.delenv("AUDIT_LOG_DIR", raising=False)
    directory = load_settings(no_file).audit_log_dir

    assert directory.is_absolute() and directory.parts[-3:] == ("backend", "logs", "audit")


def test_the_hosting_service_address_is_the_default_origin(monkeypatch, no_file):
    without = {k: v for k, v in PRODUCTION.items() if k != "ALLOWED_ORIGIN"}
    set_env(monkeypatch, {**without, "RENDER_EXTERNAL_URL": "https://nexora-it-demo.onrender.com"})
    assert load_settings(no_file).allowed_origin == "https://nexora-it-demo.onrender.com"

    monkeypatch.setenv("ALLOWED_ORIGIN", "https://tickets.example.com")
    assert load_settings(no_file).allowed_origin == "https://tickets.example.com"


def test_the_hosting_service_address_is_checked_like_any_origin(monkeypatch, no_file):
    without = {k: v for k, v in PRODUCTION.items() if k != "ALLOWED_ORIGIN"}
    set_env(monkeypatch, {**without, "RENDER_EXTERNAL_URL": "http://nexora-it-demo.onrender.com"})
    with pytest.raises(SettingsError, match="https in production"):
        load_settings(no_file)
