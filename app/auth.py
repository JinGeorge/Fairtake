"""Organiser sign-in by email magic link, sessions and ownership (app spec §9).

- ``request_sign_in`` makes a single-use sign-in token (15 minutes) and returns
  it for emailing. The organiser row is created on the first request, so the
  answer and the work done are the same for a new and a known address.
- Opening the emailed link only shows a button. ``sign_in`` (the POST) uses
  the token up atomically and starts a session (about 30 days).
- Sign-in tokens and session ids are stored only as SHA-256 hashes.
- ``prune_organisers`` (run by the worker each round) deletes organisers with no
  polls, no live session and no live sign-in token.
- ``owned_poll`` is the one ownership check every organiser route uses: another
  organiser's poll looks the same as a poll that doesn't exist.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from app.models import LoginToken, Organiser, OrganiserSession, Poll
from app.polls import get_or_create_organiser, hold_organiser, normalise_email
from app.tokens import hash_token, looks_like_token, new_token
from pipeline.config import AppConfig

_DEV_COOKIE = "fairtake_session"
_PROD_COOKIE = "__Host-fairtake_session"


def _now() -> datetime:
    return datetime.now(UTC)


def cookie_name(secure: bool) -> str:
    return _PROD_COOKIE if secure else _DEV_COOKIE


def request_sign_in(session: Session, email: str, cfg: AppConfig, now: datetime | None = None) -> str | None:
    """Store a new sign-in token for ``email`` and return it, or ``None`` for a malformed address. Commits."""
    now = now or _now()
    address = normalise_email(email)
    if address is None:
        return None
    organiser = get_or_create_organiser(session, address)
    session.execute(delete(LoginToken).where(LoginToken.expires_at <= now))  # housekeeping
    token = new_token()
    session.add(LoginToken(token_hash=hash_token(token), organiser_id=organiser.id,
                           expires_at=now + timedelta(minutes=cfg.login_token_minutes), used=False))
    session.commit()
    return token


def sign_in(session: Session, token: str, cfg: AppConfig, now: datetime | None = None) -> str | None:
    """Use up a sign-in token and start a session; return the plain session id, or ``None``. Commits.

    A single UPDATE checks unused + not expired and marks the token used, so
    two presses of the button can't both sign in.
    """
    now = now or _now()
    if not looks_like_token(token):
        return None
    owner_id = session.scalar(select(LoginToken.organiser_id).where(LoginToken.token_hash == hash_token(token)))
    if owner_id is None or not hold_organiser(session, owner_id):
        session.rollback()
        return None
    organiser_id = session.execute(
        update(LoginToken)
        .where(LoginToken.token_hash == hash_token(token), LoginToken.used.is_(False), LoginToken.expires_at > now)
        .values(used=True)
        .returning(LoginToken.organiser_id)
    ).scalar_one_or_none()
    if organiser_id is None:
        session.rollback()
        return None
    session_id = new_token()
    session.execute(delete(OrganiserSession).where(OrganiserSession.expires_at <= now))  # housekeeping
    session.add(OrganiserSession(id_hash=hash_token(session_id), organiser_id=organiser_id,
                                 expires_at=now + timedelta(days=cfg.session_days)))
    session.commit()
    return session_id


def organiser_for(session: Session, session_id: str | None, now: datetime | None = None) -> Organiser | None:
    """The signed-in organiser for a session cookie, or ``None``."""
    if not session_id or not looks_like_token(session_id):
        return None
    now = now or _now()
    row = session.scalars(select(OrganiserSession).where(OrganiserSession.id_hash == hash_token(session_id),
                                                         OrganiserSession.expires_at > now)).one_or_none()
    if row is None:
        return None
    return session.get(Organiser, row.organiser_id)


def sign_out(session: Session, session_id: str | None) -> None:
    """End this session only. Commits."""
    if session_id and looks_like_token(session_id):
        session.execute(delete(OrganiserSession).where(OrganiserSession.id_hash == hash_token(session_id)))
        session.commit()


def sign_out_everywhere(session: Session, organiser_id: uuid.UUID) -> int:
    """End every session of this organiser and cancel their unused sign-in links. Commits.

    Links go first: this waits for a sign-in already using one, whose new
    session is then ended with the rest.
    """
    session.execute(delete(LoginToken).where(LoginToken.organiser_id == organiser_id))
    n = session.execute(delete(OrganiserSession).where(OrganiserSession.organiser_id == organiser_id)).rowcount
    session.commit()
    return n


def prune_organisers(session: Session, now: datetime | None = None) -> int:
    """Delete organisers with nothing to keep; return how many. Commits.

    That is anyone with no polls, no unexpired session and no unexpired
    sign-in token. Past sign-ins aren't recorded, so this includes someone who
    signed in, made no polls and signed out; signing in again recreates the row.

    The rows are locked first and checked again by the DELETE, which sees
    whatever was committed before the lock. A row in use is skipped until the
    next round.
    """
    now = now or _now()
    unused = (
        ~exists().where(Poll.owner_id == Organiser.id),
        ~exists().where(OrganiserSession.organiser_id == Organiser.id, OrganiserSession.expires_at > now),
        ~exists().where(LoginToken.organiser_id == Organiser.id, LoginToken.expires_at > now),
    )
    ids = list(session.scalars(select(Organiser.id).where(*unused).with_for_update(skip_locked=True)))
    n = 0
    if ids:
        n = session.execute(delete(Organiser).where(Organiser.id.in_(ids), *unused)
                            .execution_options(synchronize_session=False)).rowcount
    session.commit()
    return n


def owned_poll(session: Session, organiser_id: uuid.UUID, poll_id: uuid.UUID) -> Poll | None:
    """The poll if this organiser owns it; ``None`` if it doesn't exist or isn't theirs."""
    return session.scalars(select(Poll).where(Poll.id == poll_id, Poll.owner_id == organiser_id)).one_or_none()
