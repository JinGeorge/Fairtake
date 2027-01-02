"""Member email lists: email everyone, the group link, and sending (app spec §2.1)."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from organiser_client import build_app, csrf_token, post, respond, sign_in
from sqlalchemy import func, select

from app import crypto, members
from app.email import MailServerDown, NotDelivered
from app.members import parse_addresses, send_due
from app.models import Invite, Poll, PollMember, Response
from app.polls import PollError, close_poll, create_poll
from app.responses import Outcome, submit
from app.settings import AppSettings
from app.tokens import hash_token
from app.worker import run_once
from pipeline.config import load_config

ADA, BEN, CAT = "ada@example.test", "ben@example.test", "cat@example.test"
LIST = [ADA, BEN, CAT]
OWNER = "owner@example.test"
LINK_RE = re.compile(r"/r/([A-Za-z0-9_-]{22})\b")


class Post:
    """A mail server that keeps (to, text), and can refuse an address or be down."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.refuse: dict[str, bool] = {}  # address -> permanent
        self.down = False

    @contextmanager
    def __call__(self):
        if self.down:
            raise MailServerDown("ConnectionRefusedError")

        def deliver(to, subject, text):
            if to in self.refuse:
                raise NotDelivered("SMTPRecipientsRefused", permanent=self.refuse[to])
            self.sent.append((to, text))

        yield deliver

    def tokens(self, to) -> list[str]:
        return [LINK_RE.search(text).group(1) for addr, text in self.sent if addr == to]


@pytest.fixture
def mail():
    return Post()


@pytest.fixture
def make(session, master_key, app_cfg, owner):
    def _make(addresses=LIST, email_now=False, **kwargs) -> Poll:
        created = create_poll(session, master_key, app_cfg, owner_id=owner.id, question="Open the pool later?",
                              addresses=list(addresses), email_now=email_now, **kwargs)
        return session.get(Poll, created.poll_id)
    return _make


@pytest.fixture
def send(session, master_key, app_cfg, mail):
    def _send(minutes=0, **cfg):
        return send_due(session, master_key, app_cfg.model_copy(update=cfg), mail,
                        datetime.now(UTC) + timedelta(minutes=minutes))
    return _send


def _count(session, model, poll) -> int:
    return session.scalar(select(func.count()).select_from(model).where(model.poll_id == poll.id))


# -- reading the pasted list ----------------------------------------------------


@pytest.mark.parametrize("text", [
    "ada@example.test\nben@example.test\ncat@example.test",
    "ada@example.test, ben@example.test; cat@example.test",
    " Ada@Example.test   ben@example.test\r\n\r\ncat@example.test, \n ada@example.test",
    'Email\n"Lee, Ada" <ada@example.test>, Ben <ben@example.test>\nmailto:cat@example.test',
])
def test_pasted_lists(text):
    assert parse_addresses(text) == LIST


@pytest.mark.parametrize("text, message", [
    ("", "at least one"), (" \n , ", "at least one"),
    ("ada@example.test\nben at example.test", "“ben at example.test” has no email address"),
    ("ada@example.test, ben@nowhere", "“ben@nowhere” isn't an email address"),
])
def test_bad_lists_say_what_is_wrong(text, message):
    with pytest.raises(PollError, match=re.escape(message)):
        parse_addresses(text)


# -- what is stored ---------------------------------------------------------------


def test_the_list_is_stored_encrypted_with_one_link_each(session, make, master_key):
    poll = make()
    rows = session.scalars(select(PollMember)).all()
    assert len(rows) == poll.n_invited == _count(session, Invite, poll) == 3
    data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
    opened = dict(members._open(data_key, r) for r in rows)
    assert set(opened) == set(LIST)
    assert {hash_token(t) for t in opened.values()} == set(session.scalars(select(Invite.token_hash)))
    for r in rows:
        assert not any(a.encode() in r.ciphertext or a in r.address_hash for a in LIST)


