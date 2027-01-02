"""Member responses: open a link, submit once (app spec §2, §3).

Submitting deletes the invite and inserts the encrypted response in one
transaction. Nothing records which invite produced which response: the invite
row is gone, so it can't share an ``xmin`` (or anything else) with the
response. A used link and a link that never existed look the same.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from app import crypto
from app.models import Invite, Poll, Response
from app.polls import is_accepting, is_full, responses_so_far
from app.tokens import hash_token, looks_like_token


class LinkState(enum.Enum):
    OPEN = "open"
    CLOSED = "closed"
    FULL = "full"  # a poll anyone can answer, with all the responses it takes
    INVALID = "invalid"  # used, or never existed: deliberately the same


class Outcome(enum.Enum):
    ACCEPTED = "accepted"
    INVALID_LINK = "invalid_link"
    CLOSED = "closed"
    FULL = "full"
    EMPTY = "empty"
    TOO_LONG = "too_long"


@dataclass(frozen=True)
class PollView:
    """What a member sees: the question, and how many links were issued or responses received."""
    number: int  # picks the poll's colour and shape; never written on the page
    question: str
    sub_questions: list[str]
    n_links: int  # fixed when the poll is created, so it says nothing about who has answered
    emailed: bool = False  # the links went out by email, from the organiser's list
    n_so_far: int | None = None  # responses received; only for a poll anyone can answer


def normalise(text: str) -> str:
    """Browsers send textarea newlines as CRLF; count each as one character."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def check_text(text: str, max_chars: int) -> Outcome | None:
    """``None`` if the text can be submitted, else why not."""
    if not text:
        return Outcome.EMPTY
    if len(text) > max_chars:
        return Outcome.TOO_LONG
    return None


def _poll_for(session: Session, token: str, *, lock: bool) -> Poll | None:
    if not looks_like_token(token):
        return None
    stmt = (select(Poll).join(Invite, Invite.poll_id == Poll.id)
            .where(Invite.token_hash == hash_token(token)))
    if lock:
        # A close waits for this submit to commit, and so does another submit, so a cap can't be passed.
        stmt = stmt.with_for_update(of=Poll)
    return session.scalars(stmt).one_or_none()


def open_link(session: Session, token: str, now: datetime | None = None) -> tuple[LinkState, PollView | None]:
    """What the member's link shows. Reads only; uses nothing up."""
    try:
        poll = _poll_for(session, token, lock=False)
        if poll is None:
            return LinkState.INVALID, None
        if not is_accepting(poll, now or datetime.now(UTC)):
            return LinkState.CLOSED, None
        anyone = poll.max_responses is not None
        so_far = responses_so_far(session, poll) if anyone else None
        if anyone and so_far >= poll.max_responses:
            return LinkState.FULL, None
        return LinkState.OPEN, PollView(
            number=poll.number, question=poll.question, sub_questions=list(poll.sub_questions or []), n_links=poll.n_invited,
            emailed=poll.group_token_hash is not None, n_so_far=so_far)
    finally:
        session.rollback()


def submit(session: Session, master_key: bytes, token: str, raw_text: str, max_chars: int,
           now: datetime | None = None) -> Outcome:
    """Use up the link and store the response, or change nothing. Commits on success.

    The text is checked before the link is touched, so a too-long response
    doesn't use the link up.
    """
    text = normalise(raw_text)
    problem = check_text(text, max_chars)
    if problem is not None:
        return problem
    try:
        poll = _poll_for(session, token, lock=True)
        if poll is None:
            session.rollback()
            return Outcome.INVALID_LINK
        if not is_accepting(poll, now or datetime.now(UTC)):
            session.rollback()
            return Outcome.CLOSED
        if is_full(session, poll):
            session.rollback()
            return Outcome.FULL
        # Two submits racing on one link: the second waits on the row lock,
        # then finds the row gone and deletes nothing.
        deleted = session.execute(
            delete(Invite).where(Invite.token_hash == hash_token(token)).returning(Invite.poll_id)
        ).scalar_one_or_none()
        if deleted is None:
            session.rollback()
            return Outcome.INVALID_LINK
        data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
        response_id = uuid.uuid4()
        ciphertext, nonce = crypto.encrypt_response(data_key, poll.id, response_id, text)
        session.execute(insert(Response).values(id=response_id, poll_id=poll.id,
                                                ciphertext=ciphertext, nonce=nonce))
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return Outcome.ACCEPTED
