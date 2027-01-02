"""App settings (app spec §4, §10).

Secrets and deployment values come from the environment (and ``.env``);
tunables come from ``config.yaml`` (section ``app``). Nothing here is ever
printed or logged: ``AppSettings.__repr__`` hides the master key and the
database URL, which can hold a password.

Production checks (app spec §4, §9): the app refuses to start in ``prod`` if
the eval-only LLM cache is on (it would write response text to disk), if the
master key is missing or malformed, or if sign-in links would only be printed
to the console. Dev needs a valid master key too, so there is no built-in
default key that could leak into a deployment.
"""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from pipeline.config import REPO_ROOT, Settings, load_config

ENV_VAR = "FAIRTAKE_ENV"
DATABASE_URL_VAR = "FAIRTAKE_DATABASE_URL"
MASTER_KEY_VAR = "FAIRTAKE_MASTER_KEY"
DEMO_VAR = "FAIRTAKE_DEMO"
MASTER_KEY_BYTES = 32
SMTP_VARS = {"host": "FAIRTAKE_SMTP_HOST", "port": "FAIRTAKE_SMTP_PORT", "username": "FAIRTAKE_SMTP_USER",
             "password": "FAIRTAKE_SMTP_PASSWORD", "sender": "FAIRTAKE_SMTP_FROM"}

# Matches docker-compose.yml; local development only.
DEFAULT_DEV_DATABASE_URL = "postgresql+psycopg://fairtake:fairtake_dev@127.0.0.1:5432/fairtake"


class SettingsError(RuntimeError):
    """The app must not start with these settings."""


@dataclass(frozen=True)
class SmtpSettings:
    """Where sign-in emails are sent from (``email_backend: smtp``). STARTTLS is required."""
    host: str
    port: int
    sender: str
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AppSettings:
    env: Literal["dev", "prod"]
    database_url: str = field(repr=False)
    master_key: bytes = field(repr=False)
    config: Settings = field(repr=False)
    smtp: SmtpSettings | None = field(default=None, repr=False)
    demo: bool = False  # the public demo (app.demo): temporary workspaces, no sign-in, no emails

    @property
    def max_response_chars(self) -> int:
        return self.config.app.max_response_chars


def parse_master_key(value: str | None) -> bytes:
    """Decode a base64 master key; it must be exactly 32 bytes (AES-256)."""
    if not value or not value.strip():
        raise SettingsError(f"{MASTER_KEY_VAR} is not set (see .env.example)")
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise SettingsError(f"{MASTER_KEY_VAR} is not valid base64") from None
    if len(key) != MASTER_KEY_BYTES:
        raise SettingsError(f"{MASTER_KEY_VAR} must decode to {MASTER_KEY_BYTES} bytes")
    return key


def parse_demo(value: str | None) -> bool:
    choice = (value or "").strip().lower()
    if choice not in ("", "0", "false", "1", "true"):
        raise SettingsError(f"{DEMO_VAR} must be true or false")
    return choice in ("1", "true")


def parse_smtp(environ: Mapping[str, str]) -> SmtpSettings:
    values = {k: (environ.get(v) or "").strip() for k, v in SMTP_VARS.items()}
    for key in ("host", "sender"):
        if not values[key]:
            raise SettingsError(f"{SMTP_VARS[key]} must be set when app.email_backend is smtp")
    try:
        port = int(values["port"] or 587)
    except ValueError:
        raise SettingsError(f"{SMTP_VARS['port']} must be a number") from None
    return SmtpSettings(host=values["host"], port=port, sender=values["sender"],
                        username=values["username"] or None, password=values["password"] or None)


def build_settings(environ: Mapping[str, str], config: Settings) -> AppSettings:
    env = environ.get(ENV_VAR, "dev").strip().lower()
    if env not in ("dev", "prod"):
        raise SettingsError(f"{ENV_VAR} must be dev or prod")
    master_key = parse_master_key(environ.get(MASTER_KEY_VAR))
    database_url = environ.get(DATABASE_URL_VAR, "").strip()
    demo = parse_demo(environ.get(DEMO_VAR))
    if env == "prod":
        if config.llm.cache_dir is not None:
            raise SettingsError("llm.cache_dir must be null in production (it would store response text on disk)")
        if not database_url:
            raise SettingsError(f"{DATABASE_URL_VAR} must be set in production")
        if config.app.email_backend == "console" and not demo:  # the demo sends no emails
            raise SettingsError("app.email_backend must not be console in production "
                                "(sign-in links would only be printed)")
    smtp = parse_smtp(environ) if config.app.email_backend == "smtp" else None
    return AppSettings(
        env=env,  # type: ignore[arg-type]
        database_url=database_url or DEFAULT_DEV_DATABASE_URL,
        master_key=master_key,
        config=config,
        smtp=smtp,
        demo=demo,
    )


def load_settings() -> AppSettings:
    """Settings from the process environment, ``.env`` and ``config.yaml``."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - python-dotenv is in requirements.txt
        pass
    else:
        load_dotenv(REPO_ROOT / ".env")
    return build_settings(os.environ, load_config())
