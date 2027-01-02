"""The design (UIDesign.md): a poll's look across its life, My polls, towers, the new-poll steps, error pages."""

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from organiser_client import build_app, create_poll_via_form, csrf_token, post, respond, sign_in
from report_samples import dues_report, pet_report, stored, too_few_report
from sqlalchemy import delete, update

from app.artwork import PAGE_LOOKS, poll_look
from app.dashboard_view import percent_received
from app.models import Poll, Report, Response
from app.organiser_web import CANT_CREATE, start_step
from app.report_view import TOWER_HEIGHT, simple_view, tower_height

BLOCK = re.compile(r'class="block [^"]*?block-(yellow|pink|blue|lilac)[ "].*?(<svg class="shape".*?</svg>)', re.S)


@pytest.fixture
def app_and_owner(db_url, master_key, sessions):
    app, outbox = build_app(db_url, master_key, sessions)
    return app, sign_in(app, outbox, "owner@example.test")


def _looks(client, path) -> list[tuple[str, str]]:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BLOCK.findall(r.text)


def _store(session, poll_id, report, *, shredded=False):
    session.add(Report(poll_id=poll_id, run_index=1, report_json=stored(report, 1)))
    session.execute(update(Poll).where(Poll.id == poll_id).values(status="analysed"))
    if shredded:
        session.execute(delete(Response).where(Response.poll_id == poll_id))
        session.execute(update(Poll).where(Poll.id == poll_id).values(wrapped_key=None))
    session.commit()


def test_a_poll_keeps_its_look_through_its_whole_life(app_and_owner, session):
    app, owner = app_and_owner
    poll_id, tokens = create_poll_via_form(owner, links=3)
    [look] = _looks(owner, f"/polls/{poll_id}")
    number = session.get(Poll, poll_id).number
    assert look == (poll_look(number).colour, str(poll_look(number).svg))
    assert _looks(owner, "/polls") == [look]
    assert _looks(TestClient(app), f"/r/{tokens[0]}") == [look]
    respond(TestClient(app), tokens[0], "Yes")
    post(owner, f"/polls/{poll_id}/close")
    assert _looks(owner, f"/polls/{poll_id}") == [look]
    _store(session, poll_id, pet_report())
    r = post(owner, f"/polls/{poll_id}/share")
    shared = "/report/" + r.text.split("/report/", 1)[1].split('"', 1)[0]
    for client, path in ((owner, "/polls"), (owner, f"/polls/{poll_id}/report"), (owner, f"/polls/{poll_id}/delete"),
                         (TestClient(app), shared), (TestClient(app), f"{shared}/details")):
        assert _looks(client, path) == [look], path


def test_member_and_report_pages_never_show_the_poll_id(app_and_owner, session):
    app, owner = app_and_owner
    poll_id, tokens = create_poll_via_form(owner, links=3)
    form = TestClient(app).get(f"/r/{tokens[0]}").text
    _store(session, poll_id, pet_report())
    link = "/report/" + post(owner, f"/polls/{poll_id}/share").text.split("/report/", 1)[1].split('"', 1)[0]
    for page in (form, TestClient(app).get(link).text, TestClient(app).get(f"{link}/details").text):
        assert str(poll_id) not in page and poll_id.hex not in page


def test_a_used_link_never_shows_which_poll_it_was_for(app_and_owner):
    app, owner = app_and_owner
    quiet = PAGE_LOOKS["quiet"]
    for question in ("First?", "Second?", "Third?", "Fourth?"):
        _, tokens = create_poll_via_form(owner, question=question, links=2)
        respond(TestClient(app), tokens[0], "Yes")
        page = TestClient(app).get(f"/r/{tokens[0]}").text
        assert BLOCK.findall(page) == [(quiet.colour, str(quiet.svg))]


def test_tiles_lead_to_the_report_once_there_is_one(app_and_owner, session):
    _, owner = app_and_owner
    poll_id, _ = create_poll_via_form(owner, links=3)
    page = owner.get("/polls").text
    assert "Collecting responses" in page and "Manage poll" in page and "View report" not in page
    _store(session, poll_id, dues_report())
    page = owner.get("/polls").text
    assert "Report ready" in page and f'href="/polls/{poll_id}/report"' in page and f'href="/polls/{poll_id}"' in page


def test_a_count_only_report_is_labelled_as_such(app_and_owner, session):
    _, owner = app_and_owner
    poll_id, _ = create_poll_via_form(owner, links=3)
    _store(session, poll_id, too_few_report())
    for path in ("/polls", f"/polls/{poll_id}"):
        page = owner.get(path).text
        assert "Too few responses" in page and "Report ready" not in page


def test_my_polls_keeps_the_count_after_the_responses_are_deleted(app_and_owner, session):
    _, owner = app_and_owner
    poll_id, _ = create_poll_via_form(owner, links=45)
    _store(session, poll_id, pet_report(), shredded=True)  # that report received 40
    assert "40 of 45 responses received" in owner.get("/polls").text


def _places(client) -> dict[str, list[str]]:
    """The questions in each part of My polls, in page order."""
    html = client.get("/polls").text
    found = re.findall(r'tile-(featured|current|earlier).*?<span class="question-text">(.*?)</span>', html, re.S)
    return {place: [q for p, q in found if p == place] for place in ("featured", "current", "earlier")}


