"""Organiser pages over HTTP (app spec §2, §3.5, §9, §11 step 5).

The two most important tests walk ``app.routes`` rather than a hand-written
list, so a route added later is covered without anyone remembering to add it:
- no route returns response text, a response id or ciphertext, in any state;
- another organiser gets the same 404 as for a missing poll, and changes nothing.
"""

import csv
import io
import re
import uuid
from datetime import UTC, datetime
from html import unescape
from urllib.parse import unquote

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from organiser_client import LINKS_RE, build_app, create_poll_via_form, csrf_token, post, respond, sign_in
from report_samples import pet_report, stored
from sqlalchemy import func, select

from app.models import Job, Poll, PollEvent, Report, Response, ShareLink
from pipeline.config import load_config

SECRETS = [
    "SECRET-ALPHA I think the pool should open at six because of my shift work",
    "SECRET-BRAVO keep the hours as they are, it is fine",
    "SECRET-CHARLIE shorten them, the noise keeps unit 4 awake",
]


@pytest.fixture
def built(db_url, master_key, sessions):
    return build_app(db_url, master_key, sessions)


@pytest.fixture
def app(built):
    return built[0]


@pytest.fixture
def owner(built):
    return sign_in(*built, "owner@example.test")


@pytest.fixture
def intruder(built):
    return sign_in(*built, "intruder@example.test")


def _count(session, model, poll_id):
    return session.scalar(select(func.count()).select_from(model).where(model.poll_id == poll_id))


def _to_analysed(session, poll_id):
    """What a finished Analyse run leaves: a stored report, a done job, status analysed."""
    session.add(Report(poll_id=poll_id, run_index=1, report_json=stored(pet_report(), 1)))
    session.add(Job(poll_id=poll_id, status="done", finished_at=datetime.now(UTC)))
    session.get(Poll, poll_id).status = "analysed"
    session.commit()


def _poll_in_state(owner, session, state: str) -> uuid.UUID:
    poll_id, tokens = create_poll_via_form(owner, links=len(SECRETS))
    for token, text in zip(tokens, SECRETS):
        respond(TestClient(owner.app, follow_redirects=False), token, text)
    if state in ("closed", "analysed"):
        assert post(owner, f"/polls/{poll_id}/close").status_code == 303
    if state == "analysed":
        _to_analysed(session, poll_id)
    return poll_id


def _routes(app):
    return [r for r in app.routes if isinstance(r, APIRoute)]


def _path(route, poll_id) -> str:
    return route.path.replace("{poll_id}", str(poll_id)).replace("{token}", "a" * 22)


FORM = {"question": "Another question?", "links": "2", "sub_questions": "", "closes_at": "",
        "tz": "+00:00", "rerun_reason": "Checking a re-run", "confirm": "yes",
        "email": "owner@example.test", "response": "x"}


# ---------------------------------------------------------------------------
# No organiser route returns response text (app spec §3.5)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["open", "closed", "analysed"])
def test_no_route_returns_response_text_ids_or_ciphertext(app, owner, session, state):
    poll_id = _poll_in_state(owner, session, state)
    rows = session.scalars(select(Response).where(Response.poll_id == poll_id)).all()
    assert len(rows) == len(SECRETS)
    forbidden = [s.split()[0] for s in SECRETS] + [s for s in SECRETS]
    forbidden += [str(r.id) for r in rows] + [r.id.hex for r in rows] + [r.ciphertext.hex()[:32] for r in rows]

    # Every GET first (while the responses still exist), then every POST, sign-out last.
    calls = sorted(((m, r.path) for r in _routes(app) for m in r.methods),
                   key=lambda c: (c[0] != "GET", c[1].startswith("/signout"), c[1]))
    walked = set()
    for method, route_path in calls:
        path = route_path.replace("{poll_id}", str(poll_id)).replace("{token}", "a" * 22)
        bodies = []
        if method == "GET":
            bodies.append(owner.get(path).text)
        else:
            r = post(owner, path, **FORM)
            bodies.append(r.text)
            if r.status_code == 303:  # and the page it leads to
                bodies.append(owner.get(r.headers["location"]).text)
        walked.add((method, route_path))
        for body in bodies:
            for secret in forbidden:
                assert secret not in body, f"{method} {route_path} returned response data ({state})"
    assert {("GET", "/polls"), ("GET", "/polls/{poll_id}"), ("POST", "/polls/new"), ("POST", "/polls/{poll_id}/close"),
            ("POST", "/polls/{poll_id}/share"), ("GET", "/polls/{poll_id}/report/details"),
            ("POST", "/polls/{poll_id}/delete")} <= walked


