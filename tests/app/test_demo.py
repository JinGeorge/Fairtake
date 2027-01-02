"""The public demo (app spec §14): workspaces, samples, limits and cleanup. No LLM calls."""

import dataclasses
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from organiser_client import Outbox, build_app, create_poll_via_form, csrf_token, make_settings, post, respond
from sqlalchemy import func, select, update

from app import demo
from app.analyse import build_poll_input
from app.main import create_app
from app.models import (
    Base, DemoUsage, Job, LoginToken, Organiser, OrganiserSession, Poll, PollMember, Report, Response,
)
from app.report_view import load_report
from app.worker import run_once
from pipeline.config import REPO_ROOT, DemoConfig


def demo_app(db_url, master_key, sessions, **limits):
    settings = make_settings(db_url, master_key, demo=DemoConfig(**limits))
    outbox = Outbox()
    return create_app(dataclasses.replace(settings, demo=True), sessions, mailer=outbox), outbox


def visit(app) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    r = client.post("/demo", data={"csrf_token": csrf_token(client, "/")})
    assert r.status_code == 303 and r.headers["location"] == "/polls", r.text
    return client


@pytest.fixture
def app(db_url, master_key, sessions):
    return demo_app(db_url, master_key, sessions)[0]


def _count(session, model) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(model))


def _sample(session, name) -> Poll:
    session.expire_all()
    return session.scalars(select(Poll).where(Poll.demo_sample == name)).one()


# -- the samples ------------------------------------------------------------


@pytest.mark.parametrize("name", demo.SAMPLES)
def test_samples_copy_their_source_poll(name):
    data = json.loads((demo.DATA_DIR / f"{name}.json").read_text(encoding="utf-8"))
    source = json.loads((REPO_ROOT / data["source"]).read_text(encoding="utf-8"))
    assert data["question"] == source["question"] and data["sub_questions"] == source.get("sub_questions")
    assert data["responses"] == [r["text"] for r in source["responses"]]


def test_the_finished_sample_holds_no_response_ids_and_its_counts_add_up():
    sample = demo.load_sample("early_training")
    report = load_report(sample.report)
    [sub] = report.sub_issues
    assert report.n_received == len(sample.responses) == 42
    assert sum(t.count for t in sub.themes) + sub.other_count + sub.not_addressed == 42
    assert not any(t.response_ids for t in sub.themes) and not any(p.response_ids for p in sub.common_ground)


# -- a visit ----------------------------------------------------------------


def test_one_click_opens_a_workspace_with_both_samples(app, session, master_key):
    client = visit(app)
    page = client.get("/polls").text
    for name in demo.SAMPLES:
        assert demo.load_sample(name).question in page
    pets = _sample(session, "pet_policy")
    assert pets.status == "closed"
    stored = build_poll_input(session, master_key, pets)
    assert sorted(r.text for r in stored.responses) == sorted(demo.load_sample("pet_policy").responses)
    training = _sample(session, "early_training")
    assert "17 of 42 respondents" in client.get(f"/polls/{training.id}/report").text
    assert "demo.invalid" not in page
    assert client.post("/demo", data={"csrf_token": csrf_token(client)}).status_code == 303
    assert _count(session, Organiser) == 1  # a second press keeps the workspace


def test_visitors_cannot_open_each_others_polls(app, session):
    visit(app)
    poll_id = _sample(session, "pet_policy").id
    other = visit(app)
    for path in ("", "/report", "/sample"):
        r = other.get(f"/polls/{poll_id}{path}")
        assert r.status_code == 404 and demo.load_sample("pet_policy").question not in r.text
    assert TestClient(app, follow_redirects=False).get(f"/polls/{poll_id}/sample").status_code == 303


def test_sample_answers_are_shown_and_a_visitors_own_never_are(app, session):
    client = visit(app)
    shown = client.get(f"/polls/{_sample(session, 'early_training').id}/sample").text
    assert "8 is early enough thanks" in shown and "15 of 42 respondents" in shown
    poll_id, tokens = create_poll_via_form(client, links=5)
    respond(TestClient(app), tokens[0], "Zanzibar is my secret answer")
    assert client.get(f"/polls/{poll_id}/sample").status_code == 404
    assert "sample" not in client.get(f"/polls/{poll_id}").text
    for path in ("/polls", f"/polls/{poll_id}"):
        assert "Zanzibar" not in client.get(path).text


def test_every_page_says_it_is_a_demo(app, session):
    client = visit(app)
    poll_id, tokens = create_poll_via_form(client, links=5)
    for path in ("/", "/polls", "/polls/new", f"/polls/{poll_id}", f"/r/{tokens[0]}", "/nothing-here"):
        assert "This is a demo." in client.get(path).text, path


# -- no accounts, no emails --------------------------------------------------


