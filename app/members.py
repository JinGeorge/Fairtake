"""Member email lists: one link per address, by email or through the poll's group link (app spec §2.1).

The organiser pastes a list of addresses. Each address gets one single-use
member link, made when the poll is created. It reaches the member in two ways,
which can be combined:
- **Email everyone:** the worker emails each address its link.
- **Group link:** one link for the group's chat. A member opens it and enters
  their address; if it is on the list, their link is emailed to them. Reading
  that inbox is what proves who they are.

Asking again sends the same link, never a second one, so nobody can answer
twice. The page's answer is the same whether or not the address is listed.

A poll anyone can answer (``Poll.max_responses``) has only a shared link and
starts with no addresses. An address gets its own link when it first asks, so
each address can answer once.

Each address and its link are stored encrypted under the poll's data key, and
found by a keyed hash. ``app.polls.close_poll`` deletes them all.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import crypto
from app.email import Deliver, MailServerDown, NotDelivered, OpenMail
from app.models import Invite, Organiser, Poll, PollMember
from app.polls import PollError, is_accepting, is_full, member_link, member_row, normalise_email
from app.tokens import hash_token, looks_like_token, new_token
from pipeline.config import AppConfig

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5  # then the email counts as failed; the waits between them are 1, 4, 9 and 16 minutes
SUBJECT = "Your link to answer an anonymous poll"

_ADDRESS_LIKE = re.compile(r"[^\s,;<>\"()\[\]]*@[^\s,;<>\"()\[\]]*")
_HEADINGS = {"email", "emails", "e-mail", "email address", "email addresses"}


def _now() -> datetime:
    return datetime.now(UTC)


# -- the list ---------------------------------------------------------------


def parse_addresses(text: str) -> list[str]:
    """The addresses in a pasted list, in order, without duplicates.

    Accepts commas, semicolons, spaces or new lines between them, and
    ``Name <address>``. A line with no address is an error, so nobody is
    dropped from the list unnoticed.
    """
    found: dict[str, None] = {}
    for line in text.splitlines():
        if not line.strip(" \t,;") or line.strip(" \t,;\"").lower() in _HEADINGS:
            continue
        candidates = _ADDRESS_LIKE.findall(line)
        if not candidates:
            raise PollError(f"“{line.strip()[:80]}” has no email address in it")
        for candidate in candidates:
            address = normalise_email(candidate.removeprefix("mailto:").rstrip("."))
            if address is None:
                raise PollError(f"“{candidate[:80]}” isn't an email address")
            found[address] = None
    if not found:
        raise PollError("enter at least one email address")
    return list(found)


def group_link(base_url: str, master_key: bytes, poll: Poll) -> str | None:
    """The poll's group link, or ``None`` if it has none or isn't open."""
    if poll.group_token_hash is None or poll.status != "open":
        return None
    token = crypto.group_token(crypto.unwrap_key(master_key, poll.id, poll.wrapped_key), poll.id)
    return f"{base_url.rstrip('/')}/join/{token}"


# -- the group link ---------------------------------------------------------


def poll_for_group_link(session: Session, token: str) -> Poll | None:
    if not looks_like_token(token):
        return None
    return session.scalars(select(Poll).where(Poll.group_token_hash == hash_token(token))).one_or_none()


def request_link(session: Session, master_key: bytes, poll: Poll, address: str) -> None:
    """Queue this address's link if it is on the list; otherwise do nothing. Commits.

    In a poll anyone can answer, an address not seen before gets a link first.
    Returns nothing, so the caller can't tell the visitor which it was.
    """
    if poll.max_responses is not None:
        _add_address(session, master_key, poll, address)
    if not is_accepting(poll):
        return
    data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
    # A row the worker has locked is being emailed right now: leave it.
    member = session.scalars(
        select(PollMember)
        .where(PollMember.poll_id == poll.id,
               PollMember.address_hash == crypto.address_hash(data_key, poll.id, address))
        .with_for_update(skip_locked=True).execution_options(populate_existing=True)).one_or_none()
    if member is not None:
        if member.status == "sent":
            if not member.resend:
                member.resend, member.attempts, member.next_try_at = True, 0, None
        elif member.status in ("waiting", "failed"):
            _queue(member)
    session.commit()


def _add_address(session: Session, master_key: bytes, poll: Poll, address: str) -> None:
    """Give this address a link if it has none yet, in the caller's transaction."""
    # Locked so the poll can't close in between, which would leave the address behind.
    session.refresh(poll, with_for_update={"read": True})
    if not is_accepting(poll) or is_full(session, poll):
        return
    token = new_token()
    row = member_row(crypto.unwrap_key(master_key, poll.id, poll.wrapped_key), poll.id, address, token, "queued")
    added = session.scalar(insert(PollMember).values(resend=False, attempts=0, **row)
                           .on_conflict_do_nothing(index_elements=["poll_id", "address_hash"])
                           .returning(PollMember.id))
    if added is not None:
        session.add(Invite(poll_id=poll.id, token_hash=hash_token(token)))
        session.flush()