def test_closing_deletes_the_list(session, make, send, mail):
    poll = make(email_now=True)
    close_poll(session, poll.id)
    assert _count(session, PollMember, poll) == 0
    assert send() == (0, 0) and mail.sent == []


def test_nothing_is_sent_after_the_closing_time(session, make, send, mail):
    make(email_now=True, closes_at=datetime.now(UTC) + timedelta(minutes=30))
    assert send(minutes=31) == (0, 0) and mail.sent == []


def test_a_daily_limit_per_organiser(session, make, master_key, app_cfg, owner):
    make()
    small = app_cfg.model_copy(update={"member_emails_per_day": 5})
    with pytest.raises(PollError, match="at most 5 email addresses a day"):
        create_poll(session, master_key, small, owner_id=owner.id, question="Another?", addresses=LIST)


# -- email everyone -----------------------------------------------------------------


def test_everyone_gets_their_own_working_link_once(session, make, send, mail, master_key):
    make(email_now=True)
    assert send() == (3, 0)
    assert send() == (0, 0)
    assert sorted(to for to, _ in mail.sent) == LIST
    tokens = [mail.tokens(a)[0] for a in LIST]
    assert len(set(tokens)) == 3
    assert [submit(session, master_key, t, "Yes", 1000) for t in tokens] == [Outcome.ACCEPTED] * 3
    assert submit(session, master_key, tokens[0], "Yes", 1000) is Outcome.INVALID_LINK


def test_nothing_is_sent_until_asked(session, make, send, mail):
    poll = make()
    assert send() == (0, 0) and mail.sent == []
    members.email_everyone(session, poll)
    assert send() == (3, 0)


def test_a_batch_is_limited_and_the_rest_follow(make, send, mail):
    make(email_now=True)
    assert send(member_email_batch=2) == (2, 0)
    assert send(member_email_batch=2) == (1, 0)
    assert sorted(to for to, _ in mail.sent) == LIST


def test_a_refused_address_fails_and_can_be_retried(session, make, send, mail, master_key):
    poll = make(email_now=True)
    mail.refuse = {BEN: True}
    assert send() == (2, 1)
    panel = members.member_panel(session, master_key, "http://x", poll)
    assert (panel.progress_line, panel.sending, panel.failed) == ("2 of 3 emails sent", False, (BEN,))
    mail.refuse = {}
    members.retry_failed(session, poll)
    assert send() == (1, 0)
    assert [to for to, _ in mail.sent].count(BEN) == 1


def test_a_temporary_refusal_waits_then_tries_again(make, send, mail):
    make(email_now=True)
    mail.refuse = {BEN: False}
    assert send() == (2, 0)
    mail.refuse = {}
    assert send() == (0, 0)  # too soon
    assert send(minutes=2) == (1, 0)


def test_a_mail_server_that_is_down_loses_nothing(make, send, mail):
    make(email_now=True)
    mail.down = True
    assert send() == (0, 0)
    mail.down = False
    assert send(minutes=2) == (3, 0)


def test_it_gives_up_after_five_tries(session, make, send, mail):
    make(email_now=True)
    mail.down = True
    assert [send(minutes=m)[1] for m in (0, 60, 120, 180, 240)] == [0, 0, 0, 0, 3]
    assert set(session.scalars(select(PollMember.status))) == {"failed"}


def test_a_crash_after_sending_repeats_the_same_link(session, sessions, make, master_key, app_cfg, mail):
    make([ADA], email_now=True)

    @contextmanager
    def crashing():
        with mail() as deliver:
            def then_crash(*args):
                deliver(*args)
                raise KeyboardInterrupt
            yield then_crash

    with sessions() as s, pytest.raises(KeyboardInterrupt):
        send_due(s, master_key, app_cfg, crashing)
    assert send_due(session, master_key, app_cfg, mail) == (1, 0)
    first, second = mail.tokens(ADA)
    assert first == second