def test_my_polls_features_the_newest_report_and_moves_finished_polls_down(app_and_owner, session):
    _, owner = app_and_owner
    ids = {}
    for question in ("Old report", "New report", "Counts only", "Open", "Closed with answers", "Closed and empty"):
        ids[question], tokens = create_poll_via_form(owner, question=question, links=3)
        if question == "Closed with answers":
            respond(TestClient(app_and_owner[0]), tokens[0], "Yes")
        if question.startswith("Closed"):
            post(owner, f"/polls/{ids[question]}/close")
    _store(session, ids["Old report"], pet_report())
    _store(session, ids["New report"], dues_report())
    _store(session, ids["Counts only"], too_few_report())
    places = _places(owner)
    assert places["featured"] == ["New report"]
    assert sorted(places["current"]) == ["Closed with answers", "Open"]  # still waiting for the organiser
    assert sorted(places["earlier"]) == ["Closed and empty", "Counts only", "Old report"]


def test_my_polls_lists_newest_first_with_colours_in_turn(app_and_owner):
    app, owner = app_and_owner
    questions = [f"Question {c}?" for c in "CADBE"]
    for q in questions:
        create_poll_via_form(owner, question=q)
    page = owner.get("/polls").text
    assert re.findall(r'<span class="question-text">([^<]+)', page) == questions[::-1]
    assert [colour for colour, _ in _looks(owner, "/polls")] == ["yellow", "lilac", "blue", "pink", "yellow"]


def test_my_polls_without_a_report_features_nothing(app_and_owner):
    _, owner = app_and_owner
    create_poll_via_form(owner, links=3)
    assert _places(owner)["featured"] == [] and "Earlier polls" not in owner.get("/polls").text


def test_towers_share_one_scale_across_the_report():
    for report in (pet_report(), dues_report()):
        bars = [b for sub in simple_view(report, "Q?").sub_issues for b in sub.bars]
        largest = max(b.count for b in bars)
        assert all(b.tower == tower_height(b.count, largest) and b.x_of_y.startswith(f"{b.count} of ") for b in bars)
        assert max(b.tower for b in bars) == TOWER_HEIGHT
    assert tower_height(1, 200) == 3 and tower_height(0, 0) == 0  # one person's view is always visible


def test_no_polls_yet(app_and_owner):
    assert "Ask your first question" in app_and_owner[1].get("/polls").text


@pytest.mark.parametrize("error, step", [
    (None, 1),
    ("The question is empty", 1),
    ("A sub-question is longer than 500 characters", 1),
    ("at most 5 sub-questions", 1),
    ("“the question list” has no email address in it", 2),
    ("it needs at least 5 member links", 2),
    ("the closing time is in the past", 2),
])
def test_the_form_reopens_at_the_step_with_the_problem(error, step):
    assert start_step(error and f"{CANT_CREATE}{error}.") == step


def test_a_refused_poll_keeps_everything_that_was_entered(app_and_owner):
    _, owner = app_and_owner
    r = owner.post("/polls/new", data={
        "csrf_token": csrf_token(owner, "/polls"), "question": "Longer hours?", "sub_questions": "Weekdays?\nWeekends?",
        "delivery": "email", "addresses": "not an address", "closes_at": "2031-01-01T10:00", "tz": "+11:00"})
    assert r.status_code == 422 and 'data-start="2"' in r.text
    for entered in ("Longer hours?", "Weekdays?\nWeekends?", "not an address", "2031-01-01T10:00",
                    '<option value="+11:00" selected>'):
        assert entered in r.text


@pytest.mark.parametrize("n, invited, percent", [(0, 10, 0), (1, 300, 1), (5, 10, 50), (299, 300, 99), (300, 300, 100),
                                                 (3, 0, 0)])
def test_percent_received(n, invited, percent):
    assert percent_received(n, invited) == percent


def test_wrong_addresses_get_a_page_not_json(app_and_owner):
    _, owner = app_and_owner
    for path, status in (("/nothing/here", 404), ("/polls/not-an-id", 422)):
        r = owner.get(path)
        assert r.status_code == status and "We can&#39;t find that page" in r.text.replace("can't", "can&#39;t")
        assert "Content-Security-Policy" in r.headers


def test_a_crash_gets_a_page_with_the_security_headers_and_no_details(app_and_owner, monkeypatch):
    app, owner = app_and_owner

    def broken(*args):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.organiser_web.my_polls", broken)
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies = owner.cookies
    r = client.get("/polls")
    assert r.status_code == 500 and "Something went wrong" in r.text and "secret detail" not in r.text
    assert "Content-Security-Policy" in r.headers and r.headers["Cache-Control"] == "no-store"


def test_pages_have_no_inline_styles_or_scripts(app_and_owner, session):
    app, owner = app_and_owner
    poll_id, tokens = create_poll_via_form(owner, links=3)
    pages = [owner.get(p).text for p in ("/polls", "/polls/new", f"/polls/{poll_id}")]
    pages += [TestClient(app).get(p).text for p in ("/", "/signin", f"/r/{tokens[0]}", "/thanks", f"/r/{uuid.uuid4().hex[:22]}")]
    for page in pages:
        assert "style=" not in page and not re.search(r"<script(?! src=)", page) and "http-equiv=\"refresh" not in page


@pytest.mark.parametrize("path, kind", [("/static/fonts/bricolage-grotesque-latin.woff2", "font/woff2"),
                                        ("/static/favicon.svg", "image/svg+xml")])
def test_new_static_types(app_and_owner, path, kind):
    r = app_and_owner[1].get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith(kind)
