"""Typed settings, read from the environment (and a local .env file outside production).

APP_ENV itself must be set in the real environment.

Two separate groups on purpose:
- Settings           what the API process needs. It never reads the migration connection.
- MigrationSettings  what the migration tool needs.

Error messages name the setting and the rule, never the value, because values may hold passwords.
"""

import ipaddress
import os
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self, TypeVar
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_PORTS = {"http": 80, "https": 443}
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Anything else in a production database URL is refused: some parameters replace the host.
PRODUCTION_URL_PARAMETERS = frozenset({"sslmode", "sslrootcert", "channel_binding"})
AUDIT_LOG_DIR = Path(__file__).resolve().parents[1] / "logs" / "audit"  # ignored by Git


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class SettingsError(RuntimeError):
    """Invalid or missing configuration. The message holds no setting values."""


_CONFIG = SettingsConfigDict(
    extra="ignore",
    hide_input_in_errors=True,
    frozen=True,
)


def _check_database_url(value: SecretStr) -> SecretStr:
    try:
        url = make_url(value.get_secret_value())
    except Exception:  # the library's message can repeat the URL, so replace it
        raise ValueError("is not a valid database URL") from None
    if url.drivername != "postgresql+psycopg":
        raise ValueError("must start with postgresql+psycopg://")
    if not (url.username and url.host and url.database):
        raise ValueError("must include a user name, host and database name")
    return value


def _require_verified_tls(value: SecretStr) -> None:
    """A production database elsewhere on the network is reached only over verified TLS."""
    url = make_url(value.get_secret_value())
    if set(url.query) - PRODUCTION_URL_PARAMETERS:
        raise ValueError("The database URL may only carry sslmode, sslrootcert and channel_binding")
    if url.host not in LOOPBACK_HOSTS and url.query.get("sslmode") != "verify-full":
        raise ValueError("The database URL must use sslmode=verify-full in production")