def test_two_workers_never_send_the_same_email(sessions, make, master_key, app_cfg, mail):
    make([ADA], email_now=True)
    other = []

    @contextmanager
    def while_sending():
        def deliver(*args):
            with sessions() as s:
                other.append(send_due(s, master_key, app_cfg, mail))
        yield deliver

    with sessions() as s:
        assert send_due(s, master_key, app_cfg, while_sending) == (1, 0)
    assert other == [(0, 0)] and mail.sent == []


def test_the_worker_sends_and_logs_no_address_or_link(session, sessions, engine, make, master_key, mail, caplog):
    caplog.set_level(logging.INFO)
    make(email_now=True)
    mail.refuse = {BEN: True}
    settings = AppSettings(env="dev", database_url="", master_key=master_key, config=load_config())
    run_once(engine, sessions, settings, client=None, open_mail=mail)
    assert "member emails: 2 sent, 1 failed" in caplog.text
    for private in (*LIST, *mail.tokens(ADA)):
        assert private not in caplog.text


# -- the pages ------------------------------------------------------------------------


@pytest.fixture
def web(db_url, master_key, sessions):
    return build_app(db_url, master_key, sessions)


def _create(client, addresses="\n".join(LIST), **data):
    r = post(client, "/polls/new", question="Open the pool later?", delivery="email", addresses=addresses, **data)
    return r


def _group_path(html: str) -> str:
    return re.search(r'value="http://[^/"]+(/join/[A-Za-z0-9_-]{22})"', html).group(1)


def _ask(app, path, email):
    with TestClient(app, follow_redirects=False) as visitor:
        return visitor.post(path, data={"email": email, "csrf_token": csrf_token(visitor, path)})


def _text(r) -> str:
    return re.sub(r'value="[^"]*"', "", r.text)


def test_group_link_only(web, send, mail, session):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    r = _create(owner)
    assert r.status_code == 303
    page = owner.get(r.headers["location"]).text
    path = _group_path(page)
    assert "Email everyone their link" in page and "emails sent" not in page
    assert send() == (0, 0)

    assert "Open the pool later?" in TestClient(app).get(path).text
    assert _ask(app, path, "  ADA@example.test ").status_code == 200
    assert send() == (1, 0)
    [token] = mail.tokens(ADA)
    assert OWNER in mail.sent[0][1] and "Open the pool later?" in mail.sent[0][1]
    respond(TestClient(app), token, "Yes please")
    assert session.scalar(select(func.count()).select_from(Response)) == 1
    # The organiser's page shows the response count, never who asked for a link.
    after = owner.get(r.headers["location"]).text
    assert "1 of 3 responses received" in after
    assert ADA not in after and "emails sent" not in after


def test_the_answer_is_the_same_for_listed_and_unlisted_addresses(web, send, mail):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    path = _group_path(owner.get(_create(owner).headers["location"]).text)
    listed, unlisted = _ask(app, path, ADA), _ask(app, path, "stranger@example.test")
    assert (listed.status_code, _text(listed)) == (unlisted.status_code, _text(unlisted))
    assert send() == (1, 0) and [to for to, _ in mail.sent] == [ADA]
    typo = _ask(app, path, "ada@example")
    assert typo.status_code == 422 and "look like an email address" in typo.text


def test_email_everyone_and_group_link_give_the_same_link(web, send, mail, master_key, session):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    location = _create(owner, email_now="yes").headers["location"]
    page = owner.get(location).text
    assert "0 of 3 emails sent" in page and 'http-equiv="refresh"' in page
    assert send() == (3, 0)
    page = owner.get(location).text
    assert "3 of 3 emails sent" in page and 'http-equiv="refresh"' not in page

    path = _group_path(page)
    _ask(app, path, ADA)
    assert owner.get(location).text.count("3 of 3 emails sent") == 1  # asking again doesn't show
    assert send() == (1, 0)
    first, again = mail.tokens(ADA)
    assert first == again
    assert submit(session, master_key, first, "Yes", 1000) is Outcome.ACCEPTED
    _ask(app, path, ADA)  # after answering: the same used-up link, never a new one
    send()
    assert set(mail.tokens(ADA)) == {first}
    assert submit(session, master_key, first, "Yes", 1000) is Outcome.INVALID_LINK


