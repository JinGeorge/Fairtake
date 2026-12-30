"""The member form over HTTP (app spec §2, §3.4, §10)."""

import io
import logging
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import csrf
from app.logs import RedactingFilter, access_logger, redact
from app.main import create_app
from app.models import Invite, Poll
from app.settings import AppSettings
from app.tokens import hash_token
from pipeline.config import load_config

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def _settings(db_url, master_key, **app_overrides) -> AppSettings:
    cfg = load_config()
    if app_overrides:
        cfg = cfg.model_copy(update={"app": cfg.app.model_copy(update=app_overrides)})
    return AppSettings(env="dev", database_url=db_url, master_key=master_key, config=cfg)


@pytest.fixture
def client(db_url, master_key, sessions):
    with TestClient(create_app(_settings(db_url, master_key), sessions), follow_redirects=False) as c:
        yield c


def _open_form(client, token) -> str:
    page = client.get(f"/r/{token}")
    assert page.status_code == 200
    return CSRF_RE.search(page.text).group(1)


def _send(client, token, body, csrf_token=None):
    if csrf_token is None:
        csrf_token = _open_form(client, token)
    return client.post(f"/r/{token}", data={"response": body, "csrf_token": csrf_token})


def test_form_shows_question_and_privacy_note(client, new_poll):
    _, (token,) = new_poll(n_links=1, question="Should dogs be allowed?", sub_questions=["Off-lead?"])
    page = client.get(f"/r/{token}")
    assert page.status_code == 200
    assert "Should dogs be allowed?" in page.text and "Off-lead?" in page.text
    assert "deleted no later than 14 days" in page.text and "AI" in page.text
    # Honest about counts: the size gate helps, but doesn't make views impossible to guess.
    assert "With fewer than 3 usable responses" in page.text
    assert "the counts can still make someone's view easy to guess" in page.text
    assert "tell whether you answered" not in page.text
    assert client.cookies.get(csrf.cookie_name(False))
    assert list(client.cookies.keys()) == [csrf.cookie_name(False)]  # the only cookie


def test_form_shows_the_number_of_links_issued(client, new_poll):
    _, tokens = new_poll(n_links=3)
    assert "This poll has 3 links." in client.get(f"/r/{tokens[0]}").text
    assert _send(client, tokens[0], "Yes, dogs are fine.").status_code in (200, 303)
    assert "This poll has 3 links." in client.get(f"/r/{tokens[1]}").text  # issued, not left

    _, (only,) = new_poll(n_links=1)
    assert "This poll has 1 link." in client.get(f"/r/{only}").text


