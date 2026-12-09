"""App settings and production checks (app spec §4)."""

import base64
import os

import pytest

from app.settings import DEFAULT_DEV_DATABASE_URL, SettingsError, build_settings
from pipeline.config import load_config

CFG = load_config()
NO_CACHE = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": None})})
WITH_CACHE = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": "results/.llm_cache"})})
KEY = base64.b64encode(os.urandom(32)).decode()
PG = "postgresql+psycopg://u:p@db/fairtake"


def env(**kw):
    base = {"FAIRTAKE_MASTER_KEY": KEY}
    base.update({f"FAIRTAKE_{k.upper()}": v for k, v in kw.items()})
    return base


def test_dev_defaults():
    s = build_settings(env(), WITH_CACHE)  # the eval cache is allowed in dev
    assert s.env == "dev" and s.database_url == DEFAULT_DEV_DATABASE_URL
    assert len(s.master_key) == 32 and s.max_response_chars == 1000


def test_prod_with_cache_dir_refuses_to_start():
    with pytest.raises(SettingsError, match="cache_dir"):
        build_settings(env(env="prod", database_url=PG), WITH_CACHE)


def test_prod_without_cache_starts():
    s = build_settings(env(env="prod", database_url=PG), NO_CACHE)
    assert s.env == "prod" and s.database_url == PG


def test_prod_needs_a_database_url():
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        build_settings(env(env="prod"), NO_CACHE)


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