def test_requests_per_address_are_limited_with_the_same_answer(db_url, master_key, sessions, send, mail):
    app, outbox = build_app(db_url, master_key, sessions, member_link_requests_per_hour=2)
    owner = sign_in(app, outbox, OWNER)
    path = _group_path(owner.get(_create(owner).headers["location"]).text)
    answers = set()
    for _ in range(3):
        answers.add(_text(_ask(app, path, ADA)))
        send()
    assert len(answers) == 1 and len(mail.sent) == 2


def test_the_group_link_stops_when_the_poll_closes(web, send, mail):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    location = _create(owner).headers["location"]
    path = _group_path(owner.get(location).text)
    with TestClient(app) as visitor:  # has the page open when the poll closes
        data = {"email": ADA, "csrf_token": csrf_token(visitor, path)}
        post(owner, f"{location}/close")
        assert visitor.post(path, data=data).status_code == 410
        assert visitor.get(path).status_code == 410
    assert "/join/" not in owner.get(location).text
    assert TestClient(app).get("/join/" + "a" * 22).status_code == 404


def test_failed_addresses_are_listed_with_a_retry(web, send, mail):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    location = _create(owner, email_now="yes").headers["location"]
    mail.refuse = {BEN: True}
    send()
    page = owner.get(location).text
    assert BEN in page and ADA not in page and "Try these again" in page
    mail.refuse = {}
    assert post(owner, f"{location}/members/retry").status_code == 303
    assert send() == (1, 0)
    assert "3 of 3 emails sent" in owner.get(location).text


def test_email_everyone_later_from_the_poll_page(web, send, mail):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    location = _create(owner).headers["location"]
    assert post(owner, f"{location}/members/email").status_code == 303
    assert send() == (3, 0)


def test_a_bad_list_keeps_the_form(web, session):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    r = _create(owner, addresses="ada@example.test\nBen <script>")
    assert r.status_code == 422
    assert "has no email address in it" in r.text and "ada@example.test" in r.text
    assert "<script>" not in r.text
    assert session.scalar(select(func.count()).select_from(Poll)) == 0


def test_the_response_form_says_how_the_link_was_sent(web, send, mail):
    app, outbox = web
    owner = sign_in(app, outbox, OWNER)
    _create(owner, email_now="yes")
    send()
    page = TestClient(app).get(f"/r/{mail.tokens(ADA)[0]}").text
    assert "deleted when the poll closes" in page and "The organiser hands out the links" not in page


def test_group_links_never_reach_a_log_line():
    from app.logs import redact
    assert redact("GET /join/abc_DEF-123") == "GET /join/[token]"


# -- a poll anyone with the link can answer ----------------------------------------------


@pytest.fixture
def open_poll(db_url, master_key, sessions):
    """(app, owner, poll page path, shared link path) for a poll that takes up to ``cap`` responses."""
    def _make(cap=200, **settings):
        app, outbox = build_app(db_url, master_key, sessions, max_open_poll_responses=cap, **settings)
        owner = sign_in(app, outbox, OWNER)
        r = post(owner, "/polls/new", question="Pizza or curry?", delivery="anyone")
        assert r.status_code == 303, r.text
        page = r.headers["location"]
        return app, owner, page, _group_path(owner.get(page).text)
    return _make