def test_security_headers(client, new_poll):
    _, (token,) = new_poll(n_links=1)
    h = client.get(f"/r/{token}").headers
    assert h["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert "http" not in h["Content-Security-Policy"]  # no third-party sources
    assert h["Cache-Control"] == "no-store"
    assert h["X-Frame-Options"] == "DENY"


@pytest.mark.parametrize("path, kind", [("/static/js/counter.js", "text/javascript"),
                                        ("/static/css/site.css", "text/css")])
def test_static_files_have_runnable_types(client, path, kind):
    # With nosniff, a script served as text/plain is refused by the browser.
    r = client.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith(kind)


def test_submit_then_link_is_used(client, session, new_poll):
    poll_id, (token,) = new_poll(n_links=1)
    sent = _send(client, token, "Open later on weekends")
    assert sent.status_code == 303 and sent.headers["location"] == "/thanks"
    thanks = client.get("/thanks")
    assert thanks.status_code == 200 and "Open later on weekends" not in thanks.text
    assert "tell that it was yours" not in thanks.text  # not promised: counts can reveal views in small polls
    again = client.get(f"/r/{token}")
    assert again.status_code == 404 and "already been used or isn" in again.text
    assert "Should the pool" not in again.text  # no content once used
    assert _send(client, token, "Twice", csrf_token=client.cookies.get(csrf.cookie_name(False))).status_code == 404


@pytest.mark.parametrize("csrf_value", ["", "wrong-token-value-1234567"])
def test_csrf_failure_rejects_and_keeps_link(client, session, new_poll, csrf_value):
    _, (token,) = new_poll(n_links=1)
    _open_form(client, token)
    r = client.post(f"/r/{token}", data={"response": "Yes", "csrf_token": csrf_value})
    assert r.status_code == 403
    assert session.get(Invite, hash_token(token)) is not None


def test_csrf_without_cookie_is_rejected(client, session, new_poll):
    _, (token,) = new_poll(n_links=1)
    form_token = _open_form(client, token)
    client.cookies.clear()
    assert client.post(f"/r/{token}", data={"response": "Yes", "csrf_token": form_token}).status_code == 403
    assert session.get(Invite, hash_token(token)) is not None


def test_too_long_keeps_text_and_link(client, session, new_poll):
    _, (token,) = new_poll(n_links=1)
    body = "word " * 250
    r = _send(client, token, body)
    assert r.status_code == 422 and "longer than 1000 characters" in r.text
    assert body.strip() in r.text
    assert session.get(Invite, hash_token(token)) is not None


def test_empty_response_asks_again(client, new_poll):
    _, (token,) = new_poll(n_links=1)
    r = _send(client, token, "   ")
    assert r.status_code == 422 and "Please write a response" in r.text


def test_text_is_escaped(client, new_poll):
    _, (token,) = new_poll(n_links=1, question="Fix the <b>gate</b>?")
    page = client.get(f"/r/{token}")
    assert "&lt;b&gt;gate&lt;/b&gt;" in page.text and "<b>gate</b>" not in page.text
    r = _send(client, token, "<script>alert(1)</script>" + "x" * 1000)
    assert "<script>alert(1)" not in r.text and "&lt;script&gt;alert(1)" in r.text


def test_closed_poll_shows_closed(client, session, new_poll):
    poll_id, (token,) = new_poll(n_links=1)
    form_token = _open_form(client, token)
    session.get(Poll, poll_id).status = "closed"
    session.commit()
    assert client.get(f"/r/{token}").status_code == 410
    assert _send(client, token, "Yes", csrf_token=form_token).status_code == 410


def test_rate_limit(db_url, master_key, sessions, new_poll):
    _, (token,) = new_poll(n_links=1)
    app = create_app(_settings(db_url, master_key, rate_limit_per_minute=3), sessions)
    with TestClient(app) as c:
        codes = [c.get(f"/r/{token}").status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        assert c.get("/thanks").status_code == 200  # only /r/ is limited


def test_no_log_line_holds_a_token(client, session, new_poll):
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        _, tokens = new_poll(n_links=2)
        _send(client, tokens[0], "Yes")
        client.get(f"/r/{tokens[1]}")
        client.get("/r/not-a-real-token-at-all")
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
    out = buf.getvalue()
    assert "/r/[token]" in out
    assert not any(t in out for t in tokens) and "not-a-real-token" not in out
    assert "testclient" not in out  # no client address either


def test_tracebacks_are_redacted():
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(RedactingFilter())
    log = logging.getLogger("test.redaction")
    log.addHandler(handler)
    try:
        try:
            raise RuntimeError("failed on /r/AbCdEfGhIjKlMnOpQrStUv?x=1")
        except RuntimeError:
            log.exception("error at %s", "/r/AbCdEfGhIjKlMnOpQrStUv")
    finally:
        log.removeHandler(handler)
    out = buf.getvalue()
    assert "AbCdEfGh" not in out
    assert "error at /r/[token]" in out and "RuntimeError: failed on /r/[token]" in out


def test_redact():
    assert redact("GET /r/abc_DEF-123/x?y") == "GET /r/[token]/x?y"
    assert redact("/thanks") == "/thanks"
    assert access_logger.name == "app.access"
