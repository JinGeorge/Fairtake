"""Hosting the demo: settings a host provides, visitors behind a proxy, the image's contents and the front page."""

import base64
import dataclasses
import os
import re

import pytest
import yaml
from fastapi.testclient import TestClient
from organiser_client import csrf_token, make_settings

from app.demo import SAMPLES, load_sample
from app.main import create_app
from app.settings import SettingsError, build_settings
from front_page.build import build, check_demo_url
from pipeline.config import REPO_ROOT, DemoConfig, load_config

CFG = load_config()
NO_CACHE = CFG.model_copy(update={"llm": CFG.llm.model_copy(update={"cache_dir": None})})
ENV = {"FAIRTAKE_MASTER_KEY": base64.b64encode(os.urandom(32)).decode()}
RENDER = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))["services"][0]


# -- settings -----------------------------------------------------------------


@pytest.mark.parametrize("given", ["postgres://u:p@h/d?sslmode=require", "postgresql://u:p@h/d?sslmode=require",
                                   "postgresql+psycopg://u:p@h/d?sslmode=require"])
def test_a_hosts_database_address_gets_the_right_driver(given):
    s = build_settings({**ENV, "FAIRTAKE_DATABASE_URL": given}, NO_CACHE)
    assert s.database_url == "postgresql+psycopg://u:p@h/d?sslmode=require"


def test_a_pooled_neon_address_is_refused_without_showing_it():
    with pytest.raises(SettingsError, match="pooled") as e:
        build_settings({**ENV, "FAIRTAKE_DATABASE_URL": "postgresql://u:hunter2@ep-a-1-pooler.neon.tech/d"}, NO_CACHE)
    assert "hunter2" not in str(e.value)


def test_links_use_the_hosts_address():
    def base(**env):
        return build_settings({**ENV, **env}, NO_CACHE).config.app.base_url

    assert base() == CFG.app.base_url
    assert base(RENDER_EXTERNAL_URL="https://a.onrender.com/") == "https://a.onrender.com"
    assert base(RENDER_EXTERNAL_URL="https://a.onrender.com", FAIRTAKE_BASE_URL="https://b.example") == "https://b.example"
    with pytest.raises(SettingsError, match="BASE_URL"):
        base(FAIRTAKE_BASE_URL="b.example")


def test_the_blueprints_settings_start_the_app_in_production():
    env = {v["key"]: v.get("value") for v in RENDER["envVars"]}
    env |= {**ENV, "FAIRTAKE_ENV": "prod", "FAIRTAKE_DATABASE_URL": "postgresql://u:p@h/d"}
    s = build_settings(env, NO_CACHE)
    assert s.demo and s.env == "prod" and s.client_ip_header == "CF-Connecting-IP"
    assert RENDER["plan"] == "free" and RENDER["healthCheckPath"] == "/healthz"


def test_the_blueprint_holds_no_secrets():
    for var in RENDER["envVars"]:
        if re.search("KEY|DATABASE", var["key"]):
            assert "value" not in var, var["key"]


# -- visitors behind a proxy ----------------------------------------------------


def _start(app, **headers) -> int:
    client = TestClient(app, follow_redirects=False)
    return client.post("/demo", data={"csrf_token": csrf_token(client, "/")}, headers=headers).status_code


def test_limits_count_visitors_behind_a_proxy_apart(db_url, master_key, sessions):
    settings = make_settings(db_url, master_key, demo=DemoConfig(workspaces_per_hour=1))
    app = create_app(dataclasses.replace(settings, demo=True, client_ip_header="CF-Connecting-IP"), sessions)
    assert _start(app, **{"CF-Connecting-IP": "192.0.2.1"}) == 303
    assert _start(app, **{"CF-Connecting-IP": "192.0.2.2"}) == 303
    # A header the visitor can fill in changes nothing.
    assert _start(app, **{"CF-Connecting-IP": "192.0.2.1", "X-Forwarded-For": "192.0.2.9"}) == 429


def test_a_proxy_header_is_ignored_unless_it_is_set(db_url, master_key, sessions):
    settings = make_settings(db_url, master_key, demo=DemoConfig(workspaces_per_hour=1))
    app = create_app(dataclasses.replace(settings, demo=True), sessions)
    assert [_start(app, **{"CF-Connecting-IP": f"192.0.2.{i}"}) for i in (1, 2)] == [303, 429]


def test_health_can_be_read_by_the_front_page_and_says_nothing(db_url, master_key, sessions):
    r = TestClient(create_app(make_settings(db_url, master_key), sessions)).get("/healthz")
    assert r.status_code == 200 and r.text == "ok" and r.headers["access-control-allow-origin"] == "*"
    other = TestClient(create_app(make_settings(db_url, master_key), sessions)).get("/")
    assert "access-control-allow-origin" not in other.headers


# -- the image and the front page -------------------------------------------------


def test_the_image_leaves_out_secrets_and_answer_keys():
    lines = [line for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert lines[0] == "*"  # everything is left out unless it is listed
    assert {line[1:] for line in lines if line.startswith("!")} == {
        "app", "pipeline", "schema", "config.yaml", "alembic.ini", "requirements-app.txt"}


def test_the_front_page_shows_the_sample_and_links_to_the_demo(tmp_path):
    build("https://demo.example/", tmp_path)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    sample = load_sample(SAMPLES[0])
    assert 'href="https://demo.example/"' in html and "connect-src https://demo.example;" in html
    assert "17 of 42 respondents" in html and "8 is early enough thanks" in html
    assert html.count("<li>") >= len(sample.responses) and "{{" not in html
    assert not re.search(r'(?:href|src)="/(?!/)', html)  # the site lives under /Fairtake/, so no root paths
    for ref in re.findall(r'(?:href|src)="([^":#]+)"', html):
        assert (tmp_path / ref).is_file(), ref
    for ref in re.findall(r'url\("([^"]+)"\)', (tmp_path / "css/site.css").read_text(encoding="utf-8")):
        assert (tmp_path / "css" / ref).is_file(), ref


@pytest.mark.parametrize("bad", ["", "http://demo.example", "demo.example", "https://demo.example/x",
                                 'https://demo.example/?"><script>'])
def test_the_front_page_needs_a_plain_https_demo_address(bad):
    with pytest.raises(ValueError, match="demo URL"):
        check_demo_url(bad)