class Settings(BaseSettings):
    """Settings for the API process."""

    model_config = _CONFIG

    app_env: AppEnv  # required, no default
    database_url: SecretStr
    # On Render the service's own address is the default, in RENDER_EXTERNAL_URL.
    allowed_origin: str = Field(
        validation_alias=AliasChoices("allowed_origin", "render_external_url"))
    trusted_proxies: Annotated[tuple[str, ...], NoDecode] = ()
    audit_log_dir: Path = AUDIT_LOG_DIR
    # The public demonstration: shared accounts cannot be changed. Required in production.
    demo_mode: bool = False
    # Lets anyone enter one of three demonstration accounts without a password.
    demo_quick_login: bool = False
    # The header in which a trusted proxy gives the visitor's address.
    client_ip_header: Literal["x-forwarded-for", "cf-connecting-ip"] = "x-forwarded-for"
    # Logs the addresses seen at sign-in, for setting up trusted proxies. Otherwise leave off.
    client_ip_diagnostics: bool = False
    # The built web client. When set, the API serves it from the same origin.
    web_dist_dir: Path | None = None

    # Test-only overrides. None means "use the built-in default".
    rate_limit_login_per_ip: int | None = None
    rate_limit_login_global: int | None = None
    rate_limit_password_change: int | None = None
    rate_limit_tickets_short: int | None = None
    rate_limit_tickets_daily: int | None = None

    @field_validator("database_url")
    @classmethod
    def _database_url(cls, value: SecretStr) -> SecretStr:
        _check_database_url(value)
        user = make_url(value.get_secret_value()).username or ""
        if user == "postgres" or user.endswith("_owner"):
            raise ValueError("must use the low-privilege application role, not an owner or superuser")
        return value

    @field_validator("allowed_origin")
    @classmethod
    def _allowed_origin(cls, value: str) -> str:
        """Exactly one origin, written the way a browser sends the Origin header."""
        rule = "must be exactly one origin such as https://host or http://localhost:5173"
        if value != value.strip() or any(c in value for c in " ,*\\") or value != value.lower():
            raise ValueError(rule + " (lower case, no spaces, lists or wildcards)")
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            raise ValueError(rule) from None
        if parts.scheme not in DEFAULT_PORTS or not parts.hostname or "@" in parts.netloc:
            raise ValueError(rule)
        if parts.path or parts.query or parts.fragment or value != f"{parts.scheme}://{parts.netloc}":
            raise ValueError(rule + " (no path, trailing slash, query or fragment)")
        if parts.netloc.endswith(":") or port == 0 or port == DEFAULT_PORTS[parts.scheme]:
            raise ValueError(rule + " (leave out an empty or default port)")
        return value

    @field_validator("audit_log_dir")
    @classmethod
    def _audit_log_dir(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @field_validator("web_dist_dir")
    @classmethod
    def _web_dist_dir(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _split_proxies(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def _trusted_proxies(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            try:
                network = ipaddress.ip_network(item)
            except ValueError:
                raise ValueError("must be a comma-separated list of IP addresses or networks") from None
            if network.prefixlen == 0:
                raise ValueError("must not trust every address")
        return value

    @field_validator(
        "rate_limit_login_per_ip", "rate_limit_login_global", "rate_limit_password_change",
        "rate_limit_tickets_short", "rate_limit_tickets_daily",
    )
    @classmethod
    def _positive(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("must be 1 or more")
        return value

    @model_validator(mode="after")
    def _environment_rules(self) -> Self:
        if self.app_env is AppEnv.PRODUCTION:
            if not self.allowed_origin.startswith("https://"):
                raise ValueError("ALLOWED_ORIGIN must use https in production")
            if not self.demo_mode:
                raise ValueError("DEMO_MODE must be true in production: only the demo is deployed")
            _require_verified_tls(self.database_url)
        if self.demo_mode and self.app_env is AppEnv.DEVELOPMENT:
            raise ValueError("DEMO_MODE is for production and test only")
        if self.demo_quick_login and not self.demo_mode:
            raise ValueError("DEMO_QUICK_LOGIN is allowed only in demo mode")
        if self.client_ip_diagnostics and not self.demo_mode:
            raise ValueError("CLIENT_IP_DIAGNOSTICS is allowed only in demo mode")
        if self.client_ip_header != "x-forwarded-for" and not self.trusted_proxies:
            raise ValueError("CLIENT_IP_HEADER needs TRUSTED_PROXIES")
        overrides = (
            self.rate_limit_login_per_ip,
            self.rate_limit_login_global,
            self.rate_limit_password_change,
            self.rate_limit_tickets_short,
            self.rate_limit_tickets_daily,
        )
        if self.app_env is not AppEnv.TEST and any(v is not None for v in overrides):
            raise ValueError("Rate limit overrides are allowed only when APP_ENV is test")
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @property
    def api_docs_enabled(self) -> bool:
        return self.app_env is not AppEnv.PRODUCTION


class MigrationSettings(BaseSettings):
    """Settings for the migration tool only."""

    model_config = _CONFIG

    app_env: AppEnv
    migration_database_url: SecretStr

    @field_validator("migration_database_url")
    @classmethod
    def _migration_url(cls, value: SecretStr) -> SecretStr:
        return _check_database_url(value)

    @model_validator(mode="after")
    def _transport(self) -> Self:
        if self.app_env is AppEnv.PRODUCTION:
            _require_verified_tls(self.migration_database_url)
        return self


S = TypeVar("S", Settings, MigrationSettings)


def _load(settings_class: type[S], env_file: Path) -> S:
    # The environment is always declared in the real environment, never only by a .env file,
    # so a stray file cannot decide how a server behaves. In production no .env file is read.
    declared = os.environ.get("APP_ENV")
    if not declared:
        raise SettingsError("APP_ENV must be set in the real environment (development, test or production)")
    use_file = None if declared == AppEnv.PRODUCTION else env_file
    try:
        settings = settings_class(_env_file=use_file, _env_file_encoding="utf-8")
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']).upper() or 'SETTINGS'}: {e['msg']}"
            for e in error.errors(include_input=False, include_url=False, include_context=False)
        )
        raise SettingsError(f"Invalid configuration. {problems}") from None
    return settings


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    return _load(Settings, env_file)


def load_migration_settings(env_file: Path = ENV_FILE) -> MigrationSettings:
    return _load(MigrationSettings, env_file)
