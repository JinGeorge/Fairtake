"""Organiser sign-in and sessions (app spec §9, §11 step 5)."""

import io
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from organiser_client import build_app, csrf_token, make_settings, request_link, sign_in
from sqlalchemy import func, select

from app import auth
from app.logs import RedactingFilter, access_logger
from app.main import create_app
from app.models import LoginToken, Organiser, OrganiserSession
from app.tokens import hash_token
from pipeline.config import load_config

CFG = load_config().app


@pytest.fixture
def built(db_url, master_key, sessions):
    return build_app(db_url, master_key, sessions)


@pytest.fixture
def app(built):
    return built[0]


@pytest.fixture
def outbox(built):
    return built[1]


@pytest.fixture
def client(app):
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _strip_csrf(html: str) -> str:
    return re.sub(r'value="[A-Za-z0-9_-]{16,64}"', 'value=""', html)


# ---------------------------------------------------------------------------
# Tokens (service)
# ---------------------------------------------------------------------------


def test_sign_in_tokens_are_stored_only_as_hashes(session):
    token = auth.request_sign_in(session, "Pat@Example.TEST ", CFG)
    row = session.scalars(select(LoginToken)).one()
    assert row.token_hash == hash_token(token) and token not in row.token_hash
    assert session.get(Organiser, row.organiser_id).email == "pat@example.test"


def test_sign_in_token_is_single_use(session):
    token = auth.request_sign_in(session, "pat@example.test", CFG)
    first = auth.sign_in(session, token, CFG)
    assert first is not None
    assert auth.sign_in(session, token, CFG) is None


def test_sign_in_token_expires(session):
    now = datetime.now(UTC)
    token = auth.request_sign_in(session, "pat@example.test", CFG, now=now)
    late = now + timedelta(minutes=CFG.login_token_minutes, seconds=1)
    assert auth.sign_in(session, token, CFG, now=late) is None
    assert auth.sign_in(session, token, CFG, now=now + timedelta(minutes=1)) is not None


@pytest.mark.parametrize("bad", [
    "", "not-an-email", "a@b", "x" * 320 + "@example.test",
    # More than one recipient, or a display name: a sign-in email must go to one typed address only.
    "a@example.test,b@example.test", "a@example.test;b@example.test", "Pat <pat@example.test>",
    '"pat"@example.test', "pat@example.test\nbcc@example.test", "pat@exa mple.test", "a@@example.test",
])
def test_malformed_addresses_get_no_token(session, bad):
    assert auth.request_sign_in(session, bad, CFG) is None
    assert session.scalar(select(func.count()).select_from(Organiser)) == 0


def test_sessions_are_stored_as_hashes_and_expire(session):
    token = auth.request_sign_in(session, "pat@example.test", CFG)
    sid = auth.sign_in(session, token, CFG)
    row = session.scalars(select(OrganiserSession)).one()
    assert row.id_hash == hash_token(sid)
    assert auth.organiser_for(session, sid).email == "pat@example.test"
    later = datetime.now(UTC) + timedelta(days=CFG.session_days, minutes=1)
    assert auth.organiser_for(session, sid, now=later) is None
    assert auth.organiser_for(session, "garbage") is None and auth.organiser_for(session, None) is None


@pytest.mark.parametrize("good", ["pat@example.test", "Pat.O'Neil+polls@Mail.Example.org", "a-b_c@sub-1.example.co.uk"])
def test_plain_addresses_are_accepted(session, good):
    assert auth.request_sign_in(session, good, CFG) is not None
    assert session.scalars(select(Organiser.email)).one() == good.lower()


def test_cli_owner_uses_the_same_check(session):
    from app.polls import PollError, get_or_create_organiser
    with pytest.raises(PollError, match="not an email address"):
        get_or_create_organiser(session, "a@example.test,b@example.test")