# ---------------------------------------------------------------------------
# Ownership: another organiser can't open or change a poll
# ---------------------------------------------------------------------------


def _snapshot(session, poll_id):
    session.expire_all()
    poll = session.get(Poll, poll_id)
    return (poll.status, poll.wrapped_key, poll.question, _count(session, Response, poll_id),
            _count(session, ShareLink, poll_id), _count(session, Job, poll_id), _count(session, Report, poll_id),
            _count(session, PollEvent, poll_id))


@pytest.mark.parametrize("state", ["open", "analysed"])
def test_another_organiser_gets_404_and_changes_nothing(app, owner, intruder, session, state):
    poll_id = _poll_in_state(owner, session, state)
    before = _snapshot(session, poll_id)
    missing = uuid.uuid4()
    poll_routes = [r for r in _routes(app) if "{poll_id}" in r.path]
    assert len(poll_routes) >= 9
    for route in poll_routes:
        for method in route.methods:
            path, missing_path = _path(route, poll_id), _path(route, missing)
            if method == "GET":
                r, m = intruder.get(path), intruder.get(missing_path)
            else:
                r, m = post(intruder, path, **FORM), post(intruder, missing_path, **FORM)
            assert r.status_code == 404, f"{method} {route.path}"
            assert (m.status_code, m.text.replace(str(missing), "")) == \
                   (r.status_code, r.text.replace(str(poll_id), "")), f"{method} {route.path} reveals the poll"
            assert "Should the pool open later?" not in r.text
    assert _snapshot(session, poll_id) == before
    assert "Should the pool open later?" not in intruder.get("/polls").text


def test_signed_out_visitors_are_sent_to_sign_in(app, owner, session):
    poll_id = _poll_in_state(owner, session, "open")
    stranger = TestClient(app, follow_redirects=False)
    token = csrf_token(stranger)
    for route in _routes(app):
        if not (route.path.startswith("/polls")):
            continue
        for method in route.methods:
            path = _path(route, poll_id)
            r = stranger.get(path) if method == "GET" else stranger.post(path, data={"csrf_token": token, **FORM})
            assert r.status_code == 303 and r.headers["location"] == "/signin", f"{method} {route.path}"
    assert session.get(Poll, poll_id).status == "open"


def test_poll_actions_need_csrf(owner, session):
    poll_id = _poll_in_state(owner, session, "open")
    r = owner.post(f"/polls/{poll_id}/close", data={"csrf_token": "x" * 22})
    assert r.status_code == 403
    session.expire_all()
    assert session.get(Poll, poll_id).status == "open"


# ---------------------------------------------------------------------------
# Creating a poll
# ---------------------------------------------------------------------------


def test_create_poll_shows_working_links_and_lists_it(app, owner, session):
    poll_id, tokens = create_poll_via_form(owner, question="Should dogs be allowed?", links=4,
                                           sub_questions="Off-lead areas?\n\nQuiet hours?")
    assert len(tokens) == 4
    poll = session.get(Poll, poll_id)
    assert poll.status == "open" and poll.sub_questions == ["Off-lead areas?", "Quiet hours?"]
    assert TestClient(app).get(f"/r/{tokens[0]}").status_code == 200
    listing = owner.get("/polls").text
    assert "Should dogs be allowed?" in listing and "0 of 4 responses received" in listing