def _queue(member: PollMember) -> None:
    member.status, member.attempts, member.next_try_at = "queued", 0, None


# -- email everyone ---------------------------------------------------------


def email_everyone(session: Session, poll: Poll) -> None:
    """Queue the link of everyone who hasn't been sent one yet. Commits."""
    if poll.group_token_hash is None or poll.max_responses is not None:
        raise PollError("this poll has no email list")
    if not is_accepting(poll):
        raise PollError("the poll isn't open")
    poll.emailed_all = True
    session.execute(update(PollMember).where(PollMember.poll_id == poll.id, PollMember.status == "waiting")
                    .values(status="queued"))
    session.commit()


def retry_failed(session: Session, poll: Poll) -> None:
    """Try the failed emails again. Commits."""
    if not is_accepting(poll):
        raise PollError("the poll isn't open")
    session.execute(update(PollMember).where(PollMember.poll_id == poll.id, PollMember.status == "failed")
                    .values(status="queued", attempts=0, next_try_at=None))
    session.commit()


@dataclass(frozen=True)
class MemberPanel:
    """What the organiser sees about the list. Never who asked for a link through the group link."""
    anyone: bool  # no list: any address can ask for a link
    group_link: str
    n_members: int
    emailed_all: bool
    n_sent: int = 0
    sending: bool = False
    failed: tuple[str, ...] = ()  # addresses that couldn't be emailed

    @property
    def progress_line(self) -> str:
        noun = "email" if self.n_members == 1 else "emails"
        return f"{self.n_sent} of {self.n_members} {noun} sent"


def member_panel(session: Session, master_key: bytes, base_url: str, poll: Poll) -> MemberPanel | None:
    link = group_link(base_url, master_key, poll)
    if link is None:
        return None
    if not poll.emailed_all:
        return MemberPanel(anyone=poll.max_responses is not None, group_link=link, n_members=poll.n_invited,
                           emailed_all=False)
    counts = dict(session.execute(select(PollMember.status, func.count()).where(PollMember.poll_id == poll.id)
                                  .group_by(PollMember.status)).all())
    data_key = crypto.unwrap_key(master_key, poll.id, poll.wrapped_key)
    failed = session.scalars(select(PollMember).where(PollMember.poll_id == poll.id, PollMember.status == "failed"))
    return MemberPanel(
        anyone=False, group_link=link, n_members=poll.n_invited, emailed_all=True, n_sent=counts.get("sent", 0),
        sending=counts.get("queued", 0) > 0,
        failed=tuple(sorted(_open(data_key, m)[0] for m in failed)))


# -- sending (run by the worker) ----------------------------------------------


def _open(data_key: bytes, member: PollMember) -> tuple[str, str]:
    """(address, token)"""
    address, token = crypto.decrypt_member(data_key, member.poll_id, member.id,
                                           member.ciphertext, member.nonce).split("\n")
    return address, token


