"""Report links (app spec §2 Share, §5 ``share_links``).

Anyone with a poll's report link can read its report. The link holds a random
token; only its hash is stored, so a link is shown once, when it is made. A
revoked link stops working. The organiser's poll page (and the CLI) can make a
link and revoke every working link; revoking and making a new one replaces it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import Poll, PollEvent, Report, ShareLink
from app.polls import PollError
from app.tokens import hash_token, looks_like_token, new_token


def report_link(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/report/{token}"


def create_share_link(session: Session, poll_id: uuid.UUID) -> str:
    """Make a report link for a poll; return its plain token (shown once, never stored)."""
    if session.get(Poll, poll_id) is None:
        raise PollError("no such poll")
    token = new_token()
    session.add(ShareLink(poll_id=poll_id, token_hash=hash_token(token)))
    session.add(PollEvent(poll_id=poll_id, event="share_link_created"))
    session.commit()
    return token


def revoke_share_links(session: Session, poll_id: uuid.UUID) -> int:
    """Revoke every working report link of a poll. Returns how many. Commits."""
    n = session.execute(update(ShareLink).where(ShareLink.poll_id == poll_id, ShareLink.revoked.is_(False))
                        .values(revoked=True)).rowcount
    if n:
        session.add(PollEvent(poll_id=poll_id, event="share_links_revoked", detail=f"{n} links"))
    session.commit()
    return n


def active_share_links(session: Session, poll_id: uuid.UUID) -> int:
    return session.scalar(select(func.count()).select_from(ShareLink)
                          .where(ShareLink.poll_id == poll_id, ShareLink.revoked.is_(False))) or 0


def poll_for_share_token(session: Session, token: str) -> uuid.UUID | None:
    """The poll a report link points to, or ``None`` if the link is unknown or revoked."""
    if not looks_like_token(token):
        return None
    link = session.scalars(select(ShareLink).where(ShareLink.token_hash == hash_token(token))).one_or_none()
    if link is None or link.revoked:
        return None
    return link.poll_id


def latest_report(session: Session, poll_id: uuid.UUID) -> Report | None:
    """The poll's latest stored report (the highest run), or ``None``."""
    return session.scalars(select(Report).where(Report.poll_id == poll_id)
                           .order_by(Report.run_index.desc()).limit(1)).one_or_none()


@dataclass(frozen=True)
class SharedReport:
    number: int  # picks the poll's colour and shape; never written on the page
    question: str
    report_json: dict[str, Any]
    rerun_reason: str | None
    anyone: bool = False  # anyone with the poll's link could answer


def shared_report(session: Session, token: str) -> SharedReport | None:
    """The latest report behind a report link, or ``None`` if the link doesn't work or there is no report yet."""
    poll_id = poll_for_share_token(session, token)
    if poll_id is None:
        return None
    row = latest_report(session, poll_id)
    if row is None:
        return None
    poll = session.get(Poll, poll_id)
    return SharedReport(number=poll.number, question=poll.question, anyone=poll.max_responses is not None,
                        report_json=row.report_json, rerun_reason=row.rerun_reason)