def test_the_poll_page_shows_the_links_until_it_closes(app, owner, session):
    poll_id, tokens = create_poll_via_form(owner, links=3)
    before = owner.get(f"/polls/{poll_id}").text
    shown = LINKS_RE.search(before).group(1).split()
    assert [link.rsplit("/", 1)[1] for link in shown] == tokens and "text/csv" in before
    stored = session.get(Poll, poll_id).links_ciphertext
    assert all(t.encode() not in stored for t in tokens)
    # A used link stays in the list, unmarked: the organiser knows whose it is.
    respond(TestClient(app), tokens[1], "Yes")
    assert LINKS_RE.search(owner.get(f"/polls/{poll_id}").text).group(1).split() == shown
    post(owner, f"/polls/{poll_id}/close")
    after = owner.get(f"/polls/{poll_id}").text
    assert not any(t in after for t in tokens)
    session.expire_all()
    poll = session.get(Poll, poll_id)
    assert poll.links_ciphertext is None and poll.links_nonce is None


def test_a_poll_from_before_links_were_kept_says_so(owner, session):
    poll_id, tokens = create_poll_via_form(owner, links=3)
    poll = session.get(Poll, poll_id)
    poll.links_ciphertext = poll.links_nonce = None
    session.commit()
    r = owner.get(f"/polls/{poll_id}")
    assert r.status_code == 200 and "can't be shown again" in unescape(r.text) and tokens[0] not in r.text


def test_the_created_page_confirms_and_offers_the_links_as_csv(owner, session):
    r = post(owner, "/polls/new", question="Q?", links="3")
    poll = session.scalars(select(Poll)).one()
    assert r.status_code == 200 and "Poll created" in r.text and f'href="/polls/{poll.id}"' in r.text
    href, name = re.search(r'href="data:text/csv;charset=utf-8,([^"]+)" download="([^"]+)"', r.text).groups()
    assert name == f"fairtake-links-{str(poll.id)[:8]}.csv"
    rows = list(csv.reader(io.StringIO(unquote(unescape(href)))))
    shown = re.search(r'<textarea id="links"[^>]*>([^<]*)</textarea>', r.text).group(1).split()
    assert rows == [["link"], *([link] for link in shown)] and len(shown) == 3


@pytest.mark.parametrize("form, message", [
    ({"links": "4"}, "at least 5 member links"),
    ({"delivery": "email", "addresses": "a@x.test b@x.test c@x.test d@x.test"}, "at least 5 email addresses"),
])
def test_a_poll_needs_five_links_or_addresses(db_url, master_key, sessions, session, form, message):
    minimum = load_config().app.min_links_per_poll  # the real setting; other tests lower it
    app, outbox = build_app(db_url, master_key, sessions, min_links_per_poll=minimum)
    owner = sign_in(app, outbox)
    r = post(owner, "/polls/new", question="Too small?", **form)
    assert r.status_code == 422 and message in r.text and "Too small?" in r.text
    assert session.scalar(select(func.count()).select_from(Poll)) == 0
    assert post(owner, "/polls/new", question="Enough?", links="5").status_code == 200


def test_my_polls_says_who_is_signed_in(owner):
    page = owner.get("/polls").text
    assert "Signed in as owner@example.test" in page and "what anyone wrote" not in page


def test_closing_time_uses_the_chosen_offset(owner, session):
    poll_id, _ = create_poll_via_form(owner, closes_at="2030-01-01T10:00", tz="+11:00")
    assert session.get(Poll, poll_id).closes_at == datetime(2029, 12, 31, 23, 0, tzinfo=UTC)
    assert "Closes automatically on 31 Dec 2029, 23:00 UTC" in owner.get(f"/polls/{poll_id}").text