def _body(organiser: str | None, question: str, link: str) -> str:
    """``organiser`` is ``None`` in a poll anyone can answer: strangers shouldn't get their address."""
    asks = f"{organiser} would like your view on this question" if organiser else "Here is your link to answer this question"
    return (f"{asks}:\n\n{question}\n\n"
            f"Answer here:\n{link}\n\n"
            "This link is yours alone and works once, so please don't forward it. Your answer is anonymous: "
            "nobody, including the organiser, can read individual responses.\n\n"
            "Sent by Fairtake. If you weren't expecting this, ignore this email.\n")


def _due(now: datetime):
    """Emails to send now: only for polls still taking responses."""
    return (or_(PollMember.status == "queued", PollMember.resend.is_(True)),
            or_(PollMember.next_try_at.is_(None), PollMember.next_try_at <= now),
            Poll.status == "open", or_(Poll.closes_at.is_(None), Poll.closes_at > now))


def _after_failure(member: PollMember, now: datetime, *, permanent: bool = False) -> bool:
    """Schedule another try, or give up. Returns True when giving up."""
    member.attempts += 1
    if not permanent and member.attempts < MAX_ATTEMPTS:
        member.next_try_at = now + timedelta(minutes=member.attempts ** 2)
        return False
    member.next_try_at = None
    if member.resend:  # an earlier email did arrive at the mail server
        member.resend = False
    else:
        member.status = "failed"
    return True


def send_due(session: Session, master_key: bytes, cfg: AppConfig, open_mail: OpenMail,
             now: datetime | None = None) -> tuple[int, int]:
    """Send up to ``member_email_batch`` queued emails. Returns (sent, given up). Commits after each.

    A row stays locked while its email is sent, so two workers never send the
    same one. If the worker dies between sending and committing, the member
    gets the same link twice, which is harmless; no link is ever lost.
    """
    now = now or _now()
    waiting = session.scalar(select(PollMember.id).join(Poll).where(*_due(now)).limit(1))
    session.rollback()
    if waiting is None:
        return 0, 0
    sent = given_up = 0
    try:
        with open_mail() as deliver:
            for _ in range(cfg.member_email_batch):
                outcome = _send_one(session, master_key, cfg, deliver, now)
                if outcome is None:
                    break
                sent += outcome == "sent"
                given_up += outcome == "failed"
    except MailServerDown as e:
        session.rollback()
        log.warning("member emails not sent: %s", e)
        rows = session.scalars(select(PollMember).join(Poll).where(*_due(now))
                               .with_for_update(of=PollMember, skip_locked=True))
        given_up += sum([_after_failure(m, now) for m in rows])
        session.commit()
    return sent, given_up


def _send_one(session: Session, master_key: bytes, cfg: AppConfig, deliver: Deliver, now: datetime) -> str | None:
    row = session.execute(
        select(PollMember, Poll.wrapped_key, Poll.question, Poll.max_responses, Organiser.email)
        .join(Poll, Poll.id == PollMember.poll_id).join(Organiser, Organiser.id == Poll.owner_id)
        .where(*_due(now)).limit(1).with_for_update(of=PollMember, skip_locked=True)
        .execution_options(populate_existing=True)).one_or_none()
    if row is None:
        session.rollback()
        return None
    member, wrapped, question, max_responses, organiser = row
    address, token = _open(crypto.unwrap_key(master_key, member.poll_id, wrapped), member)
    try:
        deliver(address, SUBJECT, _body(organiser if max_responses is None else None, question,
                                        member_link(cfg.base_url, token)))
    except NotDelivered as e:
        log.warning("a member email was refused: %s", e)
        gave_up = _after_failure(member, now, permanent=e.permanent)
        session.commit()
        return "failed" if gave_up else "later"
    member.status, member.resend, member.attempts, member.next_try_at = "sent", False, 0, None
    session.commit()
    return "sent"