def test_the_demo_has_no_sign_in_and_sends_no_email(db_url, master_key, sessions, session):
    app, outbox = demo_app(db_url, master_key, sessions)
    client = visit(app)
    stranger = TestClient(app, follow_redirects=False)
    assert stranger.get("/signin").headers["location"] == "/"
    r = stranger.post("/signin", data={"email": "a@example.test", "csrf_token": csrf_token(stranger, "/")})
    assert r.headers["location"] == "/" and outbox == [] and _count(session, LoginToken) == 0
    before = _count(session, Poll)
    for delivery in ("email", "anyone"):
        r = post(client, "/polls/new", question="Lunch?", delivery=delivery, email_now="yes",
                 addresses=" ".join(f"p{i}@example.test" for i in range(6)))
        assert r.status_code == 422 and "sends no emails" in r.text
    assert _count(session, Poll) == before and _count(session, PollMember) == 0


# -- limits -------------------------------------------------------------------


def test_poll_and_link_limits(db_url, master_key, sessions):
    client = visit(demo_app(db_url, master_key, sessions, max_polls=3, max_links=6)[0])
    r = post(client, "/polls/new", question="Lunch?", delivery="links", links="7")
    assert r.status_code == 422 and "at most 6 member links" in r.text
    create_poll_via_form(client, links=6)
    r = post(client, "/polls/new", question="Lunch?", delivery="links", links="5")
    assert r.status_code == 422 and "at most 3 polls" in r.text


def test_analyses_are_limited_per_workspace_and_a_refusal_is_not_counted(db_url, master_key, sessions, session):
    client = visit(demo_app(db_url, master_key, sessions, analyses_per_workspace=1)[0])
    pets, training = _sample(session, "pet_policy").id, _sample(session, "early_training").id
    assert post(client, f"/polls/{pets}/analyse").status_code == 303
    assert post(client, f"/polls/{pets}/analyse").status_code == 409  # already running
    r = post(client, f"/polls/{training}/analyse", rerun_reason="again")
    assert r.status_code == 409 and "can run 1 analyses" in r.text
    assert _count(session, Job) == 1
    assert session.scalars(select(DemoUsage.analyses)).one() == 1


def test_the_daily_limit_covers_all_visitors_and_survives_cleanup(db_url, master_key, sessions, session):
    app, _ = demo_app(db_url, master_key, sessions, analyses_per_day=1)
    first = visit(app)
    assert post(first, f"/polls/{_sample(session, 'pet_policy').id}/analyse").status_code == 303
    session.execute(update(Organiser).values(demo_expires_at=datetime.now(UTC)))
    session.commit()
    assert demo.delete_expired_workspaces(session) == 1
    second = visit(app)
    r = post(second, f"/polls/{_sample(session, 'pet_policy').id}/analyse")
    assert r.status_code == 409 and "for today" in r.text
    assert _count(session, Job) == 0


def test_workspaces_are_limited_per_visitor_and_in_total(db_url, master_key, sessions, session):
    def press(app):
        client = TestClient(app, follow_redirects=False)
        return client.post("/demo", data={"csrf_token": csrf_token(client, "/")}).status_code

    app, _ = demo_app(db_url, master_key, sessions, workspaces_per_hour=2)
    assert [press(app) for _ in range(3)] == [303, 303, 429]
    full, _ = demo_app(db_url, master_key, sessions, max_workspaces=2)
    assert press(full) == 503 and _count(session, Organiser) == 2


def test_starting_needs_the_csrf_token(app, session):
    assert TestClient(app).post("/demo").status_code == 403
    assert _count(session, Organiser) == 0


# -- cleanup --------------------------------------------------------------------


def test_the_worker_deletes_expired_workspaces_and_nothing_else(app, db_url, master_key, engine, sessions, session,
                                                                owner, new_poll):
    kept, _ = new_poll()
    client = visit(app)
    poll_id, tokens = create_poll_via_form(client, links=5)
    respond(TestClient(app), tokens[0], "Yes")
    settings = make_settings(db_url, master_key)
    run_once(engine, sessions, settings, client=None)
    assert _count(session, Poll) == 4  # not expired yet
    session.execute(update(Organiser).where(Organiser.demo_expires_at.is_not(None)).values(demo_expires_at=datetime.now(UTC)))
    session.commit()
    run_once(engine, sessions, settings, client=None)
    session.expire_all()
    assert session.scalars(select(Poll.id)).all() == [kept]
    assert session.scalars(select(Organiser.id)).all() == [owner.id]
    for model in (Response, Report, OrganiserSession):
        assert _count(session, model) == 0
    assert client.get("/polls").status_code == 303


def test_a_workspace_lasts_as_long_as_it_says(session, master_key):
    now = datetime.now(UTC)
    demo.start_workspace(session, master_key, DemoConfig(workspace_hours=24), now)
    assert demo.delete_expired_workspaces(session, now + timedelta(hours=23)) == 0
    assert demo.delete_expired_workspaces(session, now + timedelta(hours=24)) == 1


# -- switched off ------------------------------------------------------------------


def test_the_normal_app_has_no_demo(db_url, master_key, sessions):
    app, _ = build_app(db_url, master_key, sessions)
    client = TestClient(app, follow_redirects=False)
    assert "This is a demo." not in client.get("/").text and "Organisers: sign in" in client.get("/").text
    assert client.post("/demo").status_code == 404
    assert not any("sample" in r.path or "demo" in r.path for r in app.routes)
    assert "demo_usage" in Base.metadata.tables
