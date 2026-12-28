"""Deleting organisers with nothing to keep (app spec §9), including while they are signing in."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from organiser_client import build_app, csrf_token, sign_in
from sqlalchemy import delete, select, text

from app import auth
from app.models import LoginToken, Organiser, OrganiserSession, Poll
from app.polls import OrganiserGone, create_poll, get_or_create_organiser
from app.settings import AppSettings
from app.worker import run_once
from pipeline.config import load_config

EMAIL = "pat@example.test"


def _emails(session) -> set[str]:
    session.rollback()
    return set(session.scalars(select(Organiser.email)))


def _later(**delta) -> datetime:
    return datetime.now(UTC) + timedelta(**delta)


# -- who is deleted -------------------------------------------------------------


def test_an_address_that_never_signed_in_goes_once_its_link_expires(session, app_cfg):
    auth.request_sign_in(session, EMAIL, app_cfg)
    assert auth.prune_organisers(session) == 0
    assert _emails(session) == {EMAIL}
    assert auth.prune_organisers(session, _later(minutes=app_cfg.login_token_minutes + 1)) == 1
    assert _emails(session) == set()
    assert session.scalars(select(LoginToken)).all() == []


def test_a_signed_in_organiser_stays_until_the_session_ends(session, app_cfg):
    auth.sign_in(session, auth.request_sign_in(session, EMAIL, app_cfg), app_cfg)
    assert auth.prune_organisers(session, _later(days=1)) == 0
    assert auth.prune_organisers(session, _later(days=app_cfg.session_days + 1)) == 1
    assert session.scalars(select(OrganiserSession)).all() == []


def test_signed_out_with_no_polls_is_deleted_and_can_sign_in_again(session, app_cfg):
    session_id = auth.sign_in(session, auth.request_sign_in(session, EMAIL, app_cfg), app_cfg)
    auth.sign_out(session, session_id)
    assert auth.prune_organisers(session, _later(hours=1)) == 1
    session_id = auth.sign_in(session, auth.request_sign_in(session, EMAIL, app_cfg), app_cfg)
    assert auth.organiser_for(session, session_id).email == EMAIL


def test_an_organiser_with_a_poll_is_never_deleted(session, new_poll, owner):
    poll_id, _ = new_poll()
    unused = Organiser(email=EMAIL)
    session.add(unused)
    session.commit()
    assert auth.prune_organisers(session, _later(days=3650)) == 1
    assert _emails(session) == {owner.email}
    assert session.get(Poll, poll_id) is not None


def test_the_worker_prunes_and_logs_only_a_count(session, sessions, engine, master_key, caplog):
    caplog.set_level(logging.INFO)
    session.add(Organiser(email=EMAIL))
    session.commit()
    settings = AppSettings(env="dev", database_url="", master_key=master_key, config=load_config())
    assert run_once(engine, sessions, settings, client=None) is False
    assert _emails(session) == set()
    assert "deleted 1 unused organisers" in caplog.text
    assert EMAIL not in caplog.text


# -- at the same moment as the organiser is doing something ---------------------


def test_an_organiser_in_use_is_skipped(session, sessions, app_cfg):
    session.add(Organiser(email=EMAIL))
    session.commit()
    with sessions() as request, sessions() as worker:
        get_or_create_organiser(request, EMAIL)  # a sign-in request, not committed yet
        worker.execute(text("SET lock_timeout = '2s'"))
        assert auth.prune_organisers(worker) == 0
        request.commit()
    assert _emails(session) == {EMAIL}


def _during_a_prune(session, sessions, action):
    """Run ``action`` while a prune has deleted the organiser but not committed; return its future, finished."""
    with sessions() as worker, ThreadPoolExecutor(1) as pool:
        worker.execute(select(Organiser.id).with_for_update())
        worker.execute(delete(Organiser))

        def run():
            with sessions() as s:
                return action(s)

        future = pool.submit(run)
        try:
            waiting = text("SELECT count(*) FROM pg_stat_activity "
                           "WHERE datname = current_database() AND wait_event_type = 'Lock'")
            deadline = time.monotonic() + 10
            while session.scalar(waiting) == 0:
                session.rollback()
                assert not future.done(), "the action didn't wait for the prune"
                assert time.monotonic() < deadline
                time.sleep(0.02)
            session.rollback()
        finally:
            worker.commit()
        future.exception(timeout=10)
        return future


def test_a_sign_in_request_during_a_prune_still_works(session, sessions, app_cfg):
    session.add(Organiser(email=EMAIL))
    session.commit()
    token = _during_a_prune(session, sessions, lambda s: auth.request_sign_in(s, EMAIL, app_cfg)).result()
    assert auth.sign_in(session, token, app_cfg) is not None


def test_signing_in_during_a_prune_is_refused_cleanly(session, sessions, app_cfg):
    token = auth.request_sign_in(session, EMAIL, app_cfg)
    assert _during_a_prune(session, sessions, lambda s: auth.sign_in(s, token, app_cfg)).result() is None


def test_creating_a_poll_during_a_prune_is_refused_cleanly(session, sessions, master_key, app_cfg, owner):
    owner_id = owner.id
    session.rollback()
    future = _during_a_prune(session, sessions, lambda s: create_poll(
        s, master_key, app_cfg, owner_id=owner_id, question="Should the pool open later?", n_links=3))
    with pytest.raises(OrganiserGone):
        future.result()
    assert session.scalars(select(Poll)).all() == []


def test_the_create_page_sends_a_pruned_organiser_to_sign_in(db_url, master_key, sessions, monkeypatch):
    app, outbox = build_app(db_url, master_key, sessions)
    client = sign_in(app, outbox)

    def gone(*args, **kwargs):
        raise OrganiserGone("sign in again")

    monkeypatch.setattr("app.organiser_web.create_poll", gone)
    r = client.post("/polls/new", data={"question": "Open later?", "links": "3", "tz": "+00:00", "output": "page",
                                        "csrf_token": csrf_token(client, "/polls")})
    assert (r.status_code, r.headers["location"]) == (303, "/signin")