def test_the_first_sign_in_creates_the_organiser_once(session):
    auth.request_sign_in(session, "pat@example.test", CFG)
    auth.request_sign_in(session, "PAT@example.test", CFG)
    assert session.scalar(select(func.count()).select_from(Organiser)) == 1


# ---------------------------------------------------------------------------
# Over HTTP
# ---------------------------------------------------------------------------


def test_opening_the_link_does_not_use_it_up(client, outbox, session):
    request_link(client, "pat@example.test")
    token = outbox.token_for("pat@example.test")
    for _ in range(3):  # an email scanner opening the link, maybe more than once
        page = client.get(f"/signin/{token}")
        assert page.status_code == 200 and 'method="post"' in page.text
    assert session.scalars(select(LoginToken)).one().used is False
    r = client.post(f"/signin/{token}", data={"csrf_token": csrf_token(client)})
    assert r.status_code == 303 and r.headers["location"] == "/polls"
    session.expire_all()
    assert session.scalars(select(LoginToken)).one().used is True


def test_a_used_link_is_refused_over_http(app, outbox):
    first = sign_in(app, outbox, "pat@example.test")
    token = outbox.token_for("pat@example.test")
    other = TestClient(app, follow_redirects=False)
    r = other.post(f"/signin/{token}", data={"csrf_token": csrf_token(other)})
    assert r.status_code == 400 and "expired or was already used" in r.text
    assert "set-cookie" not in r.headers or auth.cookie_name(False) not in r.headers["set-cookie"]
    assert first.get("/polls").status_code == 200


def test_sign_in_needs_csrf(client, outbox):
    request_link(client, "pat@example.test")
    token = outbox.token_for("pat@example.test")
    r = client.post(f"/signin/{token}", data={"csrf_token": "x" * 22})
    assert r.status_code == 403


def test_same_answer_for_known_unknown_and_malformed_addresses(app, outbox):
    sign_in(app, outbox, "known@example.test")
    answers = []
    for email in ("known@example.test", "new-person@example.test", "not-an-email"):
        c = TestClient(app, follow_redirects=False)
        r = request_link(c, email)
        answers.append((r.status_code, _strip_csrf(r.text)))
    assert answers[0] == answers[1] == answers[2]
    assert "If that address can sign in" in answers[0][1]


def test_no_email_is_sent_to_a_list_of_addresses(app, outbox):
    known = TestClient(app, follow_redirects=False)
    expected = _strip_csrf(request_link(known, "pat@example.test").text)
    c = TestClient(app, follow_redirects=False)
    r = request_link(c, "victim1@example.test,victim2@example.test")
    assert (r.status_code, _strip_csrf(r.text)) == (200, expected)  # the same answer
    assert [to for to, _ in outbox] == ["pat@example.test"]


def test_the_link_is_emailed(client, outbox):
    request_link(client, "pat@example.test")
    (to, link), = outbox
    assert to == "pat@example.test"
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/signin/[A-Za-z0-9_-]{22}", link)


def test_session_cookie_flags_dev(client, outbox):
    request_link(client, "pat@example.test")
    token = outbox.token_for("pat@example.test")
    r = client.post(f"/signin/{token}", data={"csrf_token": csrf_token(client)})
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith(auth.cookie_name(False))][0]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower() and "Max-Age=" in cookie


def test_session_cookie_is_secure_in_production(db_url, master_key, sessions):
    from organiser_client import Outbox
    outbox = Outbox()
    settings = make_settings(db_url, master_key, env="prod")
    with TestClient(create_app(settings, sessions, mailer=outbox), base_url="https://testserver",
                    follow_redirects=False) as c:
        c.get("/signin")
        c.post("/signin", data={"email": "pat@example.test", "csrf_token": c.cookies.get("__Host-fairtake_csrf")})
        token = outbox.token_for("pat@example.test")
        r = c.post(f"/signin/{token}", data={"csrf_token": c.cookies.get("__Host-fairtake_csrf")})
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith("__Host-fairtake_session=")][0]
    assert "Secure" in cookie and "HttpOnly" in cookie and "Path=/" in cookie