@pytest.mark.parametrize("data, message", [
    ({"question": "", "links": "3"}, "question is empty"),
    ({"question": "Q?", "links": "0"}, "at least"),
    ({"question": "Q?", "links": "lots"}, "number of member links"),
    ({"question": "Q?", "links": "3", "closes_at": "2001-01-01T10:00"}, "in the past"),
    ({"question": "Q?", "links": "3", "closes_at": "2030-01-01T10:00", "tz": "+99:00"}, "time zone"),
])
def test_create_poll_errors_keep_the_form(owner, session, data, message):
    r = owner.post("/polls/new", data={"csrf_token": csrf_token(owner, "/polls"), **data})
    assert r.status_code == 422 and message in r.text
    assert session.scalar(select(func.count()).select_from(Poll)) == 0


# ---------------------------------------------------------------------------
# The poll page: count, close, Analyse, share, delete
# ---------------------------------------------------------------------------


def test_poll_page_shows_the_count_only(owner, session):
    poll_id, tokens = create_poll_via_form(owner, links=3)
    respond(TestClient(owner.app), tokens[0], SECRETS[0])
    respond(TestClient(owner.app), tokens[1], SECRETS[1])
    page = owner.get(f"/polls/{poll_id}").text
    assert "2 of 3 responses received" in page and "Close the poll now" in page
    assert "never individual answers" in page


def test_hint_when_every_link_is_used(owner, session):
    poll_id, tokens = create_poll_via_form(owner, links=2)
    respond(TestClient(owner.app), tokens[0], SECRETS[0])
    assert "Every member link has been used" not in owner.get(f"/polls/{poll_id}").text
    respond(TestClient(owner.app), tokens[1], SECRETS[1])
    page = owner.get(f"/polls/{poll_id}").text
    assert "Every member link has been used" in page and "Close the poll now" in page
    assert "Only 2 responses. With fewer than 3" in page  # the size gate, from config.yaml
    post(owner, f"/polls/{poll_id}/close")
    page = owner.get(f"/polls/{poll_id}").text
    assert "Every member link has been used" not in page and "Analyse the responses" in page


def test_new_poll_page_explains_the_size_gate(owner):
    page = owner.get("/polls/new").text
    assert "With fewer than 3 usable responses" in page and "Members see how many links there are" in page


def test_no_responses_hint_after_closing(owner, session):
    poll_id, _ = create_poll_via_form(owner, links=2)
    post(owner, f"/polls/{poll_id}/close")
    page = owner.get(f"/polls/{poll_id}").text
    assert "No responses arrived" in page and "Analyse the responses" not in page


def test_size_gate_hint_when_the_gate_is_on(db_url, master_key, sessions, session):
    app, outbox = build_app(db_url, master_key, sessions, pipeline={"min_respondents": 5})
    owner = sign_in(app, outbox, "gated@example.test")
    small = _poll_in_state(owner, session, "closed")  # 3 responses, below a gate of 5
    page = owner.get(f"/polls/{small}").text
    assert "Only 3 responses. With fewer than 5" in page and "Analyse the responses" in page

    big_id, tokens = create_poll_via_form(owner, links=5)
    for token in tokens:
        respond(TestClient(owner.app), token, SECRETS[0])
    post(owner, f"/polls/{big_id}/close")
    assert "With fewer than" not in owner.get(f"/polls/{big_id}").text

    _to_analysed(session, small)  # once there is a report, the hint has done its job
    assert "With fewer than" not in owner.get(f"/polls/{small}").text


def test_close_then_analyse_shows_progress(owner, session):
    poll_id = _poll_in_state(owner, session, "closed")
    page = owner.get(f"/polls/{poll_id}").text
    assert "Analyse the responses" in page and "Close the poll now" not in page
    assert post(owner, f"/polls/{poll_id}/analyse").status_code == 303
    page = owner.get(f"/polls/{poll_id}").text
    assert 'http-equiv="refresh"' in page and "Waiting for the analysis to start" in page
    session.expire_all()
    assert session.get(Poll, poll_id).status == "analysing"
    r = post(owner, f"/polls/{poll_id}/analyse")  # a second click
    assert r.status_code == 409 and "already being analysed" in r.text
    assert _count(session, Job, poll_id) == 1


