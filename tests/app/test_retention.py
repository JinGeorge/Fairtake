"""Retention and crypto-shredding (app spec §4, §11 step 5)."""

from datetime import UTC, datetime, timedelta

import pytest
from report_samples import pet_report, stored
from sqlalchemy import func, select, update

from app.analyse import request_analyse
from app.cli import run as cli_run
from app.dashboard_view import poll_page
from app.models import Job, Poll, PollEvent, Report, Response
from app.polls import PollError, close_poll
from app.responses import submit
from app.retention import due_for_shredding, shred_due, shred_poll, shredded_on
from app.settings import AppSettings
from app.worker import run_once
from pipeline.config import load_config

DAYS = 14


def _count(session, model, poll_id):
    return session.scalar(select(func.count()).select_from(model).where(model.poll_id == poll_id))


@pytest.fixture
def closed_poll(session, master_key, new_poll):
    """A closed poll with 3 responses."""
    poll_id, tokens = new_poll(n_links=3)
    for i, token in enumerate(tokens):
        assert submit(session, master_key, token, f"response {i}", 1000).value == "accepted"
    close_poll(session, poll_id)
    return poll_id


def _add_report(session, poll_id, created_at=None):
    report_json = stored(pet_report(), 1) | {"n_received": 3, "n_invited": 3}  # match the poll
    session.add(Report(poll_id=poll_id, run_index=1, report_json=report_json,
                       created_at=created_at or datetime.now(UTC)))
    session.get(Poll, poll_id).status = "analysed"
    session.commit()


def _backdate_close(session, poll_id, days):
    session.execute(update(PollEvent).where(PollEvent.poll_id == poll_id, PollEvent.event == "closed")
                    .values(created_at=datetime.now(UTC) - timedelta(days=days)))
    session.commit()


# ---------------------------------------------------------------------------
# Early delete
# ---------------------------------------------------------------------------


def test_early_delete_removes_responses_and_key_and_keeps_the_report(session, closed_poll):
    _add_report(session, closed_poll)
    assert shred_poll(session, closed_poll, automatic=False) == 3
    session.expire_all()
    assert _count(session, Response, closed_poll) == 0
    assert session.get(Poll, closed_poll).wrapped_key is None
    assert _count(session, Report, closed_poll) == 1
    event = session.scalars(select(PollEvent).where(PollEvent.event == "shredded")).one()
    assert event.detail == "early" and shredded_on(session, closed_poll) == datetime.now(UTC).date()


def test_a_rerun_is_refused_after_a_shred(session, closed_poll):
    _add_report(session, closed_poll)
    shred_poll(session, closed_poll, automatic=False)
    with pytest.raises(PollError, match="deleted"):
        request_analyse(session, closed_poll, rerun_reason="Check again")
    assert _count(session, Job, closed_poll) == 0


def test_early_delete_needs_a_report(session, closed_poll):
    with pytest.raises(PollError, match="once a report exists"):
        shred_poll(session, closed_poll, automatic=False)
    assert _count(session, Response, closed_poll) == 3


def test_no_shred_while_analysing_or_open(session, closed_poll, new_poll):
    request_analyse(session, closed_poll)
    with pytest.raises(PollError, match="being analysed"):
        shred_poll(session, closed_poll, automatic=True)
    open_id, _ = new_poll(n_links=1)
    with pytest.raises(PollError, match="close the poll"):
        shred_poll(session, open_id, automatic=True)


def test_shredding_twice_is_refused(session, closed_poll):
    _add_report(session, closed_poll)
    shred_poll(session, closed_poll, automatic=False)
    with pytest.raises(PollError, match="already been deleted"):
        shred_poll(session, closed_poll, automatic=False)


# ---------------------------------------------------------------------------
# Day 14
# ---------------------------------------------------------------------------


def test_shredded_14_days_after_the_first_report(session, closed_poll):
    first = datetime.now(UTC) - timedelta(days=DAYS, minutes=1)
    _add_report(session, closed_poll, created_at=first)
    session.add(Report(poll_id=closed_poll, run_index=2, report_json=stored(pet_report(), 2),
                       rerun_reason="later run", created_at=datetime.now(UTC)))
    session.commit()  # a later re-run doesn't extend the time
    assert shred_due(session, DAYS) == [closed_poll]
    session.expire_all()
    assert _count(session, Response, closed_poll) == 0 and session.get(Poll, closed_poll).wrapped_key is None
    assert session.scalars(select(PollEvent.detail).where(PollEvent.event == "shredded")).one() == "automatic"
    with pytest.raises(PollError):
        request_analyse(session, closed_poll, rerun_reason="again")


def test_not_shredded_before_day_14(session, closed_poll):
    _add_report(session, closed_poll, created_at=datetime.now(UTC) - timedelta(days=DAYS - 1))
    assert shred_due(session, DAYS) == []
    assert _count(session, Response, closed_poll) == 3


def test_never_analysed_poll_is_shredded_14_days_after_closing(session, closed_poll):
    _backdate_close(session, closed_poll, DAYS - 1)
    assert due_for_shredding(session, DAYS) == []
    _backdate_close(session, closed_poll, DAYS + 1)
    assert shred_due(session, DAYS) == [closed_poll]
    assert _count(session, Response, closed_poll) == 0


def test_open_draft_and_analysing_polls_are_never_due(session, master_key, new_poll):
    new_poll(n_links=1)  # open
    new_poll(n_links=1, publish=False)  # draft
    busy_id, (token,) = new_poll(n_links=1)
    submit(session, master_key, token, "a view", 1000)
    close_poll(session, busy_id)
    request_analyse(session, busy_id)  # analysing
    session.execute(update(PollEvent).values(created_at=datetime.now(UTC) - timedelta(days=100)))
    session.commit()
    assert due_for_shredding(session, DAYS) == []


def test_the_worker_shreds_due_polls(session, sessions, engine, master_key, closed_poll):
    _add_report(session, closed_poll, created_at=datetime.now(UTC) - timedelta(days=DAYS + 1))
    settings = AppSettings(env="dev", database_url="", master_key=master_key, config=load_config())
    assert run_once(engine, sessions, settings, client=None) is False  # no job to run
    session.expire_all()
    assert session.get(Poll, closed_poll).wrapped_key is None


def test_cli_shred_and_shred_expired(session, db_url, master_key, closed_poll, capsys):
    settings = AppSettings(env="dev", database_url=db_url, master_key=master_key, config=load_config())
    assert cli_run(["shred", str(closed_poll)], settings) == 1  # no report yet
    assert "once a report exists" in capsys.readouterr().err
    _add_report(session, closed_poll, created_at=datetime.now(UTC) - timedelta(days=DAYS + 1))
    assert cli_run(["shred-expired"], settings) == 0
    assert "shredded 1 polls" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# What the poll page says
# ---------------------------------------------------------------------------


def test_poll_page_says_when_responses_will_be_and_were_deleted(session, closed_poll):
    first = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    _add_report(session, closed_poll, created_at=first)
    view = poll_page(session, session.get(Poll, closed_poll), DAYS, 5)
    assert view.retention_line.startswith("Responses will be deleted on 15 Dec 2026")
    assert view.can_shred and view.can_rerun
    shred_poll(session, closed_poll, automatic=False)
    session.expire_all()
    view = poll_page(session, session.get(Poll, closed_poll), DAYS, 5)
    assert view.retention_line.startswith("Responses deleted on")
    assert view.responses_line == "3 of 3 responses received, since deleted"  # from the stored report
    assert not view.can_shred and not view.can_rerun and not view.can_analyse
