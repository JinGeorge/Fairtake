"""Retention and crypto-shredding (app spec §4).

Shredding a poll deletes its encrypted responses and its wrapped data key in
one transaction, and records a ``shredded`` event (automatic or early). The
report stays: it holds no response text. With the key gone the poll can't be
analysed again (``request_analyse`` checks ``wrapped_key``).

- Early delete: the organiser's "Delete responses now", once a report exists.
- Automatic (``shred_due``, run by the worker each round): 14 days
  (``app.retention_days``) after the first report, or, for a poll that was
  closed but never analysed, 14 days after it closed.

A poll is never shredded while an Analyse job is queued or running.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Poll, PollEvent, Report, Response
from app.polls import PollError

SHREDDED = "shredded"


def _now() -> datetime:
    return datetime.now(UTC)


def _has_report(session: Session, poll_id: uuid.UUID) -> bool:
    return session.scalar(select(func.count()).select_from(Report).where(Report.poll_id == poll_id)) > 0


def shred_poll(session: Session, poll_id: uuid.UUID, *, automatic: bool) -> int:
    """Delete the poll's responses and data key. Returns the number of responses deleted. Commits.

    Early delete (``automatic=False``) needs a stored report, so the
    organiser can't destroy responses that were never analysed by mistake.
    """
    poll = session.scalars(select(Poll).where(Poll.id == poll_id).with_for_update()).one_or_none()
    if poll is None:
        raise PollError("no such poll")
    if poll.wrapped_key is None:
        raise PollError("the responses have already been deleted")
    if poll.status == "analysing":
        raise PollError("the poll is being analysed; wait for the run to finish")
    if poll.status in ("draft", "open"):
        raise PollError("close the poll first")
    if not automatic and not _has_report(session, poll_id):
        raise PollError("responses can be deleted early only once a report exists")
    n = session.execute(delete(Response).where(Response.poll_id == poll_id)).rowcount
    poll.wrapped_key = None
    session.add(PollEvent(poll_id=poll_id, event=SHREDDED, detail="automatic" if automatic else "early"))
    session.commit()
    return n


def due_for_shredding(session: Session, retention_days: int, now: datetime | None = None) -> list[uuid.UUID]:
    """Polls whose responses are past their retention time."""
    cutoff = (now or _now()) - timedelta(days=retention_days)
    first_report = (select(Report.poll_id, func.min(Report.created_at).label("at"))
                    .group_by(Report.poll_id).subquery())
    closed = (select(PollEvent.poll_id, func.max(PollEvent.created_at).label("at"))
              .where(PollEvent.event == "closed").group_by(PollEvent.poll_id).subquery())
    stmt = (select(Poll.id)
            .outerjoin(first_report, first_report.c.poll_id == Poll.id)
            .outerjoin(closed, closed.c.poll_id == Poll.id)
            .where(Poll.wrapped_key.is_not(None), Poll.status.in_(("closed", "analysed", "failed")))
            .where((first_report.c.at <= cutoff) | (first_report.c.at.is_(None) & (closed.c.at <= cutoff))))
    return list(session.scalars(stmt))


def shred_due(session: Session, retention_days: int, now: datetime | None = None) -> list[uuid.UUID]:
    """Shred every poll past its retention time. Commits each. Returns the shredded poll ids."""
    due = due_for_shredding(session, retention_days, now)
    session.rollback()
    shredded = []
    for poll_id in due:
        try:
            shred_poll(session, poll_id, automatic=True)
        except PollError:  # shredded early, or a re-run started, meanwhile
            session.rollback()
            continue
        shredded.append(poll_id)
    return shredded


def shredded_on(session: Session, poll_id: uuid.UUID) -> date | None:
    """The date the poll's responses were deleted, or ``None``."""
    at = session.scalar(select(func.max(PollEvent.created_at))
                        .where(PollEvent.poll_id == poll_id, PollEvent.event == SHREDDED))
    return at.date() if at else None