def test_rerun_needs_a_reason(owner, session):
    poll_id = _poll_in_state(owner, session, "analysed")
    r = post(owner, f"/polls/{poll_id}/analyse", rerun_reason="  ")
    assert r.status_code == 409 and "needs a reason" in r.text
    assert post(owner, f"/polls/{poll_id}/analyse", rerun_reason="A label looked wrong").status_code == 303
    session.expire_all()
    assert session.scalars(select(Job).where(Job.status == "queued")).one().rerun_reason == "A label looked wrong"


def test_owner_can_read_the_report_without_a_report_link(owner, session):
    poll_id = _poll_in_state(owner, session, "analysed")
    page = owner.get(f"/polls/{poll_id}/report")
    assert page.status_code == 200 and f'href="/polls/{poll_id}/report/details"' in page.text
    assert owner.get(f"/polls/{poll_id}/report/details").status_code == 200


def test_no_report_yet(owner, session):
    poll_id = _poll_in_state(owner, session, "closed")
    assert owner.get(f"/polls/{poll_id}/report").status_code == 404


def test_share_links_are_shown_once_and_can_be_revoked(app, owner, session):
    poll_id = _poll_in_state(owner, session, "analysed")
    reader = TestClient(app, follow_redirects=False)

    r = post(owner, f"/polls/{poll_id}/share")
    assert r.status_code == 200 and "Copy this report link now" in r.text
    first = r.text.split('/report/', 1)[1].split('"', 1)[0]
    assert reader.get(f"/report/{first}").status_code == 200
    assert first not in owner.get(f"/polls/{poll_id}").text  # shown once only
    assert "1 report link works" in owner.get(f"/polls/{poll_id}").text

    assert post(owner, f"/polls/{poll_id}/share/revoke").status_code == 303
    assert reader.get(f"/report/{first}").status_code == 404
    assert "No report link yet" in owner.get(f"/polls/{poll_id}").text

    r = post(owner, f"/polls/{poll_id}/share")  # the replacement
    second = r.text.split('/report/', 1)[1].split('"', 1)[0]
    assert second != first and reader.get(f"/report/{second}").status_code == 200
    assert reader.get(f"/report/{first}").status_code == 404


def test_early_delete_needs_confirmation_then_shreds(owner, session):
    poll_id = _poll_in_state(owner, session, "analysed")
    confirm = owner.get(f"/polls/{poll_id}/delete")
    assert confirm.status_code == 200 and "can't be undone" in confirm.text

    r = post(owner, f"/polls/{poll_id}/delete", confirm="")
    assert r.status_code == 409 and "tick the box" in r.text
    assert _count(session, Response, poll_id) == len(SECRETS)

    assert post(owner, f"/polls/{poll_id}/delete", confirm="yes").status_code == 303
    session.expire_all()
    assert _count(session, Response, poll_id) == 0 and session.get(Poll, poll_id).wrapped_key is None
    assert _count(session, Report, poll_id) == 1  # the report stays
    page = owner.get(f"/polls/{poll_id}").text
    assert "Responses deleted on" in page and "Run the analysis again" not in page
    assert "Delete the responses now" not in page

    r = post(owner, f"/polls/{poll_id}/analyse", rerun_reason="One more try")
    assert r.status_code == 409 and "deleted" in r.text
    assert _count(session, Job, poll_id) == 1


def test_early_delete_is_refused_before_a_report(owner, session):
    poll_id = _poll_in_state(owner, session, "closed")
    r = post(owner, f"/polls/{poll_id}/delete", confirm="yes")
    assert r.status_code == 409 and "once a report exists" in r.text
    assert _count(session, Response, poll_id) == len(SECRETS)