def test_any_address_gets_one_link_and_everyone_sees_the_count(open_poll, send, mail, session):
    app, owner, page, path = open_poll()
    assert "No responses yet" in TestClient(app).get(path).text
    for address in (ADA, BEN, " ADA@example.test"):
        assert "Your link is on its way" in _ask(app, path, address).text
    assert send() == (2, 0)
    [ada], [ben] = mail.tokens(ADA), mail.tokens(BEN)
    assert ada != ben and OWNER not in mail.sent[0][1]  # strangers don't get the organiser's address
    respond(TestClient(app), ada, "Pizza")
    for visible in (path, f"/r/{ben}"):
        assert "1 response so far" in TestClient(app).get(visible).text
    after = owner.get(page).text
    assert "1 response received" in after and path in after and ADA not in after
    assert "1 response received" in owner.get("/polls").text

    # Asking again after answering sends the same link, which no longer works.
    _ask(app, path, ADA)
    assert send() == (1, 0)
    assert mail.tokens(ADA) == [ada, ada] and TestClient(app).get(f"/r/{ada}").status_code == 404


def test_closing_an_open_poll_deletes_addresses_and_stops_the_link(open_poll, send, mail, session):
    app, owner, page, path = open_poll()
    _ask(app, path, ADA)
    send()
    post(owner, f"{page}/close")
    assert session.scalar(select(func.count()).select_from(PollMember)) == 0
    assert session.scalar(select(func.count()).select_from(Invite)) == 0
    assert TestClient(app).get(path).status_code == 410
    _ask(app, path, BEN)
    assert session.scalar(select(func.count()).select_from(PollMember)) == 0


def test_an_open_poll_stops_at_its_cap(open_poll, send, mail, session):
    app, owner, page, path = open_poll(cap=2)
    for address in LIST:
        _ask(app, path, address)
    send()
    tokens = [mail.tokens(a)[0] for a in LIST]
    late = TestClient(app, follow_redirects=False)
    token = csrf_token(late, f"/r/{tokens[2]}")  # opens the form before the poll is full
    for t in tokens[:2]:
        respond(TestClient(app), t, "Curry")
    r = late.post(f"/r/{tokens[2]}", data={"response": "Pizza", "csrf_token": token})
    for full in (r, late.get(f"/r/{tokens[2]}"), late.get(path),
                 late.post(path, data={"email": "new@example.test", "csrf_token": token})):
        assert full.status_code == 410 and "This poll is full" in full.text
    assert session.scalar(select(func.count()).select_from(Response)) == 2
    html = owner.get(page).text
    assert "The poll is full" in html and "all 2 responses" in html and path not in html


def test_racing_responses_never_pass_the_cap(open_poll, send, mail, session, sessions, master_key):
    app, _, _, path = open_poll(cap=3)
    addresses = [f"p{i}@example.test" for i in range(8)]
    for a in addresses:
        _ask(app, path, a)
    send()

    def one(address):
        with sessions() as s:
            return submit(s, master_key, mail.tokens(address)[0], "Yes", 1000)
    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(one, addresses))
    assert outcomes.count(Outcome.ACCEPTED) == 3 and outcomes.count(Outcome.FULL) == 5
    assert session.scalar(select(func.count()).select_from(Response)) == 3


def test_racing_requests_make_one_link(open_poll, session, sessions, master_key):
    open_poll()
    poll_id = session.scalars(select(Poll.id)).one()

    def ask(_):
        with sessions() as s:
            members.request_link(s, master_key, s.get(Poll, poll_id), ADA)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(ask, range(6)))
    assert session.scalar(select(func.count()).select_from(PollMember)) == 1
    assert session.scalar(select(func.count()).select_from(Invite)) == 1


def test_open_polls_have_a_daily_email_limit(open_poll, send):
    app, _, _, path = open_poll(member_emails_per_day=2)
    assert [_ask(app, path, a).status_code for a in LIST] == [200, 200, 429]
    assert send() == (2, 0)


def test_an_open_poll_has_no_list_to_email(open_poll):
    _, owner, page, _ = open_poll()
    assert "Email everyone" not in owner.get(page).text
    assert post(owner, f"{page}/members/email").status_code == 409
