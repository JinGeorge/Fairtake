"""App settings and production checks (app spec §4)."""

import base64
import os

import pytest

from app.serve import default_port
from app.settings import DEFAULT_DEV_DATABASE_URL, SettingsError, build_settings
from pipeline.config import load_config

CFG = load_config()
NO_CACHE = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": None})})
WITH_CACHE = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": "results/.llm_cache"})})
KEY = base64.b64encode(os.urandom(32)).decode()
PG = "postgresql+psycopg://u:p@db/fairtake"
SMTP_ENV = {"smtp_host": "smtp.example.test", "smtp_from": "Fairtake <signin@example.test>",
            "smtp_password": "smtp-secret-value"}


def with_email(cfg, backend):
    return cfg.model_copy(update={"app": cfg.app.model_copy(update={"email_backend": backend})})


def env(**kw):
    base = {"FAIRTAKE_MASTER_KEY": KEY}
    base.update({f"FAIRTAKE_{k.upper()}": v for k, v in kw.items()})
    return base


def prod_env(**kw):
    return env(env="prod", database_url=PG, **SMTP_ENV, **kw)


PROD_CFG = with_email(NO_CACHE, "smtp")


def test_dev_defaults():
    s = build_settings(env(), WITH_CACHE)  # the eval cache is allowed in dev
    assert s.env == "dev" and s.database_url == DEFAULT_DEV_DATABASE_URL
    assert len(s.master_key) == 32 and s.max_response_chars == 1000


def test_prod_with_cache_dir_refuses_to_start():
    with pytest.raises(SettingsError, match="cache_dir"):
        build_settings(prod_env(), with_email(WITH_CACHE, "smtp"))


def test_prod_without_cache_starts():
    s = build_settings(prod_env(), PROD_CFG)
    assert s.env == "prod" and s.database_url == PG
    assert s.smtp.host == "smtp.example.test" and s.smtp.port == 587


def test_prod_needs_a_database_url():
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        build_settings(env(env="prod", **SMTP_ENV), PROD_CFG)


def test_prod_refuses_console_email():
    with pytest.raises(SettingsError, match="console"):
        build_settings(prod_env(), with_email(NO_CACHE, "console"))


@pytest.mark.parametrize("missing", ["smtp_host", "smtp_from"])
def test_smtp_needs_host_and_sender(missing):
    e = prod_env()
    del e[f"FAIRTAKE_{missing.upper()}"]
    with pytest.raises(SettingsError, match=missing.upper()):
        build_settings(e, PROD_CFG)


def test_repr_hides_smtp_password():
    s = build_settings(prod_env(), PROD_CFG)
    assert "smtp-secret-value" not in repr(s) and "smtp-secret-value" not in repr(s.smtp)


@pytest.mark.parametrize("bad", [None, "", "not base64!!", base64.b64encode(os.urandom(16)).decode()])
def test_bad_master_key_refuses_to_start(bad):
    e = env()
    if bad is None:
        del e["FAIRTAKE_MASTER_KEY"]
    else:
        e["FAIRTAKE_MASTER_KEY"] = bad
    with pytest.raises(SettingsError, match="MASTER_KEY"):
        build_settings(e, NO_CACHE)


def test_unknown_env_rejected():
    with pytest.raises(SettingsError):
        build_settings(env(env="staging"), NO_CACHE)


def test_repr_hides_secrets():
    s = build_settings(env(database_url=PG), NO_CACHE)
    assert KEY not in repr(s) and "u:p" not in repr(s) and repr(s.master_key) not in repr(s)


def test_error_messages_never_echo_the_key():
    bad = base64.b64encode(os.urandom(16)).decode()
    with pytest.raises(SettingsError) as err:
        build_settings({"FAIRTAKE_MASTER_KEY": bad}, NO_CACHE)
    assert bad not in str(err.value)


@pytest.mark.parametrize("url, port", [("http://127.0.0.1:8010", 8010), ("https://fairtake.example", 8000)])
def test_the_app_listens_on_the_port_its_links_use(url, port):
    assert default_port(url) == port


def test_demo_is_off_by_default_and_needs_no_mail_server():
    assert build_settings(env(), NO_CACHE).demo is False
    s = build_settings(env(env="prod", database_url=PG, demo="true"), with_email(NO_CACHE, "console"))
    assert s.demo is True


def test_a_mistyped_demo_setting_refuses_to_start():
    with pytest.raises(SettingsError, match="FAIRTAKE_DEMO"):
        build_settings(env(demo="ture"), NO_CACHE)