def test_sign_out_ends_this_session_only(app, outbox):
    a = sign_in(app, outbox, "pat@example.test")
    b = sign_in(app, outbox, "pat@example.test")
    r = a.post("/signout", data={"csrf_token": csrf_token(a, "/polls")})
    assert r.status_code == 200 and "signed out" in r.text
    assert a.get("/polls").status_code == 303
    assert b.get("/polls").status_code == 200


def test_sign_out_everywhere(app, outbox, session):
    a = sign_in(app, outbox, "pat@example.test")
    b = sign_in(app, outbox, "pat@example.test")
    other = sign_in(app, outbox, "someone-else@example.test")
    a.post("/signout", data={"csrf_token": csrf_token(a, "/polls"), "everywhere": "yes"})
    assert a.get("/polls").status_code == 303 and b.get("/polls").status_code == 303
    assert other.get("/polls").status_code == 200
    assert session.scalar(select(func.count()).select_from(OrganiserSession)) == 1


def test_sign_out_everywhere_cancels_unused_sign_in_links(db_url, master_key, sessions):
    app, outbox = build_app(db_url, master_key, sessions, signin_rate_limit_per_minute=100)
    a = sign_in(app, outbox, "pat@example.test")
    visitor = TestClient(app, follow_redirects=False)
    links = {}
    for email in ("pat@example.test", "someone-else@example.test"):
        request_link(visitor, email)
        links[email] = outbox.token_for(email)

    def use(email):
        return visitor.post(f"/signin/{links[email]}", data={"csrf_token": csrf_token(visitor)}).status_code
    a.post("/signout", data={"csrf_token": csrf_token(a, "/polls"), "everywhere": "yes"})
    assert use("pat@example.test") == 400
    assert use("someone-else@example.test") == 303  # nobody else's link is touched
    assert sign_in(app, outbox, "pat@example.test").get("/polls").status_code == 200  # a new link works


def test_plain_sign_out_leaves_unused_links(app, outbox):
    a = sign_in(app, outbox, "pat@example.test")
    visitor = TestClient(app, follow_redirects=False)
    request_link(visitor, "pat@example.test")
    a.post("/signout", data={"csrf_token": csrf_token(a, "/polls")})
    r = visitor.post(f"/signin/{outbox.token_for('pat@example.test')}", data={"csrf_token": csrf_token(visitor)})
    assert r.status_code == 303


def test_signed_in_organiser_skips_the_sign_in_page(app, outbox):
    c = sign_in(app, outbox)
    r = c.get("/signin")
    assert r.status_code == 303 and r.headers["location"] == "/polls"


def test_sign_in_routes_are_rate_limited_per_client(db_url, master_key, sessions):
    app, _ = build_app(db_url, master_key, sessions, signin_rate_limit_per_minute=3)
    with TestClient(app, follow_redirects=False) as c:
        codes = [c.get("/signin/" + "a" * 22).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_sign_in_emails_are_limited_per_address_with_the_same_answer(db_url, master_key, sessions):
    app, outbox = build_app(db_url, master_key, sessions, signin_emails_per_hour=2)
    with TestClient(app, follow_redirects=False) as c:
        answers = {_strip_csrf(request_link(c, "pat@example.test").text) for _ in range(3)}
    assert len(outbox) == 2 and len(answers) == 1


def test_sign_in_tokens_never_reach_a_log_line(app, outbox):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    access_logger.addHandler(handler)
    access_logger.setLevel(logging.INFO)
    try:
        sign_in(app, outbox, "pat@example.test")
    finally:
        access_logger.removeHandler(handler)
    token = outbox.token_for("pat@example.test")
    assert "/signin/[token]" in stream.getvalue() and token not in stream.getvalue()
